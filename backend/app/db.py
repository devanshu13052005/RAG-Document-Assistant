import json
import sqlite3
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import List, Optional

from fastapi import Header, HTTPException

from app.config import DB_PATH

_SCHEMA = """
PRAGMA foreign_keys = ON;

CREATE TABLE IF NOT EXISTS users (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    username TEXT UNIQUE NOT NULL,
    name TEXT NOT NULL,
    role TEXT NOT NULL CHECK (role IN ('admin', 'head_office', 'engineer')),
    packages TEXT NOT NULL DEFAULT '[]'
);

CREATE TABLE IF NOT EXISTS documents (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    title TEXT NOT NULL,
    doc_type TEXT NOT NULL CHECK (doc_type IN ('contract', 'specification', 'quality_manual', 'circular', 'mom')),
    filename TEXT NOT NULL,
    file_path TEXT NOT NULL,
    date_of_issue TEXT NOT NULL,
    effective_date TEXT NOT NULL,
    package TEXT NOT NULL DEFAULT 'all',
    amends_doc_id INTEGER REFERENCES documents(id),
    amends_clause TEXT,
    version INTEGER NOT NULL DEFAULT 1,
    is_active INTEGER NOT NULL DEFAULT 1,
    status TEXT NOT NULL DEFAULT 'queued' CHECK (status IN ('queued', 'processing', 'ready', 'failed')),
    error_reason TEXT,
    page_count INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL DEFAULT (datetime('now'))
);

CREATE TABLE IF NOT EXISTS chunks (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    doc_id INTEGER NOT NULL REFERENCES documents(id) ON DELETE CASCADE,
    page_number INTEGER NOT NULL,
    chunk_index INTEGER NOT NULL,
    chunk_type TEXT NOT NULL DEFAULT 'text' CHECK (chunk_type IN ('text', 'table', 'ocr')),
    clause_numbers TEXT NOT NULL DEFAULT '[]',
    content TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_chunks_doc_id ON chunks(doc_id);

CREATE VIRTUAL TABLE IF NOT EXISTS chunks_fts USING fts5(
    chunk_id UNINDEXED,
    doc_id UNINDEXED,
    content,
    tokenize='porter unicode61'
);

CREATE TABLE IF NOT EXISTS conversations (
    id TEXT PRIMARY KEY,
    user_id INTEGER NOT NULL REFERENCES users(id),
    title TEXT NOT NULL DEFAULT 'New Chat',
    created_at TEXT NOT NULL DEFAULT (datetime('now'))
);

CREATE TABLE IF NOT EXISTS messages (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    conversation_id TEXT NOT NULL REFERENCES conversations(id) ON DELETE CASCADE,
    role TEXT NOT NULL CHECK (role IN ('user', 'assistant')),
    content TEXT NOT NULL,
    citations TEXT NOT NULL DEFAULT '[]',
    retrieved_passages TEXT NOT NULL DEFAULT '[]',
    latency_ms INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL DEFAULT (datetime('now'))
);

CREATE TABLE IF NOT EXISTS feedback (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    message_id INTEGER NOT NULL REFERENCES messages(id) ON DELETE CASCADE,
    user_id INTEGER NOT NULL REFERENCES users(id),
    rating TEXT NOT NULL CHECK (rating IN ('up', 'down')),
    comment TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL DEFAULT (datetime('now'))
);
"""


@dataclass
class UserContext:
    id: int
    username: str
    name: str
    role: str
    packages: List[str]

    @property
    def is_admin(self) -> bool:
        return self.role == "admin"

    def allowed_packages(self) -> Optional[List[str]]:
        # None means unrestricted (admin or head office)
        if self.role in ("admin", "head_office") or "*" in self.packages:
            return None
        return list({"all", *self.packages})


@contextmanager
def db_session(db_path: Optional[Path] = None):
    conn = sqlite3.connect(str(db_path or DB_PATH), check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON;")
    try:
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def init_db(db_path: Optional[Path] = None) -> None:
    defaults = [
        ("admin", "Project Admin", "admin", '["*"]'),
        ("headoffice", "Chief Engineer (Head Office)", "head_office", '["*"]'),
        ("eng_pkg1", "Ramesh Sharma (PKG-1 Engineer)", "engineer", '["PKG-1"]'),
        ("eng_pkg2", "Priya Verma (PKG-2 Engineer)", "engineer", '["PKG-2"]'),
        ("eng_pkg12", "Amit Patel (PKG-1 & PKG-2 Engineer)", "engineer", '["PKG-1", "PKG-2"]'),
    ]
    with db_session(db_path) as conn:
        conn.executescript(_SCHEMA)
        conn.executemany(
            "INSERT OR IGNORE INTO users (username, name, role, packages) VALUES (?, ?, ?, ?)",
            defaults,
        )


def delete_doc_chunks(conn: sqlite3.Connection, doc_id: int) -> None:
    conn.execute("DELETE FROM chunks_fts WHERE doc_id = ?", (doc_id,))
    conn.execute("DELETE FROM chunks WHERE doc_id = ?", (doc_id,))


def get_user_by_username(username: str) -> Optional[UserContext]:
    with db_session() as conn:
        row = conn.execute("SELECT * FROM users WHERE username = ?", (username,)).fetchone()
        if not row:
            return None
        return UserContext(
            id=row["id"],
            username=row["username"],
            name=row["name"],
            role=row["role"],
            packages=json.loads(row["packages"]),
        )


def get_current_user(x_user: Optional[str] = Header(default="headoffice")) -> UserContext:
    user = get_user_by_username((x_user or "headoffice").strip())
    if not user:
        raise HTTPException(status_code=401, detail="Unknown user")
    return user


def require_admin(x_user: Optional[str] = Header(default="admin")) -> UserContext:
    user = get_current_user(x_user)
    if not user.is_admin:
        raise HTTPException(status_code=403, detail="Admin access required")
    return user
