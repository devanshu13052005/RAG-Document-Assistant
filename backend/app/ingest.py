"""Ingestion pipeline: one RQ job per (version, attempt).

Stages and progress ranges reported to ingestion_jobs and Redis pub/sub:
  validating  0-5    open the PDF, page limit
  extracting  5-45   text, intact tables, OCR for image-only pages (stage shows "ocr" then)
  chunking    45-48  structure tree, BM25 terms (with heading path) + token counts
  embedding   48-90  multilingual-e5-large, in batches
  indexing    90-97  write chunks + postings
  activating  97-100 make this version current (one transaction, row lock on the document)

A failed version never becomes current, so the previous version keeps answering.
Re-indexing (a new job attempt on a version that is already ready) rebuilds the tree,
chunks and embeddings in one transaction: readers see the old index until it commits, the
version never leaves "ready", and a failed re-index leaves the old index in place.

Transient infrastructure errors (DB/Redis connection) are re-raised so RQ retries them;
everything else marks the version failed with a readable reason.
"""

import logging
import threading
import time
from typing import Optional

import fitz
import psycopg
import redis
from rq import get_current_job

from app import config, embeddings, pg, storage
from app.pdf_processor import extract_document
from app.redis_client import publish_ingest_event
from app.textproc import term_frequencies

log = logging.getLogger(__name__)

TRANSIENT_ERRORS = (psycopg.OperationalError, redis.ConnectionError, redis.TimeoutError)


class IngestError(Exception):
    """A problem with the document itself; not retried."""


class Progress:
    def __init__(self, job_id: int, version_id: int, document_id: int, version_no: int):
        self.job_id = job_id
        self.version_id = version_id
        self.document_id = document_id
        self.version_no = version_no
        self.stage = "queued"
        self.pct = 0
        self._last_write = 0.0
        self._stop = threading.Event()
        self._beat = threading.Thread(target=self._heartbeat, daemon=True)

    def start(self) -> None:
        self._beat.start()

    def stop(self) -> None:
        self._stop.set()

    def _heartbeat(self) -> None:
        # Keeps the job alive during long single steps (big OCR page, slow embedding batch)
        while not self._stop.wait(30):
            try:
                with pg.worker_session() as conn:
                    conn.execute("UPDATE ingestion_jobs SET heartbeat_at = now() WHERE id = %s", [self.job_id])
            except Exception:
                log.exception("heartbeat failed")

    def event(self, status: str = "running", **extra) -> dict:
        return {
            "document_id": self.document_id,
            "version_id": self.version_id,
            "version_no": self.version_no,
            "status": status,
            "stage": self.stage,
            "progress": self.pct,
            **extra,
        }

    def report(self, stage: str, pct: float, force: bool = False) -> None:
        pct = max(self.pct, min(100, int(pct)))  # progress never goes backwards
        stage_changed = stage != self.stage
        self.stage, self.pct = stage, pct
        now = time.monotonic()
        if force or stage_changed or now - self._last_write >= 1.0:
            self._last_write = now
            with pg.worker_session() as conn:
                conn.execute(
                    """UPDATE ingestion_jobs SET stage = %s, progress = %s, heartbeat_at = now()
                       WHERE id = %s""",
                    [stage, pct, self.job_id],
                )
        publish_ingest_event(self.document_id, self.event())


def index_text(title: str, chunk) -> str:
    """What BM25 and the embedder see: title › heading path, then the chunk text."""
    head = f"{title} › {chunk.heading_path}" if chunk.heading_path else title
    return f"{head}\n{chunk.content}"


def _start(version_id: int) -> Optional[dict]:
    with pg.worker_session() as conn:
        row = conn.execute(
            """SELECT v.id AS version_id, v.document_id, v.version_no, v.storage_path, v.status,
                      d.title, d.doc_type, j.id AS job_id, j.attempt
               FROM document_versions v
               JOIN documents d ON d.id = v.document_id
               JOIN ingestion_jobs j ON j.version_id = v.id AND j.status IN ('queued', 'running')
               WHERE v.id = %s
               ORDER BY j.attempt DESC LIMIT 1
               FOR UPDATE OF j""",
            [version_id],
        ).fetchone()
        if not row:
            return None  # job was cancelled or already finished (duplicate delivery)
        conn.execute(
            """UPDATE ingestion_jobs SET status = 'running', stage = 'validating', progress = 0,
                      started_at = coalesce(started_at, now()), heartbeat_at = now(), error = NULL
               WHERE id = %s""",
            [row["job_id"]],
        )
        row["reindex"] = row["status"] == "ready"
        if not row["reindex"]:
            conn.execute(
                "UPDATE document_versions SET status = 'processing', error_reason = NULL WHERE id = %s",
                [version_id],
            )
    return row


def _write_index(conn, version_id: int, document_id: int, nodes, chunks, tfs, vectors) -> None:
    # Idempotent on retry / re-index: replace anything previously written for this version
    conn.execute("DELETE FROM chunks WHERE version_id = %s", [version_id])
    conn.execute("DELETE FROM doc_nodes WHERE version_id = %s", [version_id])
    with conn.cursor().copy(
        "COPY doc_nodes (version_id, document_id, ord, parent_ord, level, kind, number, heading, path, "
        "start_page, end_page) FROM STDIN"
    ) as copy:
        for n in nodes:
            copy.write_row((version_id, document_id, n.ord, n.parent_ord, n.level, n.kind, n.number,
                            n.heading[:500], n.path[:2000], n.start_page, n.end_page))
    ids = []
    for ch, tf, vec in zip(chunks, tfs, vectors):
        row = conn.execute(
            """INSERT INTO chunks (version_id, document_id, page_number, chunk_index, chunk_type,
                                   clause_numbers, content, token_count, embedding, node_ord, node_number,
                                   node_numbers, heading_path, part_no, part_count)
               VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s) RETURNING id""",
            [version_id, document_id, ch.page_number, ch.chunk_index, ch.chunk_type,
             ch.clause_numbers, ch.content, sum(tf.values()), vec, ch.node_ord, ch.node_number,
             ch.node_numbers, ch.heading_path[:2000], ch.part_no, ch.part_count],
        ).fetchone()
        ids.append(row["id"])
    with conn.cursor().copy("COPY chunk_terms (term, chunk_id, document_id, tf) FROM STDIN") as copy:
        for chunk_id, tf in zip(ids, tfs):
            for term, n in tf.items():
                copy.write_row((term, chunk_id, document_id, n))


def _refresh_ready(conn, version_id: int, page_count: int) -> None:
    conn.execute(
        "UPDATE document_versions SET embedding_model = %s, page_count = %s WHERE id = %s",
        [embeddings.model_name(), page_count, version_id],
    )


def _activate(conn, version_id: int, document_id: int, page_count: int) -> bool:
    doc = conn.execute(
        """SELECT d.current_version_id, cv.version_no AS current_no
           FROM documents d LEFT JOIN document_versions cv ON cv.id = d.current_version_id
           WHERE d.id = %s FOR UPDATE OF d""",
        [document_id],
    ).fetchone()
    v = conn.execute(
        """UPDATE document_versions
           SET status = 'ready', ready_at = now(), embedding_model = %s, page_count = %s, error_reason = NULL
           WHERE id = %s RETURNING version_no, created_at""",
        [embeddings.model_name(), page_count, version_id],
    ).fetchone()
    rolled_back_since = conn.execute(
        """SELECT 1 FROM document_version_events
           WHERE document_id = %s AND event_type = 'rolled_back' AND created_at > %s""",
        [document_id, v["created_at"]],
    ).fetchone()
    # Become current if this is the newest version, unless an admin rolled back after it
    # was uploaded (we never silently undo an admin's rollback).
    activate = doc["current_version_id"] is None or (
        doc["current_no"] < v["version_no"] and not rolled_back_since
    )
    if activate:
        conn.execute("UPDATE documents SET current_version_id = %s WHERE id = %s", [version_id, document_id])
        conn.execute(
            """INSERT INTO document_version_events (document_id, event_type, from_version_id, to_version_id)
               VALUES (%s, 'activated', %s, %s)""",
            [document_id, doc["current_version_id"], version_id],
        )
    return activate


def _fail(job: dict, reason: str) -> None:
    reason = reason[:500]
    with pg.worker_session() as conn:
        conn.execute(
            """UPDATE ingestion_jobs SET status = 'failed', error = %s, finished_at = now()
               WHERE id = %s""",
            [reason, job["job_id"]],
        )
        if job.get("reindex"):
            return  # the version keeps its previous, working index
        conn.execute(
            "UPDATE document_versions SET status = 'failed', error_reason = %s WHERE id = %s",
            [reason, job["version_id"]],
        )
        conn.execute(
            """INSERT INTO document_version_events (document_id, event_type, to_version_id, note)
               VALUES (%s, 'failed', %s, %s)""",
            [job["document_id"], job["version_id"], reason],
        )


def run_ingestion(version_id: int) -> dict:
    job = _start(version_id)
    if job is None:
        return {"version_id": version_id, "skipped": True}

    progress = Progress(job["job_id"], version_id, job["document_id"], job["version_no"])
    progress.start()
    try:
        progress.report("validating", 1, force=True)
        path = storage.resolve(job["storage_path"])
        if not path.exists():
            raise IngestError("PDF file missing from storage")
        try:
            with fitz.open(str(path)) as pdf:
                pages = len(pdf)
        except Exception as exc:
            raise IngestError(f"Could not open PDF: {exc}") from exc
        if pages == 0:
            raise IngestError("PDF has no pages")
        if pages > config.MAX_PDF_PAGES:
            raise IngestError(f"PDF has {pages} pages; the limit is {config.MAX_PDF_PAGES}")
        progress.report("extracting", 5)

        def on_page(done: int, total: int, used_ocr: bool) -> None:
            progress.report("ocr" if used_ocr else "extracting", 5 + 40 * done / total)

        title = job["title"]
        extracted = extract_document(path, on_page=on_page, title=title)
        page_count, chunks = extracted.page_count, extracted.chunks
        if not chunks:
            raise IngestError("No readable text, tables, or OCR content found in PDF")

        progress.report("chunking", 45)
        # Index the heading path with the text, so a sub-clause is found by its parents' words
        texts = [index_text(title, ch) for ch in chunks]
        tfs = [term_frequencies(t) for t in texts]
        progress.report("chunking", 48)

        vectors = []
        batch = max(1, config.EMBEDDING_BATCH)
        for i in range(0, len(texts), batch):
            vectors.extend(embeddings.embed_passages(texts[i : i + batch]))
            progress.report("embedding", 48 + 42 * min(len(texts), i + batch) / len(texts))

        progress.report("indexing", 90, force=True)
        with pg.worker_session() as conn:
            _write_index(conn, version_id, job["document_id"], extracted.nodes, chunks, tfs, vectors)
            progress.report("activating", 97)
            if job["reindex"]:
                _refresh_ready(conn, version_id, page_count)
                activated = False
            else:
                activated = _activate(conn, version_id, job["document_id"], page_count)
            conn.execute(
                """UPDATE ingestion_jobs SET status = 'succeeded', stage = 'done', progress = 100,
                          finished_at = now(), heartbeat_at = now()
                   WHERE id = %s""",
                [job["job_id"]],
            )
        progress.stage, progress.pct = "done", 100
        publish_ingest_event(job["document_id"], progress.event("succeeded", activated=activated, chunks=len(chunks)))
        return {"version_id": version_id, "chunks": len(chunks), "activated": activated}

    except TRANSIENT_ERRORS as exc:
        rq_job = get_current_job()
        if rq_job is not None and (rq_job.retries_left or 0) > 0:
            log.warning("transient error on version %s, RQ will retry: %s", version_id, exc)
            raise
        _fail(job, f"Infrastructure error: {exc}")
        publish_ingest_event(job["document_id"], progress.event("failed", error=str(exc)[:500]))
        return {"version_id": version_id, "failed": True}
    except Exception as exc:
        reason = str(exc) if isinstance(exc, IngestError) else f"{type(exc).__name__}: {exc}"
        log.exception("ingestion failed for version %s", version_id)
        _fail(job, reason)
        publish_ingest_event(job["document_id"], progress.event("failed", error=reason[:500]))
        return {"version_id": version_id, "failed": True}
    finally:
        progress.stop()


def reap_stale_jobs(timeout_s: int = None) -> int:
    """Fail 'running' jobs whose worker stopped sending heartbeats."""
    timeout_s = timeout_s or config.JOB_HEARTBEAT_TIMEOUT_S
    with pg.worker_session() as conn:
        rows = conn.execute(
            """UPDATE ingestion_jobs j SET status = 'failed', error = 'Worker lost (no heartbeat)',
                      finished_at = now()
               WHERE j.status = 'running' AND j.heartbeat_at < now() - make_interval(secs => %s)
               RETURNING j.version_id""",
            [timeout_s],
        ).fetchall()
        for r in rows:
            v = conn.execute(
                """UPDATE document_versions SET status = 'failed', error_reason = 'Worker lost (no heartbeat)'
                   WHERE id = %s AND status = 'processing' RETURNING document_id""",
                [r["version_id"]],
            ).fetchone()
            if v:
                publish_ingest_event(v["document_id"], {
                    "document_id": v["document_id"], "version_id": r["version_id"],
                    "status": "failed", "error": "Worker lost (no heartbeat)",
                })
    return len(rows)
