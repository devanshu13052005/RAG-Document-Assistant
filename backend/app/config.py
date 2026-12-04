import os
from pathlib import Path

from dotenv import load_dotenv

BASE_DIR = Path(__file__).resolve().parent.parent
# Load .env from repo root (or backend/) so local runs pick up settings too.
# Variables already exported in the shell take priority.
load_dotenv(BASE_DIR.parent / ".env")
load_dotenv(BASE_DIR / ".env")


def _env(name: str, default: str = "") -> str:
    return os.getenv(name, default).strip()


def _int(name: str, default: int) -> int:
    return int(_env(name, str(default)))


# --- Storage ---
DATA_DIR = Path(_env("DATA_DIR", str(BASE_DIR / "data")))
UPLOAD_DIR = DATA_DIR / "uploads"
MAX_UPLOAD_BYTES = _int("MAX_UPLOAD_MB", 100) * 1024 * 1024
MAX_PDF_PAGES = _int("MAX_PDF_PAGES", 2000)

# --- Postgres ---
# API connects as roaddoc_app (subject to row-level security on chunks).
# Worker, migrations and seeds connect as the schema owner.
#
# Either give full URLs (DATABASE_URL / DATABASE_URL_WORKER), or give POSTGRES_HOST plus the
# passwords separately. The second form is what docker compose uses: the connection string
# is built with proper escaping, so passwords may contain any character (@, :, /, quotes).
def _dsn(url_var: str, user: str, password_var: str) -> str:
    url = _env(url_var)
    if url or not _env("POSTGRES_HOST"):
        return url
    from psycopg.conninfo import make_conninfo

    return make_conninfo(
        host=_env("POSTGRES_HOST"),
        port=_env("POSTGRES_PORT", "5432"),
        dbname=_env("POSTGRES_DB", "roaddoc"),
        user=user,
        password=os.getenv(password_var, ""),  # not stripped: spaces may be part of it
    )


DATABASE_URL = _dsn("DATABASE_URL", "roaddoc_app", "APP_DB_PASSWORD") or (
    "postgresql://roaddoc_app:roaddoc_app@localhost:5432/roaddoc"
)
DATABASE_URL_WORKER = _dsn("DATABASE_URL_WORKER", _env("POSTGRES_USER", "roaddoc_owner"), "POSTGRES_PASSWORD") or DATABASE_URL

# --- Redis / queue ---
REDIS_URL = _env("REDIS_URL", "redis://localhost:6379/0")
INGEST_QUEUE = _env("INGEST_QUEUE", "ingest")
JOB_HEARTBEAT_TIMEOUT_S = _int("JOB_HEARTBEAT_TIMEOUT_S", 120)

# --- Embeddings ---
# "e5" = intfloat/multilingual-e5-large via fastembed (ONNX, CPU).
# "hash" = deterministic hashed bag-of-stems, for tests only.
EMBEDDING_BACKEND = _env("EMBEDDING_BACKEND", "e5").lower()
EMBEDDING_MODEL = _env("EMBEDDING_MODEL", "intfloat/multilingual-e5-large")
EMBEDDING_DIM = 1024
EMBEDDING_CACHE_DIR = _env("EMBEDDING_CACHE_DIR", str(DATA_DIR / "models"))
EMBEDDING_BATCH = _int("EMBEDDING_BATCH", 16)

# --- Auth ---
JWT_SECRET = _env("JWT_SECRET")
ACCESS_TOKEN_TTL_S = _int("ACCESS_TOKEN_TTL_S", 15 * 60)
REFRESH_TOKEN_TTL_S = _int("REFRESH_TOKEN_TTL_S", 7 * 24 * 3600)
COOKIE_SECURE = _env("COOKIE_SECURE", "false").lower() == "true"
LOGIN_MAX_ATTEMPTS_PER_MIN = _int("LOGIN_MAX_ATTEMPTS_PER_MIN", 5)


def require_jwt_secret() -> str:
    if len(JWT_SECRET.encode()) < 32:
        raise RuntimeError("JWT_SECRET must be set to at least 32 bytes (e.g. `openssl rand -hex 32`)")
    return JWT_SECRET


# --- LLM ---
LLM_PROVIDER = _env("LLM_PROVIDER", "extractive").lower()

GEMINI_API_KEY = _env("GEMINI_API_KEY")
GEMINI_MODEL = _env("GEMINI_MODEL", "gemini-2.0-flash")

OPENAI_API_KEY = _env("OPENAI_API_KEY")
OPENAI_MODEL = _env("OPENAI_MODEL", "gpt-4o-mini")

DEEPSEEK_API_KEY = _env("DEEPSEEK_API_KEY")
DEEPSEEK_MODEL = _env("DEEPSEEK_MODEL", "deepseek-chat")
DEEPSEEK_BASE_URL = _env("DEEPSEEK_BASE_URL", "https://api.deepseek.com").rstrip("/")

OLLAMA_BASE_URL = _env("OLLAMA_BASE_URL", "http://localhost:11434").rstrip("/")
OLLAMA_MODEL = _env("OLLAMA_MODEL", "llama3.2")

# Auto-select provider if a key is supplied and provider was left as default
if LLM_PROVIDER == "extractive":
    if GEMINI_API_KEY:
        LLM_PROVIDER = "gemini"
    elif OPENAI_API_KEY:
        LLM_PROVIDER = "openai"
    elif DEEPSEEK_API_KEY:
        LLM_PROVIDER = "deepseek"

# USD per 1M tokens (input, output). Estimates; override with LLM_PRICE_INPUT_PER_M /
# LLM_PRICE_OUTPUT_PER_M when your contract price differs.
DEFAULT_PRICES = {
    "gpt-4o-mini": (0.15, 0.60),
    "gemini-2.0-flash": (0.10, 0.40),
    "deepseek-chat": (0.27, 1.10),
}


def llm_model_name(provider: str = None) -> str:
    provider = provider or LLM_PROVIDER
    return {
        "gemini": GEMINI_MODEL,
        "openai": OPENAI_MODEL,
        "deepseek": DEEPSEEK_MODEL,
        "ollama": OLLAMA_MODEL,
    }.get(provider, "extractive-local")


def llm_prices(model: str):
    if _env("LLM_PRICE_INPUT_PER_M") or _env("LLM_PRICE_OUTPUT_PER_M"):
        return float(_env("LLM_PRICE_INPUT_PER_M", "0")), float(_env("LLM_PRICE_OUTPUT_PER_M", "0"))
    return DEFAULT_PRICES.get(model, (0.0, 0.0))
