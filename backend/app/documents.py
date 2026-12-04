"""Document endpoints: list, upload, versions, rollback, grants, page render, SSE progress."""

import asyncio
import json
from typing import List, Optional

from fastapi import APIRouter, Depends, File, Form, HTTPException, Query, Request, UploadFile
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import FileResponse, Response, StreamingResponse
from pydantic import BaseModel, Field

from app import documents_service as svc
from app import pg, storage
from app.auth import UserContext, current_user_allow_password_change, get_current_user, require_admin
from app.pdf_processor import render_highlighted_page
from app.redis_client import INGEST_CHANNEL_PREFIX, async_client

router = APIRouter(prefix="/api", tags=["documents"])

SSE_HEARTBEAT_S = 15


# --- helpers ---

def _require_readable(conn, user: UserContext, document_id: int) -> None:
    ok = conn.execute("SELECT app_can_read_document(%s, %s) AS ok", [user.id, document_id]).fetchone()["ok"]
    if not ok:
        # 404, not 403: don't confirm that a hidden document exists
        raise HTTPException(status_code=404, detail="Document not found")


def _parse_amendments(amends_doc_id: Optional[int], amends_clause: Optional[str], amendments_json: Optional[str]):
    items = []
    if amends_doc_id and (amends_clause or "").strip():
        items.append((int(amends_doc_id), amends_clause.strip()))
    if amendments_json:
        try:
            for a in json.loads(amendments_json):
                items.append((int(a["document_id"]), str(a["clause"]).strip()))
        except (ValueError, KeyError, TypeError):
            raise HTTPException(status_code=400, detail='amendments must be [{"document_id": n, "clause": "x.y"}]')
    return items


_LIST_SQL = """
SELECT d.id, d.title, d.doc_type, coalesce(d.package_code, 'all') AS package, d.current_version_id,
       cv.version_no AS current_version_no, cv.date_of_issue, cv.effective_date, cv.page_count,
       cv.original_filename AS filename,
       (SELECT count(*) FROM chunks c WHERE c.version_id = d.current_version_id) AS chunk_count,
       lv.id AS latest_version_id, lv.version_no AS latest_version_no, lv.status AS latest_status,
       lv.error_reason AS latest_error,
       j.status AS job_status, j.stage AS job_stage, j.progress AS job_progress,
       (SELECT count(*) FROM document_versions x WHERE x.document_id = d.id) AS version_count,
       coalesce((SELECT json_agg(json_build_object('document_id', a.target_document_id,
                                                   'title', t.title, 'clause', a.clause) ORDER BY a.id)
                 FROM document_amendments a JOIN documents t ON t.id = a.target_document_id
                 WHERE a.circular_document_id = d.id), '[]') AS amendments
FROM documents d
JOIN app_readable_document_ids(%(uid)s) r ON r.document_id = d.id
LEFT JOIN document_versions cv ON cv.id = d.current_version_id
LEFT JOIN LATERAL (SELECT * FROM document_versions v WHERE v.document_id = d.id
                   ORDER BY v.version_no DESC LIMIT 1) lv ON true
LEFT JOIN LATERAL (SELECT * FROM ingestion_jobs j WHERE j.version_id = lv.id
                   ORDER BY j.attempt DESC LIMIT 1) j ON true
WHERE (%(admin)s OR d.current_version_id IS NOT NULL)
ORDER BY d.created_at DESC, d.id DESC
"""


def _status(row: dict) -> str:
    # The status the UI shows: the newest upload's state (a failed v3 shows as failed even
    # though v2 keeps answering).
    return row["latest_status"] or "queued"


# --- reference data ---

@router.get("/packages")
def list_packages(_user: UserContext = Depends(get_current_user)):
    with pg.session(_user.id) as conn:
        rows = conn.execute("SELECT code, name FROM packages ORDER BY code").fetchall()
    return {"packages": rows}


# --- listing ---

@router.get("/documents")
def list_documents(user: UserContext = Depends(get_current_user)):
    with pg.session(user.id) as conn:
        rows = conn.execute(_LIST_SQL, {"uid": user.id, "admin": user.is_admin}).fetchall()
    docs = []
    for r in rows:
        r = dict(r)
        r["status"] = _status(r)
        for k in ("date_of_issue", "effective_date"):
            r[k] = r[k].isoformat() if r[k] else None
        if not user.is_admin:
            for k in ("latest_version_id", "latest_version_no", "latest_status", "latest_error",
                      "job_status", "job_stage", "job_progress"):
                r.pop(k, None)
            r["status"] = "ready"
        docs.append(r)
    return {"documents": docs}


# --- upload & versions (admin) ---

def _enqueue_or_fail(qv: svc.QueuedVersion) -> None:
    try:
        svc.enqueue_ingestion(qv)
    except Exception as exc:  # Redis down: don't leave a job that nothing will run
        svc.mark_enqueue_failed(qv, f"Could not queue indexing: {exc}")
        raise HTTPException(status_code=503, detail="Indexing queue unavailable; the upload was saved as failed, retry later")


@router.post("/documents", status_code=201)
async def upload_document(
    file: UploadFile = File(...),
    title: str = Form(...),
    doc_type: str = Form(...),
    date_of_issue: str = Form(...),
    effective_date: str = Form(...),
    package: str = Form("all"),
    amends_doc_id: Optional[int] = Form(None),
    amends_clause: Optional[str] = Form(None),
    amendments: Optional[str] = Form(None),
    admin: UserContext = Depends(require_admin),
):
    staged = await storage.stage_upload(file)
    amend_items = _parse_amendments(amends_doc_id, amends_clause, amendments)

    def work():
        try:
            with pg.session(admin.id) as conn:
                qv = svc.create_document(
                    conn, title=title, doc_type=doc_type, package=package, date_of_issue=date_of_issue,
                    effective_date=effective_date, staged=staged, user_id=admin.id, amendments=amend_items,
                )
        finally:
            storage.discard(staged)  # no-op if it was moved into place
        _enqueue_or_fail(qv)
        return qv

    qv = await run_in_threadpool(work)
    return {"document_id": qv.document_id, "version_id": qv.version_id, "version_no": qv.version_no, "status": "queued"}


@router.post("/documents/{document_id}/versions", status_code=201)
async def upload_version(
    document_id: int,
    file: UploadFile = File(...),
    date_of_issue: Optional[str] = Form(None),
    effective_date: Optional[str] = Form(None),
    change_note: Optional[str] = Form(None),
    admin: UserContext = Depends(require_admin),
):
    staged = await storage.stage_upload(file)

    def work():
        try:
            with pg.session(admin.id) as conn:
                qv = svc.add_version(
                    conn, document_id=document_id, staged=staged, user_id=admin.id,
                    date_of_issue=date_of_issue, effective_date=effective_date,
                    change_note=(change_note or "").strip()[:500] or None,
                )
        finally:
            storage.discard(staged)
        _enqueue_or_fail(qv)
        return qv

    qv = await run_in_threadpool(work)
    return {"document_id": qv.document_id, "version_id": qv.version_id, "version_no": qv.version_no, "status": "queued"}


@router.post("/documents/{document_id}/versions/{version_id}/retry")
def retry_version(document_id: int, version_id: int, admin: UserContext = Depends(require_admin)):
    with pg.session(admin.id) as conn:
        qv = svc.retry_version(conn, document_id=document_id, version_id=version_id)
    _enqueue_or_fail(qv)
    return {"version_id": version_id, "attempt": qv.attempt, "status": "queued"}


@router.get("/documents/{document_id}/versions")
def list_versions(document_id: int, admin: UserContext = Depends(require_admin)):
    with pg.session(admin.id) as conn:
        doc = conn.execute(
            "SELECT id, title, current_version_id FROM documents WHERE id = %s AND deleted_at IS NULL", [document_id]
        ).fetchone()
        if not doc:
            raise HTTPException(status_code=404, detail="Document not found")
        versions = conn.execute(
            """SELECT v.id, v.version_no, v.parent_version_id, v.original_filename, v.size_bytes, v.page_count,
                      v.date_of_issue, v.effective_date, v.status, v.error_reason, v.embedding_model,
                      v.change_note, v.created_at, v.ready_at, u.display_name AS uploaded_by,
                      (v.id = %s) AS is_current,
                      j.status AS job_status, j.stage AS job_stage, j.progress AS job_progress, j.attempt
               FROM document_versions v
               LEFT JOIN users u ON u.id = v.uploaded_by
               LEFT JOIN LATERAL (SELECT * FROM ingestion_jobs j WHERE j.version_id = v.id
                                  ORDER BY j.attempt DESC LIMIT 1) j ON true
               WHERE v.document_id = %s ORDER BY v.version_no DESC""",
            [doc["current_version_id"], document_id],
        ).fetchall()
        events = conn.execute(
            """SELECT e.id, e.event_type, fv.version_no AS from_version_no, tv.version_no AS to_version_no,
                      u.display_name AS actor, e.note, e.created_at
               FROM document_version_events e
               LEFT JOIN document_versions fv ON fv.id = e.from_version_id
               LEFT JOIN document_versions tv ON tv.id = e.to_version_id
               LEFT JOIN users u ON u.id = e.actor_user_id
               WHERE e.document_id = %s ORDER BY e.created_at DESC, e.id DESC""",
            [document_id],
        ).fetchall()
    return {"document": doc, "versions": versions, "events": events}


class RollbackRequest(BaseModel):
    version_id: int
    expected_current_version_id: Optional[int] = None
    note: str = Field(min_length=3, max_length=500)


@router.post("/documents/{document_id}/rollback")
def rollback(document_id: int, req: RollbackRequest, admin: UserContext = Depends(require_admin)):
    with pg.session(admin.id) as conn:
        return svc.rollback(
            conn, document_id=document_id, version_id=req.version_id,
            expected_current_version_id=req.expected_current_version_id, user_id=admin.id, note=req.note.strip(),
        )


class AmendmentIn(BaseModel):
    document_id: int
    clause: str = Field(min_length=1, max_length=32)


class DocumentPatch(BaseModel):
    package: Optional[str] = None
    amendments: Optional[List[AmendmentIn]] = None


@router.patch("/documents/{document_id}")
def patch_document(document_id: int, req: DocumentPatch, admin: UserContext = Depends(require_admin)):
    with pg.session(admin.id) as conn:
        doc = conn.execute(
            "SELECT id, doc_type, package_code FROM documents WHERE id = %s AND deleted_at IS NULL FOR UPDATE",
            [document_id],
        ).fetchone()
        if not doc:
            raise HTTPException(status_code=404, detail="Document not found")
        notes = []
        if req.package is not None:
            code = svc._check_package(conn, req.package)
            conn.execute("UPDATE documents SET package_code = %s WHERE id = %s", [code, document_id])
            notes.append(f"package {doc['package_code'] or 'all'} -> {code or 'all'}")
        if req.amendments is not None:
            if doc["doc_type"] != "circular" and req.amendments:
                raise HTTPException(status_code=400, detail="Only circulars can amend other documents")
            svc.set_amendments(conn, document_id, [(a.document_id, a.clause) for a in req.amendments])
            notes.append("amendments updated")
        if notes:
            conn.execute(
                """INSERT INTO document_version_events (document_id, event_type, actor_user_id, note)
                   VALUES (%s, 'metadata_changed', %s, %s)""",
                [document_id, admin.id, "; ".join(notes)],
            )
    return {"status": "updated", "changes": notes}


@router.delete("/documents/{document_id}")
def delete_document(document_id: int, admin: UserContext = Depends(require_admin)):
    with pg.session(admin.id) as conn:
        row = conn.execute(
            "UPDATE documents SET deleted_at = now() WHERE id = %s AND deleted_at IS NULL RETURNING id", [document_id]
        ).fetchone()
        if not row:
            raise HTTPException(status_code=404, detail="Document not found")
        if conn.execute(
            "SELECT 1 FROM document_amendments a JOIN documents c ON c.id = a.circular_document_id "
            "WHERE a.target_document_id = %s AND c.deleted_at IS NULL", [document_id]
        ).fetchone():
            raise HTTPException(status_code=409, detail="Circulars still amend this document; delete or relink them first")
    return {"status": "deleted"}


# --- grants (admin) ---

class GrantRequest(BaseModel):
    user_id: int


@router.get("/documents/{document_id}/grants")
def list_grants(document_id: int, admin: UserContext = Depends(require_admin)):
    with pg.session(admin.id) as conn:
        rows = conn.execute(
            """SELECT g.user_id, u.username::text AS username, u.display_name, g.granted_at
               FROM document_grants g JOIN users u ON u.id = g.user_id
               WHERE g.document_id = %s ORDER BY u.username""",
            [document_id],
        ).fetchall()
    return {"grants": rows}


@router.post("/documents/{document_id}/grants", status_code=201)
def add_grant(document_id: int, req: GrantRequest, admin: UserContext = Depends(require_admin)):
    with pg.session(admin.id) as conn:
        if not conn.execute("SELECT 1 FROM documents WHERE id = %s AND deleted_at IS NULL", [document_id]).fetchone():
            raise HTTPException(status_code=404, detail="Document not found")
        if not conn.execute("SELECT 1 FROM users WHERE id = %s", [req.user_id]).fetchone():
            raise HTTPException(status_code=404, detail="User not found")
        conn.execute(
            """INSERT INTO document_grants (document_id, user_id, granted_by) VALUES (%s, %s, %s)
               ON CONFLICT DO NOTHING""",
            [document_id, req.user_id, admin.id],
        )
    return {"status": "granted"}


@router.delete("/documents/{document_id}/grants/{user_id}")
def remove_grant(document_id: int, user_id: int, admin: UserContext = Depends(require_admin)):
    with pg.session(admin.id) as conn:
        conn.execute("DELETE FROM document_grants WHERE document_id = %s AND user_id = %s", [document_id, user_id])
    return {"status": "revoked"}


@router.get("/documents/{document_id}/access")
def document_access(document_id: int, admin: UserContext = Depends(require_admin)):
    """Who can read this document, and why."""
    with pg.session(admin.id) as conn:
        doc = conn.execute(
            "SELECT id, package_code FROM documents WHERE id = %s AND deleted_at IS NULL", [document_id]
        ).fetchone()
        if not doc:
            raise HTTPException(status_code=404, detail="Document not found")
        rows = conn.execute(
            """SELECT u.id, u.username::text AS username, u.display_name, u.role,
                      CASE WHEN u.role IN ('admin', 'head_office') THEN 'role'
                           WHEN %(pkg)s::text IS NULL THEN 'all packages'
                           WHEN EXISTS (SELECT 1 FROM user_packages up WHERE up.user_id = u.id
                                        AND up.package_code = %(pkg)s) THEN 'package ' || %(pkg)s
                           ELSE 'grant' END AS reason
               FROM users u
               WHERE app_can_read_document(u.id, %(doc)s)
               ORDER BY u.role, u.username""",
            {"pkg": doc["package_code"], "doc": document_id},
        ).fetchall()
    return {"document_id": document_id, "readers": rows}


# --- reading (any user with access) ---

def _version_for_read(conn, document_id: int, version_id: Optional[int]) -> dict:
    if version_id is None:
        row = conn.execute(
            """SELECT v.* FROM documents d JOIN document_versions v ON v.id = d.current_version_id
               WHERE d.id = %s""",
            [document_id],
        ).fetchone()
    else:
        # Citations in old answers point at the version they were made from
        row = conn.execute(
            "SELECT * FROM document_versions WHERE id = %s AND document_id = %s AND status = 'ready'",
            [version_id, document_id],
        ).fetchone()
    if not row:
        raise HTTPException(status_code=404, detail="Version not found")
    return row


@router.get("/documents/{document_id}/page/{page_number}")
def get_highlighted_page(
    document_id: int,
    page_number: int,
    chunk_id: Optional[int] = Query(default=None),
    version_id: Optional[int] = Query(default=None),
    user: UserContext = Depends(get_current_user),
):
    with pg.session(user.id) as conn:
        _require_readable(conn, user, document_id)
        version = _version_for_read(conn, document_id, version_id)
        highlight = ""
        if chunk_id is not None:
            ch = conn.execute(  # RLS applies here too
                "SELECT content FROM chunks WHERE id = %s AND version_id = %s", [chunk_id, version["id"]]
            ).fetchone()
            if ch:
                highlight = ch["content"]
    pdf_path = storage.resolve(version["storage_path"])
    if not pdf_path.exists():
        raise HTTPException(status_code=404, detail="PDF file missing on disk")
    headers = {"X-Page-Count": str(version["page_count"] or 0), "Cache-Control": "private, max-age=300"}
    return Response(render_highlighted_page(pdf_path, page_number, highlight), media_type="image/png", headers=headers)


@router.get("/documents/{document_id}/file")
def download_pdf(
    document_id: int,
    version_id: Optional[int] = Query(default=None),
    user: UserContext = Depends(get_current_user),
):
    with pg.session(user.id) as conn:
        _require_readable(conn, user, document_id)
        version = _version_for_read(conn, document_id, version_id)
    pdf_path = storage.resolve(version["storage_path"])
    if not pdf_path.exists():
        raise HTTPException(status_code=404, detail="PDF file missing on disk")
    return FileResponse(str(pdf_path), media_type="application/pdf", filename=version["original_filename"])


# --- live ingestion progress (SSE) ---

_SNAPSHOT_SQL = """
SELECT v.document_id, v.id AS version_id, v.version_no, j.status, j.stage, j.progress, j.error
FROM ingestion_jobs j JOIN document_versions v ON v.id = j.version_id
WHERE j.status IN ('queued', 'running') {extra}
ORDER BY j.enqueued_at
"""


def _sse(data: dict, event: str = "progress") -> str:
    return f"event: {event}\ndata: {json.dumps(data, default=str)}\n\n"


async def _event_stream(request: Request, user: UserContext, document_id: Optional[int]):
    def snapshot():
        with pg.session(user.id) as conn:
            if document_id is None:
                return conn.execute(_SNAPSHOT_SQL.format(extra="")).fetchall()
            return conn.execute(_SNAPSHOT_SQL.format(extra="AND v.document_id = %s"), [document_id]).fetchall()

    def still_allowed() -> bool:
        try:
            u = current_user_allow_password_change(request)
        except HTTPException:
            return False
        if document_id is None:
            return u.is_admin
        with pg.session(u.id) as conn:
            return conn.execute("SELECT app_can_read_document(%s, %s) AS ok", [u.id, document_id]).fetchone()["ok"]

    redis = async_client()
    pubsub = redis.pubsub()
    pattern = f"{INGEST_CHANNEL_PREFIX}{'*' if document_id is None else document_id}"
    await pubsub.psubscribe(pattern)
    try:
        # Subscribe first, then snapshot: no event can fall in the gap between the two
        yield "retry: 3000\n\n"
        yield _sse({"jobs": await run_in_threadpool(snapshot)}, event="snapshot")
        loop = asyncio.get_running_loop()
        last_beat = loop.time()
        while True:
            if await request.is_disconnected():
                break
            msg = await pubsub.get_message(ignore_subscribe_messages=True, timeout=1.0)
            if msg and msg.get("type") == "pmessage":
                yield f"event: progress\ndata: {msg['data'].decode()}\n\n"
            if loop.time() - last_beat >= SSE_HEARTBEAT_S:
                last_beat = loop.time()
                if not await run_in_threadpool(still_allowed):
                    yield _sse({"reason": "session ended"}, event="close")
                    break
                yield ": ping\n\n"
    finally:
        await pubsub.punsubscribe(pattern)
        await pubsub.aclose()
        await redis.aclose()


_SSE_HEADERS = {"Cache-Control": "no-cache", "X-Accel-Buffering": "no", "Connection": "keep-alive"}


@router.get("/admin/ingestion/events")
async def ingestion_events(request: Request, admin: UserContext = Depends(require_admin)):
    return StreamingResponse(_event_stream(request, admin, None), media_type="text/event-stream", headers=_SSE_HEADERS)


@router.get("/documents/{document_id}/events")
async def document_events(document_id: int, request: Request, user: UserContext = Depends(get_current_user)):
    def check():
        with pg.session(user.id) as conn:
            _require_readable(conn, user, document_id)

    await run_in_threadpool(check)
    return StreamingResponse(_event_stream(request, user, document_id), media_type="text/event-stream", headers=_SSE_HEADERS)
