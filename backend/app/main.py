import logging
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

from app import admin, auth, chat, config, documents, embeddings, pg

log = logging.getLogger("roaddoc")

SAFE_METHODS = {"GET", "HEAD", "OPTIONS"}


@asynccontextmanager
async def lifespan(_app: FastAPI):
    config.require_jwt_secret()  # fail fast on a missing/short secret
    config.UPLOAD_DIR.mkdir(parents=True, exist_ok=True)
    embeddings.warm_up()
    yield
    pg.close_pools()


app = FastAPI(title="RoadDoc RAG Assistant", version="2.0.0", lifespan=lifespan)


@app.middleware("http")
async def csrf_guard(request: Request, call_next):
    """Cookie-authenticated writes must carry X-Requested-With, which a cross-site form
    cannot set without a CORS preflight (and there is no CORS policy allowing it).
    Bearer-token clients are not exposed to CSRF and skip the check."""
    if (
        request.url.path.startswith("/api/")
        and request.method not in SAFE_METHODS
        and not request.headers.get("authorization", "").lower().startswith("bearer ")
        and request.headers.get("x-requested-with") != "XMLHttpRequest"
    ):
        return JSONResponse({"detail": "Missing X-Requested-With header"}, status_code=403)
    return await call_next(request)


@app.get("/api/health")
def health():
    with pg.session() as conn:
        conn.execute("SELECT 1")
    return {"status": "ok"}


app.include_router(auth.router)
app.include_router(documents.router)
app.include_router(chat.router)
app.include_router(admin.router)
