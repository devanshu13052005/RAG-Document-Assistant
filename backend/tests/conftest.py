import json
from pathlib import Path

import pytest

from app.db import UserContext, init_db
from app.seed_data import seed_sample_documents


@pytest.fixture(scope="session")
def seeded_db(tmp_path_factory):
    base = tmp_path_factory.mktemp("rag_test_data")
    db_path = base / "test.db"
    upload_dir = base / "uploads"
    init_db(db_path=db_path)
    seed_sample_documents(db_path=db_path, upload_dir=upload_dir)
    return db_path, upload_dir


@pytest.fixture
def head_office_user():
    return UserContext(id=2, username="headoffice", name="Chief Engineer", role="head_office", packages=["*"])


@pytest.fixture
def pkg1_user():
    return UserContext(id=3, username="eng_pkg1", name="PKG-1 Engineer", role="engineer", packages=["PKG-1"])


@pytest.fixture
def pkg2_user():
    return UserContext(id=4, username="eng_pkg2", name="PKG-2 Engineer", role="engineer", packages=["PKG-2"])
