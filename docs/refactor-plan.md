# RoadDoc refactor plan: Postgres, hybrid search, versioning, Redis ingestion, auth

> **Status: implemented.** Where the implementation differs from the draft below:
> - Embedder: `intfloat/multilingual-e5-large` (1024 dimensions), run with ONNX through `fastembed`, so no PyTorch install is needed.
> - Keyword search: real BM25 (k1 = 1.2, b = 0.75) over our own inverted index (`chunk_terms`) and preprocessing pipeline (`app/textproc.py`), instead of Postgres `tsvector` ranking. Corpus statistics are computed over the user's readable set.
> - Fusion: 0.55 × normalised semantic score + 0.45 × normalised BM25 score, plus clause and table boosts, instead of RRF. This keeps the existing score thresholds for amendments and "no guessing" working. The eval stayed at 25/25.
> - Migration runner: `python -m app.migrate` (plain SQL up/down files with an advisory lock) instead of golang-migrate. Seeds run with `python -m app.seed`.
> - Package and role changes apply on the next request without logging the user out. Only deactivation and password changes end sessions.
> - Rollback is admin only. Old data is re-seeded, not migrated.

## Goals

1. **Hybrid search.** Combine BM25-style keyword ranking with semantic search, using a bilingual (English + Hindi) embedder. Store the vectors in pgvector.
2. **Document versioning.** Each document keeps a chain of versions. Admins can see the history and roll back.
3. **Upload pipeline.** Uploads go through a Redis queue. The worker reports progress as a percentage, and the browser receives it over Server-Sent Events (SSE).
4. **Authentication and access.** Real login with roles. Access to documents is enforced in the search query, and again by Postgres row-level security as a backstop.
5. **Postgres** replaces SQLite. The work includes migrations and seed files.

The assignment requirements in `frontend/ass.pdf` (Assignment 3) still apply. The main ones are: answers never come from a replaced version, the access filter runs before anything reaches the model, and the latest amended rule wins.

## Decisions and alternatives

| Topic | Choice | Alternatives considered | Why |
|---|---|---|---|
| Embedder | `intfloat/multilingual-e5-base` (768 dimensions) through `sentence-transformers`, running locally on CPU | `BAAI/bge-m3` (1024 dimensions, better quality, about 2.2 GB, slow on CPU); hosted embedding APIs | Handles Hindi and English, runs offline, about 1.1 GB. Needs the prefixes `query: ` and `passage: `. |
| Keyword ranking | Postgres full-text search (`tsvector` + `ts_rank_cd`) | ParadeDB `pg_search` (true BM25, needs a custom Postgres image); BM25 computed in Python | Works with the stock `pgvector/pgvector:pg16` image. **`ts_rank_cd` is not true BM25** (see open question 1). |
| Combining the two rankings | Reciprocal Rank Fusion (k=60), plus a boost when a chunk contains a clause number named in the question | Weighted sum of scores | The two kinds of score aren't on the same scale, and RRF doesn't need tuning. The boost keeps Variant A (exact clause lookup) working. |
| Queue | Redis + RQ | Celery (heavier); arq (async) | Simple, synchronous jobs, built-in retries, fits CPU-bound PDF and OCR work. |
| Progress transport | Worker → Redis pub/sub → SSE endpoint, with a snapshot from Postgres when the browser connects | WebSockets; polling | Progress only flows one way (server to browser). SSE reconnects by itself and passes through the Vite proxy. |
| Auth | Username and password (bcrypt). Short-lived JWT access token (15 min) and a rotating refresh token (7 days), both in httpOnly cookies | Bearer tokens in localStorage; OIDC | `EventSource` can't send an `Authorization` header, so cookies are needed for SSE. Keeping tokens out of localStorage also protects them from XSS. |
| CSRF | `SameSite=Strict` cookies, plus a required `X-Requested-With` header on requests that change data | Double-submit token | Enough for a single-origin app. |
| Database driver | `psycopg` 3 + `psycopg_pool` (synchronous) | SQLAlchemy and Alembic; asyncpg | The current code uses raw SQL and synchronous calls, so this keeps the port mechanical. |
| Migration runner | `golang-migrate` (run with the `migrate/migrate` Docker image) over `backend/db/migrations/*.{up,down}.sql` | Alembic, dbmate | The migrations are plain SQL, and every migration has a down file. |
| File storage | Local volume `data/uploads/<document_id>/<version_no>-<sha256>.pdf`. Never overwritten or deleted on replace | S3 / MinIO | The current setup is local. Storage can move behind an interface later. |

### Versioning model

- A row in `documents` is the logical document. It holds a stable id, title, type and package.
- A row in `document_versions` is one uploaded file. Rows are never changed after upload, apart from their status. Each row stores its own `date_of_issue` and `effective_date`.
- `documents.current_version_id` is the only thing search looks at. The database refuses to point it at a version that isn't `ready`, through a trigger in `0003`.
- **Replace** uploads a new version. The pointer moves only after that version is fully indexed. If indexing fails, the old version stays live and the failure is shown. This closes the gap in the current code, where the old text is deleted before the new text exists.
- **Rollback** moves the pointer back to an older `ready` version. Every version keeps its chunks and embeddings, so rollback is instant and needs no re-indexing.
- `parent_version_id` records which version was current when each upload happened. Together with `document_version_events`, this gives the version chain and an audit trail.
- Amendment links connect logical documents (`document_amendments`), so they survive replaces and rollbacks without being re-linked. The "as on" date filter uses the `effective_date` of the current version.
- "No answer from an old version" holds because every search query joins on `chunks.version_id = documents.current_version_id`. Old chunks stay in the table so that rollback works and citations in past answers still open.

### Access model

A user can read a document if all of these hold:
- the account is active and the document isn't deleted, and
- at least one of the following is true:
  - the user's role is `admin` or `head_office`,
  - the document is for all packages,
  - the user is assigned the document's package,
  - the user has an explicit grant on that document.

This rule is defined once, as `app_readable_document_ids()` in `0007`. Search, page rendering, file download and the RLS policy on `chunks` all use it.

The API connects as `roaddoc_app` and sets `app.user_id` in each transaction. If the API forgets to filter, RLS still returns no chunk text from documents the user can't read. The worker connects as the owner role, which RLS doesn't apply to, because the worker has to write chunks for every document.

## Files drafted in this change

```
backend/db/bootstrap/roles.sql            creates the roaddoc_app login role (run once, as superuser)
backend/db/migrations/0001_extensions     vector, pgcrypto, citext, updated_at trigger function
backend/db/migrations/0002_auth           packages, users, user_packages, refresh_tokens
backend/db/migrations/0003_documents_versions
                                          documents, document_versions, amendments, grants, events,
                                          trigger that allows only a ready version to be current
backend/db/migrations/0004_chunks         chunks with a generated tsvector, vector(768), GIN and HNSW indexes
backend/db/migrations/0005_ingestion_jobs job rows with stage, progress and heartbeat; one live job per version
backend/db/migrations/0006_chat           conversations, messages (+ token counts and cost), feedback
backend/db/migrations/0007_access_control readable-document function, RLS on chunks, grants
backend/db/seeds/001_packages.sql         PKG-1, PKG-2 (all environments)
backend/db/seeds/002_dev_users.sql        the 5 demo users; the password is passed in with -v dev_password=..., never stored in the repo
```

I checked these against `pgvector/pgvector:pg16`. All up migrations applied, and both seeds ran twice without errors. The database rejected each of these:
- a current version that isn't ready
- a current version that belongs to another document
- a failed version with no reason
- an invalid clause number
- a second job for the same version
- the app role writing to `chunks`

The readable documents per user came out right: `eng_pkg1` can't see the PKG-2 MoM. RLS returned 0 chunks with no user set, 2 for `eng_pkg1` and 3 for `eng_pkg2`. All down migrations ran cleanly, leaving 0 tables.

Seed `003` (the demo documents) can't be plain SQL, because every chunk needs a real embedding and a real file. It is a Python command written in Stage 5 (`python -m app.seed demo`). It reuses the existing PDF generator in `app/seed_data.py` and sends the files through the normal upload pipeline.

---

## Stages

Each stage ends with something that runs and has tests. Stages 0–2 can be merged before search moves over. Until Stage 4 is done, the old SQLite path keeps working behind `DB_BACKEND=sqlite`, so the app stays usable throughout.

### Stage 0: Infrastructure

1. `docker-compose.yml`:
   - add `postgres` (`pgvector/pgvector:pg16`, with a volume and a healthcheck)
   - add `redis` (`redis:7-alpine`, AOF persistence on)
   - add a one-off `migrate` service (`migrate/migrate`, `-path /migrations -database $DATABASE_URL up`)
   - add a `worker` service (same image as the backend, command `rq worker ingest`)
   - make the backend and worker depend on healthy Postgres and Redis, and on `migrate` having finished
2. Add `DATABASE_URL`, `DATABASE_URL_WORKER`, `REDIS_URL`, `JWT_SECRET`, `EMBEDDING_MODEL` and `SEED_DEV_PASSWORD` to `.env.example`, without values. `config.py` reads them and fails at startup if `JWT_SECRET` is missing or shorter than 32 bytes.
3. Add `psycopg[binary,pool]`, `redis`, `rq`, `sentence-transformers`, `pyjwt`, `bcrypt` and `sse-starlette` to `requirements.txt`. Pin the versions.
4. New `app/pg.py`:
   - creates the connection pool
   - provides `pg_session(user_id=None)`, which opens a transaction and runs `SELECT set_config('app.user_id', %s, true)`
5. Add a `make db-reset` target (or a script) that drops the database, runs bootstrap and migrations, then seeds `001` and `002`.
6. Tests: a pytest fixture starts Postgres with testcontainers (or uses the compose service when `CI_DATABASE_URL` is set), runs the migrations, and truncates the tables between tests.

**Done when:** `docker compose up` starts all services, the migrations apply, and `pytest tests/db` passes. The pytest suite covers the constraint and RLS cases listed above.

### Stage 1: Authentication and roles

1. Add `app/auth.py`:
   - `hash_password`/`verify_password` (bcrypt cost 12)
   - `issue_tokens` (JWT carrying `sub`, `role`, `tv` = `token_version`, `exp`)
   - refresh-token rotation (store `sha256(token)`; if a revoked token is reused, revoke the whole family)
2. Endpoints:
   - `POST /api/auth/login`, rate-limited per username and IP (Redis counter, 5 tries per minute)
   - `POST /api/auth/refresh`
   - `POST /api/auth/logout`
   - `GET /api/auth/me`
   - `POST /api/auth/password` (required when `must_change_password` is true)
3. Dependencies:
   - `current_user` reads the access cookie and loads the user with their package assignments. It rejects the token if the account is inactive or `token_version` has changed.
   - `require_role(*roles)` restricts endpoints to the given roles.
   - The `X-User` header path is removed.
4. Admin user management:
   - `GET/POST/PATCH /api/admin/users`: create users, change role, deactivate, set packages
   - Changing a role or package bumps `token_version`, which logs the user out.
5. Frontend:
   - a login page
   - an `api.js` wrapper that sends `credentials: 'include'` and `X-Requested-With`, retries once through `/refresh` on a 401, then sends the user to the login page
   - the sidebar user switcher is replaced by the logged-in user and a logout button
6. Tests:
   - login succeeds and fails as expected; the rate limit triggers
   - refresh rotates the token; a reused token revokes the family
   - a deactivated user and a changed role are both rejected on the next request
   - engineers get 403 on admin endpoints

**Done when:** every endpoint except login and refresh needs a valid session, and the 5 demo users can log in with the seeded password.

### Stage 2: Embedder and Redis ingestion worker

1. `app/embeddings.py`:
   - loads the model once per process
   - `embed_passages(texts)` and `embed_query(text)` apply the e5 prefixes, normalise the vectors, and process 32 texts per batch
   - the model name is recorded on each version
2. `app/ingest/pipeline.py`. Split the current `index_document_sync` into stages that report progress:

   | Stage | Progress |
   |---|---|
   | validating | 0–5% (check magic bytes, check that PyMuPDF can open the file, page limit, size limit) |
   | extracting | 5–35% (per page) |
   | ocr | runs inside extracting, for image-only pages |
   | chunking | 35–45% |
   | embedding | 45–90% (per batch) |
   | indexing | 90–98% (`COPY` the chunks into `chunks`) |
   | activating | 98–100% |

3. Activation runs in one transaction:
   - `SELECT … FOR UPDATE` on the document row
   - set the version to `ready`
   - move `current_version_id` to this version, unless a newer version is already current
   - write a `document_version_events` row
4. The upload endpoint:
   - streams the file to disk with a size limit (e.g. 100 MB)
   - computes SHA-256 while streaming, and rejects a duplicate of the current version
   - inserts the `document_versions` row (status `queued`) and the `ingestion_jobs` row, then enqueues on RQ with `job_id = f"ingest:{version_id}:{attempt}"`
   - enqueues only after the transaction commits, so the worker never sees a row that doesn't exist yet
5. Progress reporting:
   - `report(stage, pct)` updates `ingestion_jobs` at most once a second, or whenever the stage changes, and refreshes `heartbeat_at`
   - every call publishes `{"version_id", "stage", "progress", "status"}` to the Redis channel `ingest:doc:{document_id}`
6. Failure handling:
   - an exception marks the job and the version `failed` with a reason, and publishes that
   - RQ retries up to 2 times on errors that may be temporary (database or Redis connection), not on bad PDFs
   - a reaper (`rq-scheduler`, or a check every minute in the worker) marks `running` jobs whose heartbeat is older than 2 minutes as `failed`, with the reason "worker lost"
7. Tests:
   - the pipeline runs on a sample PDF in-process and writes chunks with embeddings
   - a failing PDF leaves the previous version current
   - progress values only increase
   - a second enqueue for the same version is rejected

**Done when:** uploading a PDF from Swagger produces a ready version with chunks, and progress rows appear in `ingestion_jobs`.

### Stage 3: Progress over SSE, and the upload UI

1. `GET /api/admin/ingestion/events` (admin only, SSE):
   - on connect, sends a snapshot of all queued and running jobs from Postgres
   - then subscribes to `ingest:doc:*` and forwards events
   - sends a heartbeat comment every 15 s
   - sets the header `X-Accel-Buffering: no`
2. `GET /api/documents/{id}/events` streams one document's events, with the same permission check as reading the document.
3. The SSE connection closes when the browser disconnects. Each SSE client uses its own Redis pub/sub connection.
4. Frontend (`AdminDocuments.jsx`):
   - replace the 1.5 s polling with an `EventSource`
   - show a progress bar with the stage name for each version
   - show the failure reason inline
   - reconnect on error; after a reconnect, the snapshot fills any gaps
5. Tests:
   - an SSE client receives the snapshot plus events published from a fake worker
   - an engineer can't subscribe to an admin stream or to a document they can't read

**Done when:** an upload shows live progress from 0 to 100% in the UI, and a failure shows its reason without a page reload.

### Stage 4: Hybrid search with the access filter in the query

1. `app/retriever_pg.py`. A single SQL query with three ranked candidate lists, joined by RRF. In outline:
   ```sql
   WITH readable AS (SELECT document_id FROM app_readable_document_ids(%(uid)s)),
   live AS (
     SELECT d.id, d.current_version_id
     FROM documents d
     JOIN readable r ON r.document_id = d.id
     JOIN document_versions v ON v.id = d.current_version_id
     WHERE (%(as_on)s::date IS NULL OR v.effective_date <= %(as_on)s)
   ),
   kw AS (
     SELECT c.id, row_number() OVER (ORDER BY ts_rank_cd(c.tsv, q) DESC) AS rk
     FROM chunks c
     JOIN live l ON l.current_version_id = c.version_id,
          websearch_to_tsquery('english', %(q)s) q
     WHERE c.tsv @@ q
     LIMIT 50
   ),
   sem AS (
     SELECT c.id, row_number() OVER (ORDER BY c.embedding <=> %(qvec)s) AS rk
     FROM chunks c
     JOIN live l ON l.current_version_id = c.version_id
     ORDER BY c.embedding <=> %(qvec)s
     LIMIT 50
   ),
   clause AS (
     SELECT c.id, 1 AS rk
     FROM chunks c
     JOIN live l ON l.current_version_id = c.version_id
     WHERE c.clause_numbers && %(clauses)s
   )
   SELECT id, sum(1.0 / (60 + rk)) + CASE WHEN id IN (SELECT id FROM clause) THEN 1 ELSE 0 END AS score
   FROM (SELECT * FROM kw UNION ALL SELECT * FROM sem UNION ALL SELECT * FROM clause) s
   GROUP BY id
   ORDER BY score DESC
   LIMIT %(k)s;
   ```
   - The keyword query uses both the `english` and `simple` configurations, so Hindi words and exact codes also match.
   - Set `hnsw.ef_search = 100` and enable `hnsw.iterative_scan` (pgvector 0.8 or later). Without iterative scan, the access filter can leave the vector search with fewer than 50 results.
   - The current relevance check ("coverage") is reworked to use a similarity cutoff on the vector score instead of the in-memory TF-IDF.
2. Amendment linking (`_attach_amendments`) moves to `document_amendments`. It joins the target clause to the latest circular that is readable, current, and in force on the "as on" date. The circular and the base clause are always returned together.
3. Same-rank disagreement detection (Variant D) stays the same, using the new candidate list.
4. Page render and file download call `app_can_read_document()`. Citations store `chunk_id` and `version_id`, so a past answer opens the exact version it cited.
5. Save `prompt_tokens`, `completion_tokens` and `cost_usd` from the LLM usage data. OpenAI, Gemini and DeepSeek return usage at the end of the stream. Ollama returns `eval_count`. Prices come from a config table.
6. Port `eval/run_eval.py` to the new retriever. Record recall@5 and citation accuracy before and after, so the change in quality is measured.
7. Tests:
   - ported access, amendment and chunking tests
   - a test that calls the retriever with an `app.user_id` that may not see a PKG-2 MoM, and finds no PKG-2 chunk in any of the three candidate lists
   - a test that a Hindi query finds an English clause
   - a test that `clause 4.12.3` ranks first even when its vector score is low

**Done when:** the full test suite and the eval run on Postgres, and recall@5 is at least as high as the current 25/25. If recall drops, compare against open question 1.

### Stage 5: Version history, replace and rollback

1. API:
   - `GET /api/documents/{id}/versions`: the version chain with status, dates, uploader, current marker and events
   - `POST /api/documents/{id}/versions`: upload a corrected version (replaces `/replace`)
   - `POST /api/documents/{id}/rollback` with body `{ "version_id": … }`: admin only; the version must be `ready` and belong to this document; writes an event with a required note
   - `PATCH /api/documents/{id}`: change the title or package (written as a `metadata_changed` event)
   - `DELETE /api/documents/{id}`: soft delete
2. Moving the pointer always happens in the same transaction that writes the event row. Optimistic check: the client sends `expected_current_version_id`, and the request gets 409 if the current version has changed since.
3. UI: a version history drawer per document, with upload, rollback and download for each version. It shows which version answers are using.
4. Seed `003`: `python -m app.seed demo` uploads the generated demo PDFs, creates the amendment links, and uploads one corrected version of the Contract Conditions so there is a version chain to roll back.
5. Tests:
   - a replace that is still indexing keeps answers on version 1
   - once version 2 is ready, answers cite only version 2
   - rolling back to version 1 makes answers cite version 1 again
   - a failed version 3 never becomes current
   - a rollback against a stale `expected_current_version_id` gets 409
   - old citations still open

**Done when:** the panel's scenario passes (replace a document, then ask about the changed text), and rolling back brings the old answer back.

### Stage 6: Document access management

1. API:
   - `PUT /api/admin/users/{id}/packages`
   - `GET/POST/DELETE /api/documents/{id}/grants`
   - `GET /api/documents/{id}/access`: who can read this document and why (role, package or grant), for the admin UI
2. UI:
   - a user list with role and package editing
   - a grants panel on each document
3. Changing packages or grants takes effect on the next request. The readable set is computed in SQL on every query and is never cached in the token.
4. Tests:
   - granting a PKG-2 MoM to `eng_pkg1` makes it searchable for that user only
   - revoking the grant removes it immediately
   - deactivating a user blocks login, refresh and SSE

### Stage 7: Remove SQLite and update docs

1. Delete the SQLite schema in `db.py`, the FTS5 code, the per-query TF-IDF and `DB_BACKEND`.
2. Update the README: architecture, how to run, seeding (`SEED_DEV_PASSWORD`), embedding model, keys, roles, the versioning and rollback behaviour, and the new eval numbers.
3. Run the full suite, the eval, and a manual pass of the panel's scenario with `docker compose up` from a clean checkout.

---

## Open questions

1. **BM25.** Postgres full-text ranking (`ts_rank_cd`) is not BM25, because it has no IDF or document-length weighting. If true BM25 is required, use the ParadeDB image (`paradedb/paradedb`, which includes pgvector) with `pg_search`. That would change migration `0004` to a BM25 index and the `kw` query in Stage 4. The rest of the plan stays the same. Is a custom Postgres image acceptable?
2. **Embedder size.** Is `multilingual-e5-base` (CPU, about 1.1 GB) acceptable, or is a GPU available for `bge-m3`?
3. **Existing data.** Should the current SQLite data be migrated, or is re-seeding enough? I assumed re-seeding, because the current data is generated demo data.
4. **Who can roll back.** I assumed admin only. Should head office also be allowed?
5. **Keeping old versions.** I assumed versions are kept forever. A later job could delete the embeddings of versions that are neither current nor recent, if storage becomes a problem.
