#!/bin/sh
# Throwaway Postgres (pgvector) + Redis for the backend test suite.
#   ./scripts/test-services.sh up     start (ports 55432 / 56379)
#   ./scripts/test-services.sh down   remove
set -eu
case "${1:-up}" in
  up)
    docker run -d --rm --name roaddoc-test-pg -e POSTGRES_PASSWORD=test -p 55432:5432 pgvector/pgvector:pg16 >/dev/null
    docker run -d --rm --name roaddoc-test-redis -p 56379:6379 redis:7-alpine >/dev/null
    until docker exec roaddoc-test-pg pg_isready -U postgres >/dev/null 2>&1; do sleep 1; done
    echo "test services up"
    ;;
  down)
    docker rm -f roaddoc-test-pg roaddoc-test-redis >/dev/null 2>&1 || true
    echo "test services removed"
    ;;
  *) echo "usage: $0 up|down" >&2; exit 2 ;;
esac
