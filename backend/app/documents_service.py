"""Creating documents and versions, enqueueing ingestion, rollback.

Callers pass an open transaction; enqueueing happens after commit (see enqueue_ingestion),
so the worker never picks up a version row that does not exist yet.
"""

from dataclasses import dataclass
from datetime import date
from typing import Iterable, List, Optional, Tuple

from fastapi import HTTPException
from rq import Queue, Retry

from app import config, storage
from app.redis_client import publish_ingest_event, sync_client

VALID_DOC_TYPES = ("contract", "specification", "quality_manual", "circular", "mom")


@dataclass
class QueuedVersion:
    document_id: int
    version_id: int
    version_no: int
    attempt: int


def _parse_date(value, field: str) -> date:
    if isinstance(value, date):
        return value
    try:
        return date.fromisoformat(str(value).strip())
    except ValueError:
        raise HTTPException(status_code=400, detail=f"{field} must be YYYY-MM-DD")


def _check_package(conn, package: Optional[str]) -> Optional[str]:
    package = (package or "").strip()
    if not package or package.lower() == "all":
        return None
    if not conn.execute("SELECT 1 FROM packages WHERE code = %s", [package]).fetchone():
        raise HTTPException(status_code=400, detail=f"Unknown package {package!r}")
    return package


def set_amendments(conn, circular_document_id: int, amendments: Iterable[Tuple[int, str]]) -> None:
    conn.execute("DELETE FROM document_amendments WHERE circular_document_id = %s", [circular_document_id])
    for target_id, clause in amendments:
        clause = (clause or "").strip()
        if not clause:
            continue
        target = conn.execute(
            "SELECT id FROM documents WHERE id = %s AND deleted_at IS NULL", [target_id]
        ).fetchone()
        if not target:
            raise HTTPException(status_code=400, detail=f"Amended document {target_id} not found")
        conn.execute(
            """INSERT INTO document_amendments (circular_document_id, target_document_id, clause)
               VALUES (%s, %s, %s) ON CONFLICT DO NOTHING""",
            [circular_document_id, target_id, clause],
        )


def _insert_version(conn, document_id: int, staged: storage.StagedFile, date_of_issue: date,
                    effective_date: date, user_id: Optional[int], change_note: Optional[str]) -> QueuedVersion:
    doc = conn.execute(
        "SELECT current_version_id FROM documents WHERE id = %s FOR UPDATE", [document_id]
    ).fetchone()
    if doc["current_version_id"]:
        current_sha = conn.execute(
            "SELECT sha256 FROM document_versions WHERE id = %s", [doc["current_version_id"]]
        ).fetchone()["sha256"]
        if bytes(current_sha) == staged.sha256:
            raise HTTPException(status_code=409, detail="This file is identical to the current version")

    version_no = conn.execute(
        "SELECT coalesce(max(version_no), 0) + 1 AS n FROM document_versions WHERE document_id = %s",
        [document_id],
    ).fetchone()["n"]
    relative = storage.relative_path_for(document_id, version_no, staged.sha256)
    row = conn.execute(
        """INSERT INTO document_versions
               (document_id, version_no, parent_version_id, original_filename, storage_path, sha256,
                size_bytes, date_of_issue, effective_date, uploaded_by, change_note)
           VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s) RETURNING id""",
        [document_id, version_no, doc["current_version_id"], staged.original_filename, relative,
         staged.sha256, staged.size, date_of_issue, effective_date, user_id, change_note],
    ).fetchone()
    version_id = row["id"]
    conn.execute(
        "INSERT INTO ingestion_jobs (version_id, attempt) VALUES (%s, 1)", [version_id]
    )
    conn.execute(
        """INSERT INTO document_version_events (document_id, event_type, from_version_id, to_version_id,
                                                actor_user_id, note)
           VALUES (%s, 'uploaded', %s, %s, %s, %s)""",
        [document_id, doc["current_version_id"], version_id, user_id, change_note],
    )
    # Move the file last: if the transaction later fails we leave an orphan file, never a
    # row that points at a missing file.
    storage.commit_staged(staged, relative)
    return QueuedVersion(document_id, version_id, version_no, 1)


def create_document(conn, *, title: str, doc_type: str, package: Optional[str], date_of_issue,
                    effective_date, staged: storage.StagedFile, user_id: Optional[int],
                    amendments: List[Tuple[int, str]] = ()) -> QueuedVersion:
    title = (title or "").strip()
    if not title:
        raise HTTPException(status_code=400, detail="Title is required")
    if doc_type not in VALID_DOC_TYPES:
        raise HTTPException(status_code=400, detail="Invalid doc_type")
    if amendments and doc_type != "circular":
        raise HTTPException(status_code=400, detail="Only circulars can amend other documents")
    issue = _parse_date(date_of_issue, "date_of_issue")
    eff = _parse_date(effective_date, "effective_date")
    package_code = _check_package(conn, package)

    if conn.execute(
        "SELECT 1 FROM documents WHERE lower(title) = lower(%s) AND deleted_at IS NULL", [title]
    ).fetchone():
        raise HTTPException(status_code=409, detail="A document with this title already exists; upload a new version instead")

    doc_id = conn.execute(
        """INSERT INTO documents (title, doc_type, package_code, created_by)
           VALUES (%s, %s, %s, %s) RETURNING id""",
        [title, doc_type, package_code, user_id],
    ).fetchone()["id"]
    if amendments:
        set_amendments(conn, doc_id, amendments)
    return _insert_version(conn, doc_id, staged, issue, eff, user_id, "initial upload")


def add_version(conn, *, document_id: int, staged: storage.StagedFile, user_id: Optional[int],
                date_of_issue=None, effective_date=None, change_note: Optional[str] = None) -> QueuedVersion:
    doc = conn.execute(
        "SELECT id, current_version_id FROM documents WHERE id = %s AND deleted_at IS NULL", [document_id]
    ).fetchone()
    if not doc:
        raise HTTPException(status_code=404, detail="Document not found")
    base = None
    if doc["current_version_id"]:
        base = conn.execute(
            "SELECT date_of_issue, effective_date FROM document_versions WHERE id = %s", [doc["current_version_id"]]
        ).fetchone()
    issue = _parse_date(date_of_issue, "date_of_issue") if date_of_issue else (base and base["date_of_issue"])
    eff = _parse_date(effective_date, "effective_date") if effective_date else (base and base["effective_date"])
    if not issue or not eff:
        raise HTTPException(status_code=400, detail="date_of_issue and effective_date are required")
    return _insert_version(conn, document_id, staged, issue, eff, user_id, change_note)


def retry_version(conn, *, document_id: int, version_id: int) -> QueuedVersion:
    v = conn.execute(
        """SELECT v.id, v.version_no, v.status FROM document_versions v
           WHERE v.id = %s AND v.document_id = %s FOR UPDATE""",
        [version_id, document_id],
    ).fetchone()
    if not v:
        raise HTTPException(status_code=404, detail="Version not found")
    if v["status"] != "failed":
        raise HTTPException(status_code=409, detail="Only failed versions can be retried")
    attempt = conn.execute(
        "SELECT coalesce(max(attempt), 0) + 1 AS a FROM ingestion_jobs WHERE version_id = %s", [version_id]
    ).fetchone()["a"]
    conn.execute(
        "UPDATE document_versions SET status = 'queued', error_reason = NULL WHERE id = %s", [version_id]
    )
    conn.execute("INSERT INTO ingestion_jobs (version_id, attempt) VALUES (%s, %s)", [version_id, attempt])
    return QueuedVersion(document_id, version_id, v["version_no"], attempt)


def ingest_queue() -> Queue:
    return Queue(config.INGEST_QUEUE, connection=sync_client())


def enqueue_ingestion(qv: QueuedVersion) -> None:
    """Call after the transaction that created the job row has committed."""
    from app.ingest import run_ingestion  # local import: worker code pulls in the embedder

    job = ingest_queue().enqueue(
        run_ingestion,
        qv.version_id,
        job_id=f"ingest-{qv.version_id}-{qv.attempt}",
        retry=Retry(max=2, interval=[5, 20]),
        job_timeout=3600,
        failure_ttl=7 * 24 * 3600,
    )
    from app import pg

    with pg.session() as conn:
        conn.execute(
            "UPDATE ingestion_jobs SET queue_job_id = %s WHERE version_id = %s AND attempt = %s",
            [job.id, qv.version_id, qv.attempt],
        )
    publish_ingest_event(qv.document_id, {
        "document_id": qv.document_id, "version_id": qv.version_id, "version_no": qv.version_no,
        "status": "queued", "stage": "queued", "progress": 0,
    })


def mark_enqueue_failed(qv: QueuedVersion, reason: str) -> None:
    from app import pg

    with pg.session() as conn:
        conn.execute(
            """UPDATE ingestion_jobs SET status = 'failed', error = %s, finished_at = now()
               WHERE version_id = %s AND attempt = %s""",
            [reason, qv.version_id, qv.attempt],
        )
        conn.execute(
            "UPDATE document_versions SET status = 'failed', error_reason = %s WHERE id = %s",
            [reason, qv.version_id],
        )


def rollback(conn, *, document_id: int, version_id: int, expected_current_version_id: Optional[int],
             user_id: int, note: str) -> dict:
    doc = conn.execute(
        "SELECT id, current_version_id FROM documents WHERE id = %s AND deleted_at IS NULL FOR UPDATE",
        [document_id],
    ).fetchone()
    if not doc:
        raise HTTPException(status_code=404, detail="Document not found")
    if expected_current_version_id is not None and doc["current_version_id"] != expected_current_version_id:
        raise HTTPException(status_code=409, detail="The current version changed; reload and try again")
    target = conn.execute(
        "SELECT id, status, version_no FROM document_versions WHERE id = %s AND document_id = %s",
        [version_id, document_id],
    ).fetchone()
    if not target:
        raise HTTPException(status_code=404, detail="Version not found for this document")
    if target["status"] != "ready":
        raise HTTPException(status_code=409, detail=f"Version is {target['status']}; only ready versions can be made current")
    if doc["current_version_id"] == version_id:
        raise HTTPException(status_code=409, detail="That version is already current")

    conn.execute("UPDATE documents SET current_version_id = %s WHERE id = %s", [version_id, document_id])
    conn.execute(
        """INSERT INTO document_version_events (document_id, event_type, from_version_id, to_version_id,
                                                actor_user_id, note)
           VALUES (%s, 'rolled_back', %s, %s, %s, %s)""",
        [document_id, doc["current_version_id"], version_id, user_id, note],
    )
    return {"document_id": document_id, "current_version_id": version_id, "version_no": target["version_no"]}
