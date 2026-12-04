"""Test fixtures: a real Postgres (pgvector) and Redis.

Start them with:  ./scripts/test-services.sh up   (or set TEST_PG_ADMIN_URL / TEST_REDIS_URL)

Each test session creates a fresh database `roaddoc_test`, applies the migrations, seeds
packages, the 5 demo users and the sample documents (indexed synchronously), and talks
to it as the RLS-restricted roaddoc_app role, the same way production does.

EMBEDDING_BACKEND defaults to "hash" (lexical, seconds). Set RUN_MODEL_TESTS=1 to also run
the tests that load multilingual-e5-large.
"""

import os
import tempfile
from pathlib import Path

import pytest

ADMIN_URL = os.getenv("TEST_PG_ADMIN_URL", "postgresql://postgres:test@localhost:55432/postgres")
REDIS_URL = os.getenv("TEST_REDIS_URL", "redis://localhost:56379/15")
TEST_DB = "roaddoc_test"
APP_PASSWORD = "app-test-password"
DEV_PASSWORD = "dev-test-password"


def _url_for(db: str, user: str = None, password: str = None) -> str:
    from psycopg.conninfo import conninfo_to_dict, make_conninfo

    info = conninfo_to_dict(ADMIN_URL)
    info["dbname"] = db
    if user:
        info["user"], info["password"] = user, password
    return make_conninfo(**info)


# Configure the app before any app module is imported
_DATA_DIR = tempfile.mkdtemp(prefix="roaddoc-test-")
# Empty, not unset: python-dotenv would otherwise load real keys from the repo's .env
for key in ("GEMINI_API_KEY", "OPENAI_API_KEY", "DEEPSEEK_API_KEY", "SEED_DEV_PASSWORD",
            "POSTGRES_HOST", "POSTGRES_PASSWORD", "APP_DB_PASSWORD"):
    os.environ[key] = ""
os.environ.update({
    "LLM_PROVIDER": "extractive",
    "EMBEDDING_BACKEND": os.getenv("EMBEDDING_BACKEND", "hash"),
    "EMBEDDING_CACHE_DIR": os.getenv("EMBEDDING_CACHE_DIR", str(Path.home() / ".cache" / "roaddoc-models")),
    "JWT_SECRET": "test-secret-" + "x" * 40,
    "DATA_DIR": _DATA_DIR,
    "REDIS_URL": REDIS_URL,
    "DATABASE_URL": _url_for(TEST_DB, "roaddoc_app", APP_PASSWORD),
    "DATABASE_URL_WORKER": _url_for(TEST_DB),
    "LOGIN_MAX_ATTEMPTS_PER_MIN": "5",
})


def pytest_configure(config):
    config.addinivalue_line("markers", "model: needs the multilingual-e5-large model (RUN_MODEL_TESTS=1)")


def pytest_collection_modifyitems(config, items):
    if os.getenv("RUN_MODEL_TESTS") == "1":
        return
    skip = pytest.mark.skip(reason="set RUN_MODEL_TESTS=1 to load multilingual-e5-large")
    for item in items:
        if "model" in item.keywords:
            item.add_marker(skip)


def _recreate_database(name: str) -> None:
    import psycopg

    with psycopg.connect(ADMIN_URL, autocommit=True) as conn:
        conn.execute(
            "SELECT pg_terminate_backend(pid) FROM pg_stat_activity WHERE datname = %s AND pid <> pg_backend_pid()",
            [name],
        )
        conn.execute(f'DROP DATABASE IF EXISTS "{name}"')
        conn.execute(f'CREATE DATABASE "{name}"')
        if not conn.execute("SELECT 1 FROM pg_roles WHERE rolname = 'roaddoc_app'").fetchone():
            conn.execute("CREATE ROLE roaddoc_app LOGIN NOSUPERUSER NOBYPASSRLS")
        conn.execute(f"ALTER ROLE roaddoc_app PASSWORD '{APP_PASSWORD}'")


@pytest.fixture(scope="session")
def db():
    """Migrated + seeded test database. Returns a dict of demo users by username."""
    import redis

    from app import migrate, pg, seed
    from app.auth import _to_context, load_user

    _recreate_database(TEST_DB)
    redis.Redis.from_url(REDIS_URL).flushdb()
    migrate.up(os.environ["DATABASE_URL_WORKER"], verbose=False)
    seed.seed_packages()
    seed.seed_users(DEV_PASSWORD)
    seed.seed_demo(sync=True)

    users = {}
    with pg.worker_session() as conn:
        for r in conn.execute("SELECT id, username::text AS username FROM users"):
            users[r["username"]] = _to_context(load_user(conn, r["id"]))
    yield users
    pg.close_pools()


@pytest.fixture
def head_office_user(db):
    return db["headoffice"]


@pytest.fixture
def pkg1_user(db):
    return db["eng_pkg1"]


@pytest.fixture
def pkg2_user(db):
    return db["eng_pkg2"]


@pytest.fixture
def admin_user(db):
    return db["admin"]


@pytest.fixture
def make_client(db):
    """make_client("eng_pkg1") -> a TestClient logged in as that user (cookies)."""
    from fastapi.testclient import TestClient

    from app.main import app

    clients = []

    def _make(username=None, password=DEV_PASSWORD):
        client = TestClient(app, headers={"X-Requested-With": "XMLHttpRequest"})
        client.__enter__()
        clients.append(client)
        if username:
            r = client.post("/api/auth/login", json={"username": username, "password": password})
            assert r.status_code == 200, r.text
        return client

    yield _make
    for c in clients:
        c.__exit__(None, None, None)


@pytest.fixture
def redis_conn(db):
    from app.redis_client import sync_client

    return sync_client()


@pytest.fixture
def run_worker(redis_conn):
    """Drain the ingest queue in-process, the way app.worker does (SimpleWorker)."""
    from rq import Queue, SimpleWorker

    from app import config

    def _run():
        q = Queue(config.INGEST_QUEUE, connection=redis_conn)
        SimpleWorker([q], connection=redis_conn).work(burst=True)

    return _run


@pytest.fixture
def make_pdf(tmp_path):
    """make_pdf("name", ["page 1 text", ...]) -> Path of a text PDF."""
    from app.seed_data import _make_text_pdf

    def _make(name, pages):
        path = tmp_path / f"{name}.pdf"
        _make_text_pdf(path, [(f"{name} (Page {i + 1})", [text]) for i, text in enumerate(pages)])
        return path

    return _make
