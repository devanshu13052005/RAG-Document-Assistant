-- 0005: background ingestion jobs (Redis queue holds the work, Postgres holds the truth)
--
-- The worker updates stage/progress here (throttled) and publishes the same payload on
-- Redis pub/sub; the SSE endpoint sends a snapshot from this table on connect, then
-- forwards pub/sub events. A reaper marks jobs whose heartbeat stopped as failed.

CREATE TABLE ingestion_jobs (
    id            bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    version_id    bigint   NOT NULL REFERENCES document_versions(id) ON DELETE CASCADE,
    attempt       integer  NOT NULL DEFAULT 1 CHECK (attempt >= 1),
    queue_job_id  text,                                   -- RQ job id
    status        text     NOT NULL DEFAULT 'queued'
                    CHECK (status IN ('queued', 'running', 'succeeded', 'failed', 'cancelled')),
    stage         text     NOT NULL DEFAULT 'queued'
                    CHECK (stage IN ('queued', 'validating', 'extracting', 'ocr', 'chunking',
                                     'embedding', 'indexing', 'activating', 'done')),
    progress      smallint NOT NULL DEFAULT 0 CHECK (progress BETWEEN 0 AND 100),
    error         text,
    enqueued_at   timestamptz NOT NULL DEFAULT now(),
    started_at    timestamptz,
    heartbeat_at  timestamptz,
    finished_at   timestamptz,

    UNIQUE (version_id, attempt),
    CHECK (status <> 'failed' OR error IS NOT NULL),
    CHECK (status NOT IN ('succeeded', 'failed', 'cancelled') OR finished_at IS NOT NULL)
);

-- At most one live job per version (prevents double-enqueue on retries/double clicks).
CREATE UNIQUE INDEX ingestion_jobs_one_active_uq
    ON ingestion_jobs (version_id) WHERE status IN ('queued', 'running');

CREATE INDEX ingestion_jobs_running_idx
    ON ingestion_jobs (heartbeat_at) WHERE status = 'running';
