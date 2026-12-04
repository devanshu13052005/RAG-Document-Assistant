-- 0007: one definition of "who can read which document", used by search, page render,
-- file download and the RLS policy on chunks.
--
-- Rule: active user AND document not deleted AND (
--         role is admin/head_office
--      OR document is for all packages (package_code IS NULL)
--      OR user is assigned the document's package
--      OR user has an explicit grant on the document )

CREATE OR REPLACE FUNCTION app_readable_document_ids(p_user_id bigint)
RETURNS TABLE (document_id bigint)
LANGUAGE sql STABLE AS $$
    SELECT d.id
    FROM users u
    JOIN documents d ON d.deleted_at IS NULL
    WHERE u.id = p_user_id
      AND u.is_active
      AND (
            u.role IN ('admin', 'head_office')
         OR d.package_code IS NULL
         OR EXISTS (SELECT 1 FROM user_packages up
                    WHERE up.user_id = u.id AND up.package_code = d.package_code)
         OR EXISTS (SELECT 1 FROM document_grants g
                    WHERE g.user_id = u.id AND g.document_id = d.id)
      )
$$;

CREATE OR REPLACE FUNCTION app_can_read_document(p_user_id bigint, p_document_id bigint)
RETURNS boolean
LANGUAGE sql STABLE AS $$
    SELECT EXISTS (
        SELECT 1 FROM app_readable_document_ids(p_user_id) r
        WHERE r.document_id = p_document_id
    )
$$;

-- The API sets this per transaction: SELECT set_config('app.user_id', '<id>', true)
CREATE OR REPLACE FUNCTION app_current_user_id() RETURNS bigint
LANGUAGE sql STABLE AS $$
    SELECT NULLIF(current_setting('app.user_id', true), '')::bigint
$$;

-- Defence in depth: even a buggy query in the API cannot read chunk text from a
-- document the current user may not see. Applies to non-owner roles (the API connects
-- as roaddoc_app); the ingestion worker connects as the owner and is not affected.
-- No app.user_id set => no rows.
ALTER TABLE chunks ENABLE ROW LEVEL SECURITY;

CREATE POLICY chunks_select_readable ON chunks
    FOR SELECT
    -- Uncorrelated subquery: the planner evaluates it once per statement (hashed subplan)
    -- instead of once per row.
    USING (document_id IN (SELECT r.document_id FROM app_readable_document_ids(app_current_user_id()) r));

-- Postings reveal which words a document contains, so they get the same policy.
ALTER TABLE chunk_terms ENABLE ROW LEVEL SECURITY;

CREATE POLICY chunk_terms_select_readable ON chunk_terms
    FOR SELECT
    -- Uncorrelated subquery: the planner evaluates it once per statement (hashed subplan)
    -- instead of once per row.
    USING (document_id IN (SELECT r.document_id FROM app_readable_document_ids(app_current_user_id()) r));

-- Grant the API role access if it exists (created by db/bootstrap/roles.sql).
DO $$
BEGIN
    IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'roaddoc_app') THEN
        GRANT USAGE ON SCHEMA public TO roaddoc_app;
        GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA public TO roaddoc_app;
        REVOKE INSERT, UPDATE, DELETE ON chunks, chunk_terms FROM roaddoc_app;  -- only the worker writes the index
        GRANT USAGE, SELECT ON ALL SEQUENCES IN SCHEMA public TO roaddoc_app;
        GRANT EXECUTE ON ALL FUNCTIONS IN SCHEMA public TO roaddoc_app;
        -- Tables added by later migrations (run by the same owner) get the same access.
        ALTER DEFAULT PRIVILEGES IN SCHEMA public
            GRANT SELECT, INSERT, UPDATE, DELETE ON TABLES TO roaddoc_app;
        ALTER DEFAULT PRIVILEGES IN SCHEMA public
            GRANT USAGE, SELECT ON SEQUENCES TO roaddoc_app;
    END IF;
END;
$$;
