"""Minimal SQL migration runner for backend/db/migrations/NNNN_name.{up,down}.sql.

    python -m app.migrate up            apply all pending migrations
    python -m app.migrate down [N]      roll back the last N (default 1)
    python -m app.migrate status

Each migration runs in its own transaction; an advisory lock stops two runners
(e.g. two containers starting together) from applying the same migration.
"""

import re
import sys
from pathlib import Path
from typing import List, Optional, Tuple

import psycopg

from app import config

MIGRATIONS_DIR = Path(__file__).resolve().parent.parent / "db" / "migrations"
_LOCK_KEY = 7_204_311  # arbitrary, stable
_NAME_RE = re.compile(r"^(\d{4})_([a-z0-9_]+)\.(up|down)\.sql$")


def _migrations() -> List[Tuple[int, str]]:
    found = {}
    for f in MIGRATIONS_DIR.iterdir():
        m = _NAME_RE.match(f.name)
        if m:
            found.setdefault(int(m.group(1)), m.group(2))
    return sorted(found.items())


def _file(version: int, name: str, direction: str) -> Path:
    return MIGRATIONS_DIR / f"{version:04d}_{name}.{direction}.sql"


def _connect(url: Optional[str]) -> psycopg.Connection:
    conn = psycopg.connect(url or config.DATABASE_URL_WORKER, autocommit=True)
    conn.execute("SELECT pg_advisory_lock(%s)", [_LOCK_KEY])
    conn.execute(
        """CREATE TABLE IF NOT EXISTS schema_migrations (
               version integer PRIMARY KEY,
               name text NOT NULL,
               applied_at timestamptz NOT NULL DEFAULT now())"""
    )
    return conn


def _applied(conn: psycopg.Connection) -> List[int]:
    return [r[0] for r in conn.execute("SELECT version FROM schema_migrations ORDER BY version")]


def up(url: Optional[str] = None, verbose: bool = True) -> List[int]:
    conn = _connect(url)
    done = []
    try:
        applied = set(_applied(conn))
        for version, name in _migrations():
            if version in applied:
                continue
            sql = _file(version, name, "up").read_text(encoding="utf-8")
            with conn.transaction():
                conn.execute(sql)
                conn.execute("INSERT INTO schema_migrations (version, name) VALUES (%s, %s)", [version, name])
            done.append(version)
            if verbose:
                print(f"applied {version:04d}_{name}")
    finally:
        conn.close()
    return done


def down(steps: int = 1, url: Optional[str] = None, verbose: bool = True) -> List[int]:
    conn = _connect(url)
    undone = []
    try:
        names = dict(_migrations())
        for version in list(reversed(_applied(conn)))[:steps]:
            sql = _file(version, names[version], "down").read_text(encoding="utf-8")
            with conn.transaction():
                conn.execute(sql)
                conn.execute("DELETE FROM schema_migrations WHERE version = %s", [version])
            undone.append(version)
            if verbose:
                print(f"reverted {version:04d}_{names[version]}")
    finally:
        conn.close()
    return undone


def main(argv: List[str]) -> None:
    cmd = argv[0] if argv else "up"
    if cmd == "up":
        up()
    elif cmd == "down":
        down(int(argv[1]) if len(argv) > 1 else 1)
    elif cmd == "status":
        conn = _connect(None)
        applied = set(_applied(conn))
        conn.close()
        for version, name in _migrations():
            print(f"{'[x]' if version in applied else '[ ]'} {version:04d}_{name}")
    else:
        sys.exit(f"unknown command {cmd!r}; use up | down [N] | status")


if __name__ == "__main__":
    main(sys.argv[1:])
