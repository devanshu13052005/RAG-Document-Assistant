"""Admin endpoints: users, package assignments, packages, feedback, answer metrics."""

import re
from typing import List, Optional

import psycopg
from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field

from app import config, pg
from app.auth import ROLES, UserContext, bump_token_version, hash_password, require_admin

router = APIRouter(prefix="/api/admin", tags=["admin"])


class UserCreate(BaseModel):
    username: str = Field(min_length=3, max_length=64, pattern=r"^[A-Za-z0-9_.-]+$")
    display_name: str = Field(min_length=1, max_length=120)
    role: str
    password: str = Field(min_length=10, max_length=256)
    packages: List[str] = []


class UserPatch(BaseModel):
    display_name: Optional[str] = Field(default=None, min_length=1, max_length=120)
    role: Optional[str] = None
    is_active: Optional[bool] = None
    password: Optional[str] = Field(default=None, min_length=10, max_length=256)


class PackagesPut(BaseModel):
    packages: List[str]


class PackageCreate(BaseModel):
    code: str = Field(pattern=r"^[A-Z0-9-]{1,32}$")
    name: str = Field(min_length=1, max_length=200)


def _user_rows(conn, user_id: Optional[int] = None):
    return conn.execute(
        f"""SELECT u.id, u.username::text AS username, u.display_name, u.role, u.is_active,
                   u.must_change_password, u.last_login_at,
                   coalesce(array_agg(up.package_code ORDER BY up.package_code)
                            FILTER (WHERE up.package_code IS NOT NULL), '{{}}') AS packages
            FROM users u LEFT JOIN user_packages up ON up.user_id = u.id
            {"WHERE u.id = %s" if user_id else ""}
            GROUP BY u.id ORDER BY u.id""",
        [user_id] if user_id else [],
    ).fetchall()


def _set_packages(conn, user_id: int, packages: List[str], admin_id: int) -> None:
    codes = sorted({p.strip() for p in packages if p.strip()})
    if codes:
        known = {r["code"] for r in conn.execute("SELECT code FROM packages WHERE code = ANY(%s)", [codes])}
        unknown = set(codes) - known
        if unknown:
            raise HTTPException(status_code=400, detail=f"Unknown package(s): {', '.join(sorted(unknown))}")
    conn.execute("DELETE FROM user_packages WHERE user_id = %s AND NOT (package_code = ANY(%s))", [user_id, codes])
    for code in codes:
        conn.execute(
            """INSERT INTO user_packages (user_id, package_code, granted_by) VALUES (%s, %s, %s)
               ON CONFLICT DO NOTHING""",
            [user_id, code, admin_id],
        )


@router.get("/users")
def list_users(admin: UserContext = Depends(require_admin)):
    with pg.session(admin.id) as conn:
        return {"users": _user_rows(conn)}


@router.post("/users", status_code=201)
def create_user(req: UserCreate, admin: UserContext = Depends(require_admin)):
    if req.role not in ROLES:
        raise HTTPException(status_code=400, detail="Invalid role")
    with pg.session(admin.id) as conn:
        try:
            with conn.transaction():
                row = conn.execute(
                    """INSERT INTO users (username, display_name, password_hash, role, must_change_password)
                       VALUES (%s, %s, %s, %s, true) RETURNING id""",
                    [req.username, req.display_name.strip(), hash_password(req.password), req.role],
                ).fetchone()
        except psycopg.errors.UniqueViolation:
            raise HTTPException(status_code=409, detail="Username already exists")
        _set_packages(conn, row["id"], req.packages, admin.id)
        return {"user": _user_rows(conn, row["id"])[0]}


@router.patch("/users/{user_id}")
def patch_user(user_id: int, req: UserPatch, admin: UserContext = Depends(require_admin)):
    if req.role is not None and req.role not in ROLES:
        raise HTTPException(status_code=400, detail="Invalid role")
    if user_id == admin.id and (req.is_active is False or (req.role and req.role != "admin")):
        raise HTTPException(status_code=400, detail="You cannot demote or deactivate yourself")
    with pg.session(admin.id) as conn:
        if not conn.execute("SELECT 1 FROM users WHERE id = %s", [user_id]).fetchone():
            raise HTTPException(status_code=404, detail="User not found")
        if req.display_name is not None:
            conn.execute("UPDATE users SET display_name = %s WHERE id = %s", [req.display_name.strip(), user_id])
        if req.role is not None:
            # Takes effect on the next request: the role is read from the database every time
            conn.execute("UPDATE users SET role = %s WHERE id = %s", [req.role, user_id])
        if req.password is not None:
            conn.execute(
                "UPDATE users SET password_hash = %s, must_change_password = true WHERE id = %s",
                [hash_password(req.password), user_id],
            )
            bump_token_version(conn, user_id)
        if req.is_active is not None:
            conn.execute("UPDATE users SET is_active = %s WHERE id = %s", [req.is_active, user_id])
            if not req.is_active:
                bump_token_version(conn, user_id)  # ends sessions, refresh tokens and SSE streams
        return {"user": _user_rows(conn, user_id)[0]}


@router.put("/users/{user_id}/packages")
def put_user_packages(user_id: int, req: PackagesPut, admin: UserContext = Depends(require_admin)):
    with pg.session(admin.id) as conn:
        if not conn.execute("SELECT 1 FROM users WHERE id = %s", [user_id]).fetchone():
            raise HTTPException(status_code=404, detail="User not found")
        _set_packages(conn, user_id, req.packages, admin.id)
        return {"user": _user_rows(conn, user_id)[0]}


@router.post("/packages", status_code=201)
def create_package(req: PackageCreate, admin: UserContext = Depends(require_admin)):
    with pg.session(admin.id) as conn:
        row = conn.execute(
            "INSERT INTO packages (code, name) VALUES (%s, %s) ON CONFLICT DO NOTHING RETURNING code",
            [req.code, req.name.strip()],
        ).fetchone()
    if not row:
        raise HTTPException(status_code=409, detail="Package already exists")
    return {"code": row["code"]}


@router.get("/feedback")
def admin_feedback(admin: UserContext = Depends(require_admin)):
    with pg.session(admin.id) as conn:
        rows = conn.execute(
            """SELECT f.id, f.rating, f.comment, f.created_at, u.display_name AS user_name,
                      m.content AS answer, m.latency_ms, m.cost_usd,
                      (SELECT um.content FROM messages um
                       WHERE um.conversation_id = m.conversation_id AND um.role = 'user' AND um.id < m.id
                       ORDER BY um.id DESC LIMIT 1) AS question
               FROM feedback f
               JOIN users u ON f.user_id = u.id
               JOIN messages m ON f.message_id = m.id
               ORDER BY f.created_at DESC"""
        ).fetchall()
    for r in rows:
        r["cost_usd"] = float(r["cost_usd"]) if r["cost_usd"] is not None else None
    return {"feedback": rows}


@router.get("/stats")
def admin_stats(admin: UserContext = Depends(require_admin)):
    with pg.session(admin.id) as conn:
        s = conn.execute(
            """SELECT count(*) AS total_answers,
                      coalesce(avg(latency_ms), 0)::float AS avg_latency_ms,
                      coalesce(percentile_cont(0.95) WITHIN GROUP (ORDER BY latency_ms), 0)::float AS p95_latency_ms,
                      coalesce(sum(prompt_tokens), 0) AS prompt_tokens,
                      coalesce(sum(completion_tokens), 0) AS completion_tokens,
                      coalesce(sum(cost_usd), 0)::float AS total_cost_usd,
                      coalesce(avg(cost_usd), 0)::float AS avg_cost_usd
               FROM messages WHERE role = 'assistant'"""
        ).fetchone()
        recent = conn.execute(
            """SELECT m.id, m.created_at, m.latency_ms, m.llm_model, m.prompt_tokens, m.completion_tokens,
                      m.cost_usd::float AS cost_usd,
                      (SELECT um.content FROM messages um
                       WHERE um.conversation_id = m.conversation_id AND um.role = 'user' AND um.id < m.id
                       ORDER BY um.id DESC LIMIT 1) AS question
               FROM messages m WHERE m.role = 'assistant' ORDER BY m.id DESC LIMIT 20"""
        ).fetchall()
    return {
        "llm_provider": config.LLM_PROVIDER,
        "llm_model": config.llm_model_name(),
        "embedding_model": config.EMBEDDING_MODEL if config.EMBEDDING_BACKEND == "e5" else "hash (test)",
        "total_answers": s["total_answers"],
        "avg_latency_ms": round(s["avg_latency_ms"], 1),
        "p95_latency_ms": round(s["p95_latency_ms"], 1),
        "prompt_tokens": s["prompt_tokens"],
        "completion_tokens": s["completion_tokens"],
        "total_cost_usd": round(s["total_cost_usd"], 6),
        "avg_cost_usd": round(s["avg_cost_usd"], 6),
        "recent_answers": recent,
    }
