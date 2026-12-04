"""Seeding.

    python -m app.seed packages          db/seeds/001_packages.sql (all environments)
    SEED_DEV_PASSWORD=... python -m app.seed users
                                         db/seeds/002_dev_users.sql (dev/demo only)
    python -m app.seed demo [--sync]     sample PDFs (or docs/manifest.json) through the
                                         normal upload pipeline; documents whose title already
                                         exists are skipped, so new samples are added on upgrade.
                                         Default: enqueue for the worker. --sync: index here.
    python -m app.seed all [--sync]      all three
"""

import os
import sys
import tempfile
from pathlib import Path
from typing import List, Optional

from app import config, pg, storage
from app import documents_service as svc

SEEDS_DIR = Path(__file__).resolve().parent.parent / "db" / "seeds"
DOCS_DIR = Path(__file__).resolve().parent.parent / "docs"


def seed_packages() -> None:
    with pg.worker_session() as conn:
        conn.execute((SEEDS_DIR / "001_packages.sql").read_text(encoding="utf-8"))
    print("seeded packages")


def seed_users(password: Optional[str] = None) -> None:
    password = password or os.getenv("SEED_DEV_PASSWORD", "")
    if len(password) < 10:
        sys.exit("Refusing to seed users: set SEED_DEV_PASSWORD (at least 10 characters)")
    sql = (SEEDS_DIR / "002_dev_users.sql").read_text(encoding="utf-8")
    sql = "\n".join(line for line in sql.splitlines() if not line.lstrip().startswith("--"))
    with pg.worker_session() as conn:
        for stmt in (s.strip() for s in sql.split(";")):
            if stmt:
                conn.execute(stmt, {"dev_password": password} if "%(dev_password)s" in stmt else None)
    print("seeded dev users")


def load_specs(seed_dir: Path) -> List[dict]:
    from app.seed_data import generate_sample_pdfs, load_manifest

    if (DOCS_DIR / "manifest.json").exists():
        specs = load_manifest(DOCS_DIR)
    else:
        specs = generate_sample_pdfs(seed_dir)
    # Targets before the circulars that amend them
    return sorted(specs, key=lambda s: s["doc_type"] == "circular")


def ingest_specs(specs: List[dict], sync: bool) -> List[svc.QueuedVersion]:
    queued = []
    with pg.worker_session() as conn:
        admin = conn.execute("SELECT id FROM users WHERE username = 'admin'").fetchone()
        existing = {r["title"]: r["id"] for r in conn.execute(
            "SELECT id, title FROM documents WHERE deleted_at IS NULL")}
    admin_id = admin["id"] if admin else None
    ids_by_title = dict(existing)
    for s in specs:
        if s["title"] in existing:
            continue
        amendments = []
        if s.get("amends"):
            target = ids_by_title.get(s["amends"])
            if not target:
                print(f"[seed] '{s['title']}' amends unknown document '{s['amends']}', skipping link")
            else:
                amendments.append((target, s["amends_clause"]))
        staged = storage.stage_local_file(Path(s["path"]))
        try:
            with pg.worker_session() as conn:
                qv = svc.create_document(
                    conn, title=s["title"], doc_type=s["doc_type"], package=s.get("package"),
                    date_of_issue=s["date_of_issue"], effective_date=s["effective_date"],
                    staged=staged, user_id=admin_id, amendments=amendments,
                )
        finally:
            storage.discard(staged)
        ids_by_title[s["title"]] = qv.document_id
        queued.append(qv)
        if not sync:
            svc.enqueue_ingestion(qv)

    if sync:
        from app.ingest import run_ingestion

        for qv in queued:
            result = run_ingestion(qv.version_id)
            print(f"[seed] indexed version {qv.version_id}: {result}")
    return queued


def seed_demo(sync: bool = False) -> None:
    with tempfile.TemporaryDirectory() as tmp:
        queued = ingest_specs(load_specs(Path(tmp)), sync=sync)
    if queued:
        print(f"seeded {len(queued)} demo documents ({'indexed' if sync else 'queued for the worker'})")
    else:
        print("demo documents already present")


def main(argv: List[str]) -> None:
    cmd = argv[0] if argv else "all"
    sync = "--sync" in argv
    config.UPLOAD_DIR.mkdir(parents=True, exist_ok=True)
    if cmd in ("packages", "all"):
        seed_packages()
    if cmd in ("users", "all"):
        if cmd == "all" and not os.getenv("SEED_DEV_PASSWORD"):
            print("SEED_DEV_PASSWORD not set; dev users not seeded")
        else:
            seed_users()
    if cmd in ("demo", "all"):
        seed_demo(sync=sync)
    if cmd not in ("packages", "users", "demo", "all"):
        sys.exit(f"unknown command {cmd!r}")


if __name__ == "__main__":
    main(sys.argv[1:])
