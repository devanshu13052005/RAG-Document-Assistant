#!/bin/sh
# Runs once, when the Postgres volume is first initialised (docker-entrypoint-initdb.d).
# Creates the API login role. Its privileges are granted by migration 0007.
set -eu
: "${APP_DB_PASSWORD:?APP_DB_PASSWORD must be set}"
psql -v ON_ERROR_STOP=1 --username "$POSTGRES_USER" --dbname "$POSTGRES_DB" \
     -v app_password="$APP_DB_PASSWORD" <<'EOSQL'
CREATE ROLE roaddoc_app LOGIN NOSUPERUSER NOBYPASSRLS PASSWORD :'app_password';
EOSQL
