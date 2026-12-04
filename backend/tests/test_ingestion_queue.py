"""Redis queue, progress reporting, SSE stream, reaper."""

import asyncio
import json
import threading

import pytest

from app import config, documents, pg
from app.ingest import reap_stale_jobs


def _upload(admin, path, title):
    with open(path, "rb") as f:
        return admin.post("/api/documents", files={"file": (path.name, f, "application/pdf")}, data={
            "title": title, "doc_type": "mom", "date_of_issue": "2024-05-01", "effective_date": "2024-05-01",
            "package": "PKG-1"})


def test_upload_goes_through_redis_and_reports_monotonic_progress(make_client, make_pdf, run_worker, redis_conn):
    admin = make_client("admin")
    pdf = make_pdf("queue-test", [f"Page {i}: culvert headwall inspection note number {i}." for i in range(1, 6)])
    r = _upload(admin, pdf, "MoM 90 - Queue Test")
    assert r.status_code == 201, r.text
    body = r.json()
    doc, version = body["document_id"], body["version_id"]

    # The job is in Redis, and the job row knows its RQ id
    from rq import Queue

    q = Queue(config.INGEST_QUEUE, connection=redis_conn)
    assert f"ingest-{version}-1" in q.job_ids
    with pg.worker_session() as conn:
        job = conn.execute("SELECT status, queue_job_id FROM ingestion_jobs WHERE version_id = %s", [version]).fetchone()
    assert job == {"status": "queued", "queue_job_id": f"ingest-{version}-1"}

    events = []
    pubsub = redis_conn.pubsub()
    pubsub.subscribe(f"ingest:doc:{doc}")
    pubsub.get_message(timeout=1)  # subscribe confirmation

    run_worker()

    while (msg := pubsub.get_message(timeout=0.5)) is not None:
        if msg["type"] == "message":
            events.append(json.loads(msg["data"]))
    pubsub.close()

    progress = [e["progress"] for e in events]
    stages = [e["stage"] for e in events]
    assert progress == sorted(progress), "progress must never go backwards"
    assert progress[-1] == 100 and events[-1]["status"] == "succeeded" and events[-1]["activated"]
    for stage in ("validating", "extracting", "chunking", "embedding", "indexing", "activating"):
        assert stage in stages, stage
    assert len({p for p in progress if 5 < p < 45}) >= 3, "expected per-page extraction progress"

    with pg.worker_session() as conn:
        job = conn.execute(
            "SELECT status, stage, progress, finished_at FROM ingestion_jobs WHERE version_id = %s", [version]
        ).fetchone()
    assert (job["status"], job["stage"], job["progress"]) == ("succeeded", "done", 100)
    admin.delete(f"/api/documents/{doc}")


def test_second_active_job_for_same_version_rejected(db):
    import psycopg

    with pg.worker_session() as conn:
        v = conn.execute("SELECT current_version_id AS id FROM documents WHERE title = 'Contract Conditions'").fetchone()["id"]
    with pytest.raises(psycopg.errors.UniqueViolation):
        with pg.worker_session() as conn:
            conn.execute("INSERT INTO ingestion_jobs (version_id, attempt) VALUES (%s, 50)", [v])
            conn.execute("INSERT INTO ingestion_jobs (version_id, attempt) VALUES (%s, 51)", [v])


def test_reaper_fails_jobs_whose_worker_died(make_client, make_pdf):
    admin = make_client("admin")
    r = _upload(admin, make_pdf("reaper", ["Bridge bearing inspection minutes."]), "MoM 91 - Reaper Test")
    version = r.json()["version_id"]
    with pg.worker_session() as conn:
        conn.execute(
            """UPDATE ingestion_jobs SET status = 'running', started_at = now() - interval '10 minutes',
                      heartbeat_at = now() - interval '10 minutes' WHERE version_id = %s""",
            [version],
        )
        conn.execute("UPDATE document_versions SET status = 'processing' WHERE id = %s", [version])
    assert reap_stale_jobs(timeout_s=120) >= 1
    with pg.worker_session() as conn:
        v = conn.execute("SELECT status, error_reason FROM document_versions WHERE id = %s", [version]).fetchone()
    assert v == {"status": "failed", "error_reason": "Worker lost (no heartbeat)"}
    admin.delete(f"/api/documents/{r.json()['document_id']}")


def test_enqueue_failure_marks_version_failed(make_client, make_pdf, monkeypatch):
    from app import documents_service

    admin = make_client("admin")

    def boom(*_a, **_k):
        raise ConnectionError("redis is down")

    monkeypatch.setattr(documents_service, "ingest_queue", boom)
    r = _upload(admin, make_pdf("noqueue", ["Toll plaza lighting minutes."]), "MoM 92 - No Queue")
    assert r.status_code == 503
    with pg.worker_session() as conn:
        v = conn.execute(
            """SELECT v.status, v.error_reason FROM document_versions v JOIN documents d ON d.id = v.document_id
               WHERE d.title = 'MoM 92 - No Queue'"""
        ).fetchone()
    assert v["status"] == "failed" and "queue" in v["error_reason"].lower()


def test_upload_validation(make_client, tmp_path):
    admin = make_client("admin")
    txt = tmp_path / "notes.pdf"
    txt.write_text("just text")
    with open(txt, "rb") as f:
        r = admin.post("/api/documents", files={"file": ("notes.pdf", f, "application/pdf")}, data={
            "title": "Bad", "doc_type": "mom", "date_of_issue": "2024-01-01", "effective_date": "2024-01-01"})
    assert r.status_code == 400 and "not a PDF" in r.json()["detail"]
    with open(txt, "rb") as f:
        r = admin.post("/api/documents", files={"file": ("notes.txt", f, "text/plain")}, data={
            "title": "Bad", "doc_type": "mom", "date_of_issue": "2024-01-01", "effective_date": "2024-01-01"})
    assert r.status_code == 400


# --- SSE ---

class _FakeRequest:
    """Enough of starlette's Request for documents._event_stream."""

    def __init__(self, token: str, disconnect_after: int):
        self.headers = {"authorization": f"Bearer {token}"}
        self.cookies = {}
        self._left = disconnect_after

    async def is_disconnected(self):
        self._left -= 1
        return self._left < 0


def _token(user):
    from app.auth import issue_access_token

    with pg.worker_session() as conn:
        tv = conn.execute("SELECT token_version FROM users WHERE id = %s", [user.id]).fetchone()["token_version"]
    return issue_access_token(user.id, user.role, tv)


def _collect(gen, n_events):
    async def run():
        out = []
        async for chunk in gen:
            out.append(chunk)
            if len([c for c in out if c.startswith("event:")]) >= n_events:
                break
        await gen.aclose()
        return out

    return asyncio.run(run())


def test_sse_sends_snapshot_then_published_progress(admin_user):
    from app.redis_client import publish_ingest_event

    req = _FakeRequest(_token(admin_user), disconnect_after=30)
    gen = documents._event_stream(req, admin_user, None)

    def publish_later():
        import time

        time.sleep(1.0)
        publish_ingest_event(4242, {"document_id": 4242, "version_id": 1, "stage": "embedding", "progress": 61})

    threading.Thread(target=publish_later).start()
    chunks = _collect(gen, 2)
    events = [c for c in chunks if c.startswith("event:")]
    assert events[0].startswith("event: snapshot")
    assert "jobs" in json.loads(events[0].split("data: ", 1)[1])
    progress = json.loads(events[1].split("data: ", 1)[1])
    assert progress == {"document_id": 4242, "version_id": 1, "stage": "embedding", "progress": 61}


def test_sse_closes_when_user_is_deactivated(make_client, monkeypatch):
    admin = make_client("admin")
    r = admin.post("/api/admin/users", json={"username": "temp_admin", "display_name": "Temp admin",
                                             "role": "admin", "password": "temp-admin-pass-1"})
    uid = r.json()["user"]["id"]
    with pg.worker_session() as conn:
        conn.execute("UPDATE users SET must_change_password = false WHERE id = %s", [uid])
        from app.auth import _to_context, load_user

        temp = _to_context(load_user(conn, uid))
    token = _token(temp)
    monkeypatch.setattr(documents, "SSE_HEARTBEAT_S", 0.5)
    req = _FakeRequest(token, disconnect_after=50)
    gen = documents._event_stream(req, temp, None)

    async def run():
        out = []
        async for chunk in gen:
            out.append(chunk)
            if chunk.startswith("event: snapshot"):
                await asyncio.to_thread(admin.patch, f"/api/admin/users/{uid}", json={"is_active": False})
            if chunk.startswith("event: close"):
                break
        await gen.aclose()
        return out

    chunks = asyncio.run(asyncio.wait_for(run(), timeout=20))
    assert chunks[-1].startswith("event: close")
