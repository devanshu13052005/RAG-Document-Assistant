DROP TABLE IF EXISTS document_version_events;
DROP TABLE IF EXISTS document_grants;
DROP TABLE IF EXISTS document_amendments;
DROP TRIGGER IF EXISTS documents_current_version_ready ON documents;
DROP FUNCTION IF EXISTS documents_check_current_version_ready();
ALTER TABLE IF EXISTS documents DROP CONSTRAINT IF EXISTS documents_current_version_fk;
DROP TABLE IF EXISTS document_versions;
DROP TABLE IF EXISTS documents;
