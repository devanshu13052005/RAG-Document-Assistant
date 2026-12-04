-- 0006: conversations, messages, feedback (ported from SQLite, plus answer metrics)

CREATE TABLE conversations (
    id          uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    user_id     bigint NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    title       text   NOT NULL DEFAULT 'New Chat',
    created_at  timestamptz NOT NULL DEFAULT now(),
    updated_at  timestamptz NOT NULL DEFAULT now()
);

CREATE INDEX conversations_user_idx ON conversations (user_id, updated_at DESC);

CREATE TRIGGER conversations_set_updated_at
    BEFORE UPDATE ON conversations
    FOR EACH ROW EXECUTE FUNCTION set_updated_at();

CREATE TABLE messages (
    id                  bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    conversation_id     uuid   NOT NULL REFERENCES conversations(id) ON DELETE CASCADE,
    role                text   NOT NULL CHECK (role IN ('user', 'assistant')),
    content             text   NOT NULL,
    citations           jsonb  NOT NULL DEFAULT '[]'::jsonb CHECK (jsonb_typeof(citations) = 'array'),
    -- Snapshot of the passages used. Chunks of old versions are kept, so citations in old
    -- answers still open; the API drops passages the user can no longer read.
    retrieved_passages  jsonb  NOT NULL DEFAULT '[]'::jsonb CHECK (jsonb_typeof(retrieved_passages) = 'array'),
    as_on_date          date,
    latency_ms          integer CHECK (latency_ms >= 0),
    llm_provider        text,
    llm_model           text,
    prompt_tokens       integer CHECK (prompt_tokens >= 0),
    completion_tokens   integer CHECK (completion_tokens >= 0),
    cost_usd            numeric(12, 6) CHECK (cost_usd >= 0),
    created_at          timestamptz NOT NULL DEFAULT now()
);

CREATE INDEX messages_conversation_idx ON messages (conversation_id, id);

CREATE TABLE feedback (
    id          bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    message_id  bigint NOT NULL REFERENCES messages(id) ON DELETE CASCADE,
    user_id     bigint NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    rating      text   NOT NULL CHECK (rating IN ('up', 'down')),
    comment     text   NOT NULL DEFAULT '' CHECK (length(comment) <= 2000),
    created_at  timestamptz NOT NULL DEFAULT now(),
    UNIQUE (message_id, user_id)
);
