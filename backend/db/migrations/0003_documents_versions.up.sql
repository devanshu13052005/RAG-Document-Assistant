-- 0003: logical documents, immutable versions, amendments, grants, version history
--
-- Model:
--   documents          one row per logical document (stable id, title, type, package)
--   document_versions  one row per uploaded file; never overwritten or deleted on replace
--   documents.current_version_id points at the version that search uses.
--   Replace  = upload a new version; the pointer moves only once it is 'ready'.
--   Rollback = move the pointer back to an older 'ready' version (no re-indexing).

CREATE TABLE documents (
    id                  bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    title               text NOT NULL CHECK (length(btrim(title)) > 0),
    doc_type            text NOT NULL CHECK (doc_type IN
                          ('contract', 'specification', 'quality_manual', 'circular', 'mom')),
    package_code        text REFERENCES packages(code) ON DELETE RESTRICT,  -- NULL = all packages
    current_version_id  bigint,                                             -- FK added below
    created_by          bigint REFERENCES users(id) ON DELETE SET NULL,
    created_at          timestamptz NOT NULL DEFAULT now(),
    updated_at          timestamptz NOT NULL DEFAULT now(),
    deleted_at          timestamptz
);

-- Titles are how circulars and manifests refer to documents, so keep them unique.
CREATE UNIQUE INDEX documents_title_uq ON documents (lower(title)) WHERE deleted_at IS NULL;
CREATE INDEX documents_package_idx ON documents (package_code) WHERE deleted_at IS NULL;

CREATE TRIGGER documents_set_updated_at
    BEFORE UPDATE ON documents
    FOR EACH ROW EXECUTE FUNCTION set_updated_at();

CREATE TABLE document_versions (
    id                 bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    document_id        bigint NOT NULL REFERENCES documents(id) ON DELETE CASCADE,
    version_no         integer NOT NULL CHECK (version_no >= 1),
    parent_version_id  bigint,                 -- version that was current when this was uploaded
    original_filename  text   NOT NULL,
    storage_path       text   NOT NULL UNIQUE,
    sha256             bytea  NOT NULL CHECK (length(sha256) = 32),
    size_bytes         bigint NOT NULL CHECK (size_bytes > 0),
    page_count         integer CHECK (page_count >= 0),
    date_of_issue      date   NOT NULL,
    effective_date     date   NOT NULL,
    status             text   NOT NULL DEFAULT 'queued'
                         CHECK (status IN ('queued', 'processing', 'ready', 'failed')),
    error_reason       text,
    embedding_model    text,                   -- model used for this version's chunk embeddings
    change_note        text,
    uploaded_by        bigint REFERENCES users(id) ON DELETE SET NULL,
    created_at         timestamptz NOT NULL DEFAULT now(),
    ready_at           timestamptz,

    UNIQUE (document_id, version_no),
    UNIQUE (document_id, id),               -- target for composite FKs below
    FOREIGN KEY (document_id, parent_version_id)
        REFERENCES document_versions (document_id, id),
    CHECK (status <> 'failed' OR error_reason IS NOT NULL),
    CHECK (status <> 'ready'  OR (ready_at IS NOT NULL AND embedding_model IS NOT NULL))
);

CREATE INDEX document_versions_active_idx
    ON document_versions (status) WHERE status IN ('queued', 'processing');

-- The current version must belong to the same document (composite FK).
ALTER TABLE documents
    ADD CONSTRAINT documents_current_version_fk
    FOREIGN KEY (id, current_version_id)
    REFERENCES document_versions (document_id, id);

-- The current version must be fully indexed. This is what guarantees a half-indexed
-- replacement can never be searched, and a failed one leaves the old version live.
CREATE OR REPLACE FUNCTION documents_check_current_version_ready() RETURNS trigger
LANGUAGE plpgsql AS $$
DECLARE
    v_status text;
BEGIN
    IF NEW.current_version_id IS NOT NULL
       AND NEW.current_version_id IS DISTINCT FROM OLD.current_version_id THEN
        SELECT status INTO v_status FROM document_versions WHERE id = NEW.current_version_id;
        IF v_status IS DISTINCT FROM 'ready' THEN
            RAISE EXCEPTION 'version % is %, only a ready version can be current',
                NEW.current_version_id, coalesce(v_status, 'missing')
                USING ERRCODE = 'check_violation';
        END IF;
    END IF;
    RETURN NEW;
END;
$$;

CREATE TRIGGER documents_current_version_ready
    BEFORE UPDATE OF current_version_id ON documents
    FOR EACH ROW EXECUTE FUNCTION documents_check_current_version_ready();

-- A circular can amend several clauses. Links are between logical documents, so they
-- survive replacements and rollbacks without re-linking. The amendment's effective date
-- is the circular's current version effective_date.
CREATE TABLE document_amendments (
    id                    bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    circular_document_id  bigint NOT NULL REFERENCES documents(id) ON DELETE CASCADE,
    target_document_id    bigint NOT NULL REFERENCES documents(id) ON DELETE RESTRICT,
    clause                text   NOT NULL CHECK (clause ~ '^[0-9]+(\.[0-9]+)*$'),
    created_at            timestamptz NOT NULL DEFAULT now(),
    UNIQUE (circular_document_id, target_document_id, clause),
    CHECK (circular_document_id <> target_document_id)
);

CREATE INDEX document_amendments_target_idx ON document_amendments (target_document_id, clause);

-- Explicit per-document access on top of package rules (e.g. one MoM shared with one
-- engineer outside its package).
CREATE TABLE document_grants (
    document_id  bigint NOT NULL REFERENCES documents(id) ON DELETE CASCADE,
    user_id      bigint NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    granted_by   bigint REFERENCES users(id) ON DELETE SET NULL,
    granted_at   timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (document_id, user_id)
);

CREATE INDEX document_grants_user_idx ON document_grants (user_id);

-- Append-only audit trail of the version chain.
CREATE TABLE document_version_events (
    id               bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    document_id      bigint NOT NULL REFERENCES documents(id) ON DELETE CASCADE,
    event_type       text   NOT NULL CHECK (event_type IN
                       ('uploaded', 'activated', 'rolled_back', 'failed', 'metadata_changed')),
    from_version_id  bigint REFERENCES document_versions(id) ON DELETE SET NULL,
    to_version_id    bigint REFERENCES document_versions(id) ON DELETE SET NULL,
    actor_user_id    bigint REFERENCES users(id) ON DELETE SET NULL,
    note             text,
    created_at       timestamptz NOT NULL DEFAULT now()
);

CREATE INDEX document_version_events_doc_idx ON document_version_events (document_id, created_at);
