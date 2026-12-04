"""Redis connections: sync (RQ, rate limits, publishing) and async (SSE subscribers)."""

import json
from functools import lru_cache

import redis
import redis.asyncio as aioredis

from app import config

INGEST_CHANNEL_PREFIX = "ingest:doc:"


@lru_cache(maxsize=1)
def sync_client() -> redis.Redis:
    return redis.Redis.from_url(config.REDIS_URL)


def async_client() -> aioredis.Redis:
    # One connection per SSE subscriber; closed when the client disconnects.
    return aioredis.Redis.from_url(config.REDIS_URL)


def publish_ingest_event(document_id: int, payload: dict) -> None:
    try:
        sync_client().publish(f"{INGEST_CHANNEL_PREFIX}{document_id}", json.dumps(payload, default=str))
    except redis.RedisError:
        # Progress is also persisted in ingestion_jobs; SSE clients resync from the snapshot.
        pass
