"""Postgres connection pools.

Two pools:
  app     - DATABASE_URL, role roaddoc_app; row-level security on chunks applies.
            Every transaction sets app.user_id so RLS knows who is asking.
  worker  - DATABASE_URL_WORKER, the schema owner; used by the ingestion worker,
            migrations and seeds, which must write chunks for every document.
"""

import threading
from contextlib import contextmanager
from typing import Iterator, Optional

import psycopg
from pgvector.psycopg import register_vector
from psycopg.rows import dict_row
from psycopg_pool import ConnectionPool

from app import config

_lock = threading.Lock()
_pools: dict = {}


def _configure(conn: psycopg.Connection) -> None:
    register_vector(conn)
    conn.commit()  # register_vector runs a catalog query; close that implicit transaction


def _pool(kind: str) -> ConnectionPool:
    with _lock:
        pool = _pools.get(kind)
        if pool is None:
            url = config.DATABASE_URL if kind == "app" else config.DATABASE_URL_WORKER
            pool = ConnectionPool(
                url,
                min_size=1,
                max_size=10,
                kwargs={"row_factory": dict_row, "autocommit": False},
                configure=_configure,
                open=True,
                name=f"roaddoc-{kind}",
            )
            _pools[kind] = pool
        return pool


def close_pools() -> None:
    with _lock:
        for pool in _pools.values():
            pool.close()
        _pools.clear()


@contextmanager
def session(user_id: Optional[int] = None) -> Iterator[psycopg.Connection]:
    """API transaction. user_id=None means "nobody": RLS then returns no chunk rows."""
    with _pool("app").connection() as conn:
        with conn.transaction():
            conn.execute("SELECT set_config('app.user_id', %s, true)", ["" if user_id is None else str(user_id)])
            yield conn


@contextmanager
def worker_session() -> Iterator[psycopg.Connection]:
    """Owner transaction for the worker, migrations and seeds."""
    with _pool("worker").connection() as conn:
        with conn.transaction():
            yield conn
