import time

import jwt

from app import config, pg
from tests.conftest import DEV_PASSWORD


def test_login_sets_httponly_cookies_and_me_works(make_client):
    client = make_client()
    r = client.post("/api/auth/login", json={"username": "eng_pkg1", "password": DEV_PASSWORD})
    assert r.status_code == 200
    assert r.json()["user"]["packages"] == ["PKG-1"]
    cookies = r.headers.get_list("set-cookie")
    access = next(c for c in cookies if c.startswith("rd_access="))
    refresh = next(c for c in cookies if c.startswith("rd_refresh="))
    for c in (access, refresh):
        assert "HttpOnly" in c and "SameSite=strict" in c
    assert "Path=/api/auth" in refresh  # refresh token only travels to /api/auth
    me = client.get("/api/auth/me").json()["user"]
    assert me["username"] == "eng_pkg1" and me["role"] == "engineer"


def test_wrong_password_and_unknown_user_look_the_same(make_client):
    client = make_client()
    a = client.post("/api/auth/login", json={"username": "eng_pkg2", "password": "wrong-password"})
    b = client.post("/api/auth/login", json={"username": "nobody-here", "password": "wrong-password"})
    assert a.status_code == b.status_code == 401
    assert a.json() == b.json()


def test_login_rate_limit(make_client, redis_conn):
    client = make_client()
    try:
        codes = [
            client.post("/api/auth/login", json={"username": "headoffice", "password": "bad"}).status_code
            for _ in range(config.LOGIN_MAX_ATTEMPTS_PER_MIN + 1)
        ]
        assert codes[:-1] == [401] * config.LOGIN_MAX_ATTEMPTS_PER_MIN
        assert codes[-1] == 429
        # Even the right password is refused while limited
        ok = client.post("/api/auth/login", json={"username": "headoffice", "password": DEV_PASSWORD})
        assert ok.status_code == 429
    finally:
        for key in redis_conn.scan_iter("login:headoffice:*"):
            redis_conn.delete(key)


def test_unauthenticated_requests_rejected(make_client):
    client = make_client()
    for path in ("/api/documents", "/api/conversations", "/api/auth/me", "/api/packages"):
        assert client.get(path).status_code == 401, path


def test_csrf_header_required_for_cookie_writes(make_client):
    from fastapi.testclient import TestClient

    from app.main import app

    with TestClient(app) as bare:  # no X-Requested-With
        r = bare.post("/api/auth/login", json={"username": "eng_pkg1", "password": DEV_PASSWORD})
        assert r.status_code == 403
        assert bare.get("/api/health").status_code == 200


def test_bearer_token_works_and_skips_csrf(make_client, db):
    from fastapi.testclient import TestClient

    from app.auth import issue_access_token
    from app.main import app

    user = db["eng_pkg1"]
    with pg.worker_session() as conn:
        tv = conn.execute("SELECT token_version FROM users WHERE id = %s", [user.id]).fetchone()["token_version"]
    token = issue_access_token(user.id, user.role, tv)
    with TestClient(app) as c:
        h = {"Authorization": f"Bearer {token}"}
        assert c.get("/api/auth/me", headers=h).status_code == 200
        assert c.post("/api/feedback", headers=h, json={"message_id": 999999, "rating": "up"}).status_code == 404


def test_expired_and_forged_tokens_rejected(make_client, db):
    from fastapi.testclient import TestClient

    from app.main import app

    user = db["eng_pkg1"]
    expired = jwt.encode({"sub": str(user.id), "tv": 0, "type": "access", "exp": int(time.time()) - 5},
                         config.JWT_SECRET, algorithm="HS256")
    forged = jwt.encode({"sub": str(user.id), "tv": 0, "type": "access", "exp": int(time.time()) + 600},
                        "some-other-secret-" + "y" * 30, algorithm="HS256")
    with TestClient(app) as c:
        for tok in (expired, forged, "garbage"):
            assert c.get("/api/auth/me", headers={"Authorization": f"Bearer {tok}"}).status_code == 401


def test_refresh_rotates_and_reuse_ends_all_sessions(make_client):
    client = make_client("eng_pkg2")
    old_refresh = client.cookies.get("rd_refresh")
    r = client.post("/api/auth/refresh")
    assert r.status_code == 200
    new_refresh = client.cookies.get("rd_refresh")
    assert new_refresh and new_refresh != old_refresh
    assert client.get("/api/auth/me").status_code == 200

    # Replay the rotated token from another client (stolen cookie)
    thief = make_client()
    thief.cookies.set("rd_refresh", old_refresh, path="/api/auth")
    assert thief.post("/api/auth/refresh").status_code == 401

    # The legitimate session is now revoked too (access token version bumped, refresh revoked)
    assert client.get("/api/auth/me").status_code == 401
    assert client.post("/api/auth/refresh").status_code == 401
    # Logging in again works
    assert make_client("eng_pkg2").get("/api/auth/me").status_code == 200


def test_logout_revokes_refresh_token(make_client):
    client = make_client("eng_pkg12")
    refresh = client.cookies.get("rd_refresh")
    assert client.post("/api/auth/logout").status_code == 200
    other = make_client()
    other.cookies.set("rd_refresh", refresh, path="/api/auth")
    assert other.post("/api/auth/refresh").status_code == 401


def test_deactivated_user_is_locked_out_immediately(make_client):
    admin = make_client("admin")
    users = {u["username"]: u for u in admin.get("/api/admin/users").json()["users"]}
    r = admin.post("/api/admin/users", json={
        "username": "temp_engineer", "display_name": "Temp", "role": "engineer",
        "password": "temp-password-123", "packages": ["PKG-1"]})
    assert r.status_code == 201, r.text
    uid = r.json()["user"]["id"]
    assert "temp_engineer" not in users

    temp = make_client()
    assert temp.post("/api/auth/login", json={"username": "temp_engineer", "password": "temp-password-123"}).status_code == 200
    # New users must change the password first
    assert temp.get("/api/documents").status_code == 403
    assert temp.post("/api/auth/password", json={
        "current_password": "temp-password-123", "new_password": "a-new-password-456"}).status_code == 200
    assert temp.get("/api/documents").status_code == 200

    assert admin.patch(f"/api/admin/users/{uid}", json={"is_active": False}).status_code == 200
    assert temp.get("/api/documents").status_code == 401
    assert temp.post("/api/auth/refresh").status_code == 401
    assert make_client().post("/api/auth/login", json={
        "username": "temp_engineer", "password": "a-new-password-456"}).status_code == 401


def test_role_change_applies_on_next_request(make_client, db):
    admin = make_client("admin")
    eng = make_client("eng_pkg12")
    uid = db["eng_pkg12"].id
    assert eng.get("/api/admin/stats").status_code == 403
    try:
        assert admin.patch(f"/api/admin/users/{uid}", json={"role": "admin"}).status_code == 200
        assert eng.get("/api/admin/stats").status_code == 200
    finally:
        admin.patch(f"/api/admin/users/{uid}", json={"role": "engineer"})
    assert eng.get("/api/admin/stats").status_code == 403


def test_admin_cannot_lock_themselves_out(make_client, db):
    admin = make_client("admin")
    uid = db["admin"].id
    assert admin.patch(f"/api/admin/users/{uid}", json={"is_active": False}).status_code == 400
    assert admin.patch(f"/api/admin/users/{uid}", json={"role": "engineer"}).status_code == 400
