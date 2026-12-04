"""Re-index documents in place (new chunking/embedding), without creating new versions.

    python -m app.reindex                    every ready version (current and older ones)
    python -m app.reindex --document 12      one document's ready versions
    python -m app.reindex --current-only     only the versions search uses
    add --sync to index in this process instead of queueing for the worker

Each version is rebuilt in one transaction: search keeps using the old chunks until the
new ones commit, the version stays "ready", and a failure leaves the old index in place.
Older versions are included by default so a rollback lands on the same chunking.
"""

import argparse
from typing import List, Optional

from app import documents_service as svc
from app import pg


def queue_reindex(document_id: Optional[int] = None, current_only: bool = False) -> List[svc.QueuedVersion]:
    queued = []
    with pg.worker_session() as conn:
        rows = conn.execute(
            """SELECT v.id, v.document_id, v.version_no
               FROM document_versions v JOIN documents d ON d.id = v.document_id
               WHERE v.status = 'ready' AND d.deleted_at IS NULL
                 AND (%(doc)s::bigint IS NULL OR v.document_id = %(doc)s)
                 AND (NOT %(cur)s OR d.current_version_id = v.id)
                 AND NOT EXISTS (SELECT 1 FROM ingestion_jobs j
                                 WHERE j.version_id = v.id AND j.status IN ('queued', 'running'))
               ORDER BY v.document_id, v.version_no""",
            {"doc": document_id, "cur": current_only},
        ).fetchall()
        for r in rows:
            attempt = conn.execute(
                "SELECT coalesce(max(attempt), 0) + 1 AS a FROM ingestion_jobs WHERE version_id = %s", [r["id"]]
            ).fetchone()["a"]
            conn.execute("INSERT INTO ingestion_jobs (version_id, attempt) VALUES (%s, %s)", [r["id"], attempt])
            queued.append(svc.QueuedVersion(r["document_id"], r["id"], r["version_no"], attempt))
    return queued


def main(argv=None) -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--document", type=int)
    ap.add_argument("--current-only", action="store_true")
    ap.add_argument("--sync", action="store_true")
    args = ap.parse_args(argv)

    queued = queue_reindex(args.document, args.current_only)
    if args.sync:
        from app.ingest import run_ingestion

        for qv in queued:
            print(f"version {qv.version_id}: {run_ingestion(qv.version_id)}")
    else:
        for qv in queued:
            svc.enqueue_ingestion(qv)
    print(f"re-index {'done' if args.sync else 'queued'} for {len(queued)} version(s)")


if __name__ == "__main__":
    main()
