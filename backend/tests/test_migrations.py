"""Migrations apply and revert cleanly on an empty database; seeds are idempotent."""

import psycopg
import pytest

from app import migrate
from tests.conftest import ADMIN_URL, _recreate_database, _url_for

SCRATCH = "roaddoc_migration_test"


@pytest.fixture
def scratch_url():
    _recreate_database(SCRATCH)
    yield _url_for(SCRATCH)
    with psycopg.connect(ADMIN_URL, autocommit=True) as conn:
        conn.execute(f'DROP DATABASE IF EXISTS "{SCRATCH}" WITH (FORCE)')


def _tables(url):
    with psycopg.connect(url) as conn:
        return {r[0] for r in conn.execute("SELECT tablename FROM pg_tables WHERE schemaname = 'public'")}


def test_up_down_up(scratch_url):
    applied = migrate.up(scratch_url, verbose=False)
    assert applied == [1, 2, 3, 4, 5, 6, 7, 8]
    assert {"users", "documents", "document_versions", "chunks", "chunk_terms", "ingestion_jobs",
            "messages", "document_grants", "document_amendments"} <= _tables(scratch_url)
    assert migrate.up(scratch_url, verbose=False) == []  # idempotent

    assert migrate.down(8, scratch_url, verbose=False) == [8, 7, 6, 5, 4, 3, 2, 1]
    assert _tables(scratch_url) == {"schema_migrations"}
    assert migrate.up(scratch_url, verbose=False) == [1, 2, 3, 4, 5, 6, 7, 8]


def test_rls_enabled_on_index_tables(scratch_url):
    migrate.up(scratch_url, verbose=False)
    with psycopg.connect(scratch_url) as conn:
        rows = dict(conn.execute(
            "SELECT relname, relrowsecurity FROM pg_class WHERE relname IN ('chunks', 'chunk_terms')").fetchall())
    assert rows == {"chunks": True, "chunk_terms": True}


def test_seeds_are_idempotent(db):
    from app import pg, seed
    from tests.conftest import DEV_PASSWORD

    seed.seed_packages()
    seed.seed_users(DEV_PASSWORD)
    with pg.worker_session() as conn:
        assert conn.execute("SELECT count(*) AS n FROM packages").fetchone()["n"] >= 2
        assert conn.execute(
            "SELECT count(*) AS n FROM users WHERE username IN ('admin','headoffice','eng_pkg1','eng_pkg2','eng_pkg12')"
        ).fetchone()["n"] == 5
        assert conn.execute("SELECT count(*) AS n FROM user_packages up JOIN users u ON u.id = up.user_id "
                            "WHERE u.username = 'eng_pkg12'").fetchone()["n"] == 2


def test_user_seed_refuses_without_password():
    from app import seed

    with pytest.raises(SystemExit):
        seed.seed_users("")
