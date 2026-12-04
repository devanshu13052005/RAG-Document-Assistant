-- 0001: extensions and shared helpers
CREATE EXTENSION IF NOT EXISTS vector;    -- pgvector: embedding column + HNSW index
CREATE EXTENSION IF NOT EXISTS pgcrypto;  -- gen_random_uuid(), crypt() for dev seeds
CREATE EXTENSION IF NOT EXISTS citext;    -- case-insensitive usernames

CREATE OR REPLACE FUNCTION set_updated_at() RETURNS trigger
LANGUAGE plpgsql AS $$
BEGIN
    NEW.updated_at := now();
    RETURN NEW;
END;
$$;
