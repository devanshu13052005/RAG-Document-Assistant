"""Ingestion worker entry point: python -m app.worker

Uses RQ's SimpleWorker (jobs run in this process, no fork per job) so the 2.2 GB
embedding model is loaded once and reused. Run more worker containers to scale.
A background thread fails jobs whose heartbeat stopped (crashed worker).
"""

import logging
import threading

from rq import Queue, SimpleWorker

from app import config, embeddings
from app.ingest import reap_stale_jobs
from app.redis_client import sync_client

log = logging.getLogger("roaddoc.worker")


def _reaper(stop: threading.Event) -> None:
    while not stop.wait(60):
        try:
            n = reap_stale_jobs()
            if n:
                log.warning("marked %d stale ingestion job(s) as failed", n)
        except Exception:
            log.exception("reaper failed")


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    log.info("loading embedding model %s", embeddings.model_name())
    embeddings.warm_up()
    stop = threading.Event()
    threading.Thread(target=_reaper, args=(stop,), daemon=True).start()
    conn = sync_client()
    worker = SimpleWorker([Queue(config.INGEST_QUEUE, connection=conn)], connection=conn)
    try:
        worker.work(with_scheduler=True)  # scheduler handles RQ retry intervals
    finally:
        stop.set()


if __name__ == "__main__":
    main()
