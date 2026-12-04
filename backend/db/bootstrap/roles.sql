-- Run once per environment as a superuser, before migrations:
--   psql "$ADMIN_DATABASE_URL" -v app_password="$APP_DB_PASSWORD" -f backend/db/bootstrap/roles.sql
--
-- roaddoc_owner  owns the schema, runs migrations and the ingestion worker (bypasses RLS as owner)
-- roaddoc_app    used by the API; subject to RLS on chunks; cannot write chunks
\set ON_ERROR_STOP on

\if :{?app_password}
\else
    \echo 'Set -v app_password=... (do not commit it)'
    \quit
\endif

SELECT 'CREATE ROLE roaddoc_app LOGIN NOSUPERUSER NOBYPASSRLS'
WHERE NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'roaddoc_app') \gexec

ALTER ROLE roaddoc_app PASSWORD :'app_password';
