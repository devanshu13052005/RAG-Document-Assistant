DROP POLICY IF EXISTS chunk_terms_select_readable ON chunk_terms;
ALTER TABLE IF EXISTS chunk_terms DISABLE ROW LEVEL SECURITY;
DROP POLICY IF EXISTS chunks_select_readable ON chunks;
ALTER TABLE IF EXISTS chunks DISABLE ROW LEVEL SECURITY;
DROP FUNCTION IF EXISTS app_current_user_id();
DROP FUNCTION IF EXISTS app_can_read_document(bigint, bigint);
DROP FUNCTION IF EXISTS app_readable_document_ids(bigint);
