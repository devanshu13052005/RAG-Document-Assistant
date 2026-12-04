"""Authentication: bcrypt passwords, short-lived JWT access tokens, rotating refresh tokens.

Both tokens travel in httpOnly SameSite=Strict cookies (EventSource cannot send an
Authorization header, and cookies keep tokens away from page scripts). API clients may
send the access token as "Authorization: Bearer ..." instead.

An access token carries the user's token_version; bumping it (password, role or package
change, deactivation, refresh-token reuse) rejects every outstanding access token.
"""

import hashlib
import ipaddress
import logging
import secrets
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import List, Optional

import bcrypt
import jwt
import redis
from fastapi import APIRouter, Depends, HTTPException, Request, Response
from pydantic import BaseModel, Field

from app import config, pg
from app.redis_client import sync_client

log = logging.getLogger(__name__)

ACCESS_COOKIE = "rd_access"
REFRESH_COOKIE = "rd_refresh"
ROLES = ("admin", "head_office", "engineer")


@dataclass
class UserContext:
    id: int
    username: str
    display_name: str
    role: str
    packages: List[str] = field(default_factory=list)
    must_change_password: bool = False

    @property
    def is_admin(self) -> bool:
        return self.role == "admin"

    @property
    def sees_all(self) -> bool:
        return self.role in ("admin", "head_office")

    def to_dict(self) -> dict:
        return {
            "id": self.id,
            "username": self.username,
            "display_name": self.display_name,
            "role": self.role,
            "packages": self.packages,
            "must_change_password": self.must_change_password,
        }


# --- passwords ---

def hash_password(password: str) -> str:
    return bcrypt.hashpw(password.encode(), bcrypt.gensalt(rounds=12)).decode()


def verify_password(password: str, password_hash: str) -> bool:
    try:
        return bcrypt.checkpw(password.encode(), password_hash.encode())
    except ValueError:
        return False


# A real hash so unknown usernames cost the same time as wrong passwords
_DUMMY_HASH = bcrypt.hashpw(b"not-a-real-password", bcrypt.gensalt(rounds=12)).decode()


# --- tokens ---

def _sha256(token: str) -> bytes:
    return hashlib.sha256(token.encode()).digest()


def issue_access_token(user_id: int, role: str, token_version: int) -> str:
    now = int(time.time())
    payload = {
        "sub": str(user_id),
        "role": role,
        "tv": token_version,
        "type": "access",
        "iat": now,
        "exp": now + config.ACCESS_TOKEN_TTL_S,
    }
    return jwt.encode(payload, config.require_jwt_secret(), algorithm="HS256")


def decode_access_token(token: str) -> dict:
    payload = jwt.decode(token, config.require_jwt_secret(), algorithms=["HS256"], options={"require": ["exp", "sub"]})
    if payload.get("type") != "access":
        raise jwt.InvalidTokenError("not an access token")
    return payload


def _client_ip(request: Optional[Request]) -> Optional[str]:
    host = request.client.host if request and request.client else None
    try:
        return str(ipaddress.ip_address(host)) if host else None
    except ValueError:
        return None


def _new_refresh_token(conn, user_id: int, request: Optional[Request]) -> tuple:
    token = secrets.token_urlsafe(32)
    row = conn.execute(
        """INSERT INTO refresh_tokens (user_id, token_hash, expires_at, user_agent, ip)
           VALUES (%s, %s, now() + make_interval(secs => %s), %s, %s) RETURNING id""",
        [
            user_id,
            _sha256(token),
            config.REFRESH_TOKEN_TTL_S,
            (request.headers.get("user-agent", "")[:300] if request else None),
            _client_ip(request),
        ],
    ).fetchone()
    return token, row["id"]


def _set_cookies(response: Response, access: str, refresh: str) -> None:
    common = dict(httponly=True, secure=config.COOKIE_SECURE, samesite="strict")
    response.set_cookie(ACCESS_COOKIE, access, max_age=config.ACCESS_TOKEN_TTL_S, path="/api", **common)
    response.set_cookie(REFRESH_COOKIE, refresh, max_age=config.REFRESH_TOKEN_TTL_S, path="/api/auth", **common)


def _clear_cookies(response: Response) -> None:
    response.delete_cookie(ACCESS_COOKIE, path="/api")
    response.delete_cookie(REFRESH_COOKIE, path="/api/auth")


# --- loading users ---

def load_user(conn, user_id: int) -> Optional[dict]:
    return conn.execute(
        """SELECT u.id, u.username::text AS username, u.display_name, u.role, u.is_active,
                  u.must_change_password, u.token_version,
                  coalesce(array_agg(up.package_code ORDER BY up.package_code)
                           FILTER (WHERE up.package_code IS NOT NULL), '{}') AS packages
           FROM users u LEFT JOIN user_packages up ON up.user_id = u.id
           WHERE u.id = %s GROUP BY u.id""",
        [user_id],
    ).fetchone()


def _to_context(row: dict) -> UserContext:
    return UserContext(
        id=row["id"],
        username=row["username"],
        display_name=row["display_name"],
        role=row["role"],
        packages=list(row["packages"]),
        must_change_password=row["must_change_password"],
    )


def _token_from_request(request: Request) -> Optional[str]:
    auth = request.headers.get("authorization", "")
    if auth.lower().startswith("bearer "):
        return auth[7:].strip()
    return request.cookies.get(ACCESS_COOKIE)


def current_user_allow_password_change(request: Request) -> UserContext:
    token = _token_from_request(request)
    if not token:
        raise HTTPException(status_code=401, detail="Not authenticated")
    try:
        payload = decode_access_token(token)
    except jwt.ExpiredSignatureError:
        raise HTTPException(status_code=401, detail="Session expired")
    except jwt.InvalidTokenError:
        raise HTTPException(status_code=401, detail="Invalid session")

    with pg.session() as conn:
        row = load_user(conn, int(payload["sub"]))
    if not row or not row["is_active"] or row["token_version"] != payload.get("tv"):
        raise HTTPException(status_code=401, detail="Session revoked")
    return _to_context(row)


def get_current_user(user: UserContext = Depends(current_user_allow_password_change)) -> UserContext:
    if user.must_change_password:
        raise HTTPException(status_code=403, detail="Password change required")
    return user


def require_admin(user: UserContext = Depends(get_current_user)) -> UserContext:
    if not user.is_admin:
        raise HTTPException(status_code=403, detail="Admin access required")
    return user


# --- rate limiting ---

def _rate_limited(username: str, ip: str) -> bool:
    key = f"login:{username.lower()}:{ip}"
    try:
        r = sync_client()
        n = r.incr(key)
        if n == 1:
            r.expire(key, 60)
        return n > config.LOGIN_MAX_ATTEMPTS_PER_MIN
    except redis.RedisError:
        log.warning("Redis unavailable; login rate limiting skipped")
        return False


def _reset_rate_limit(username: str, ip: str) -> None:
    try:
        sync_client().delete(f"login:{username.lower()}:{ip}")
    except redis.RedisError:
        pass


# --- routes ---

router = APIRouter(prefix="/api/auth", tags=["auth"])


class LoginRequest(BaseModel):
    username: str = Field(min_length=1, max_length=64)
    password: str = Field(min_length=1, max_length=256)


class PasswordChangeRequest(BaseModel):
    current_password: str = Field(min_length=1, max_length=256)
    new_password: str = Field(min_length=10, max_length=256)


@router.post("/login")
def login(req: LoginRequest, request: Request, response: Response):
    ip = request.client.host if request.client else "unknown"
    if _rate_limited(req.username, ip):
        raise HTTPException(status_code=429, detail="Too many login attempts. Try again in a minute.")

    with pg.session() as conn:
        row = conn.execute(
            "SELECT id, password_hash, is_active FROM users WHERE username = %s", [req.username.strip()]
        ).fetchone()
        ok = verify_password(req.password, row["password_hash"] if row else _DUMMY_HASH)
        if not row or not ok or not row["is_active"]:
            raise HTTPException(status_code=401, detail="Invalid username or password")

        user = load_user(conn, row["id"])
        conn.execute("UPDATE users SET last_login_at = now() WHERE id = %s", [row["id"]])
        refresh, _ = _new_refresh_token(conn, row["id"], request)

    _reset_rate_limit(req.username, ip)
    _set_cookies(response, issue_access_token(user["id"], user["role"], user["token_version"]), refresh)
    return {"user": _to_context(user).to_dict()}


@router.post("/refresh")
def refresh(request: Request, response: Response):
    token = request.cookies.get(REFRESH_COOKIE)
    if not token:
        raise HTTPException(status_code=401, detail="No refresh token")

    with pg.session() as conn:
        row = conn.execute(
            "SELECT id, user_id, expires_at, revoked_at FROM refresh_tokens WHERE token_hash = %s FOR UPDATE",
            [_sha256(token)],
        ).fetchone()
        if not row:
            raise HTTPException(status_code=401, detail="Invalid refresh token")

        if row["revoked_at"] is not None:
            # A rotated token was used again: assume theft, end every session of this user.
            conn.execute(
                "UPDATE refresh_tokens SET revoked_at = now() WHERE user_id = %s AND revoked_at IS NULL",
                [row["user_id"]],
            )
            conn.execute("UPDATE users SET token_version = token_version + 1 WHERE id = %s", [row["user_id"]])
            reuse = True
        else:
            reuse = False

        if not reuse:
            if row["expires_at"] <= datetime.now(timezone.utc):
                raise HTTPException(status_code=401, detail="Refresh token expired")
            user = load_user(conn, row["user_id"])
            if not user or not user["is_active"]:
                raise HTTPException(status_code=401, detail="Account disabled")
            new_token, new_id = _new_refresh_token(conn, user["id"], request)
            conn.execute(
                "UPDATE refresh_tokens SET revoked_at = now(), replaced_by = %s WHERE id = %s",
                [new_id, row["id"]],
            )

    if reuse:
        # Committed above (the transaction ended without an exception); now reject.
        _clear_cookies(response)
        raise HTTPException(status_code=401, detail="Refresh token reuse detected; all sessions ended")

    _set_cookies(response, issue_access_token(user["id"], user["role"], user["token_version"]), new_token)
    return {"user": _to_context(user).to_dict()}


@router.post("/logout")
def logout(request: Request, response: Response):
    token = request.cookies.get(REFRESH_COOKIE)
    if token:
        with pg.session() as conn:
            conn.execute(
                "UPDATE refresh_tokens SET revoked_at = now() WHERE token_hash = %s AND revoked_at IS NULL",
                [_sha256(token)],
            )
    _clear_cookies(response)
    return {"status": "logged_out"}


@router.get("/me")
def me(user: UserContext = Depends(current_user_allow_password_change)):
    return {"user": user.to_dict()}


@router.post("/password")
def change_password(
    req: PasswordChangeRequest,
    request: Request,
    response: Response,
    user: UserContext = Depends(current_user_allow_password_change),
):
    with pg.session() as conn:
        row = conn.execute("SELECT password_hash FROM users WHERE id = %s", [user.id]).fetchone()
        if not verify_password(req.current_password, row["password_hash"]):
            raise HTTPException(status_code=400, detail="Current password is incorrect")
        updated = conn.execute(
            """UPDATE users SET password_hash = %s, must_change_password = false,
                      token_version = token_version + 1
               WHERE id = %s RETURNING token_version, role""",
            [hash_password(req.new_password), user.id],
        ).fetchone()
        conn.execute("UPDATE refresh_tokens SET revoked_at = now() WHERE user_id = %s AND revoked_at IS NULL", [user.id])
        refresh_token, _ = _new_refresh_token(conn, user.id, request)

    _set_cookies(response, issue_access_token(user.id, updated["role"], updated["token_version"]), refresh_token)
    return {"status": "password_changed"}


def bump_token_version(conn, user_id: int) -> None:
    """Force re-authentication (role/package change, deactivation)."""
    conn.execute("UPDATE users SET token_version = token_version + 1 WHERE id = %s", [user_id])
    conn.execute("UPDATE refresh_tokens SET revoked_at = now() WHERE user_id = %s AND revoked_at IS NULL", [user_id])
