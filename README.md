# RoadDoc RAG — Project Document Assistant

A web chatbot for road project engineers. It answers questions strictly from uploaded project PDFs (contracts, technical specifications, quality manuals, circulars and minutes of meetings). Every answer carries clickable `[Document, p. X]` citations. When a circular amends a clause, the answer uses the latest amended rule. Documents a user may not see are filtered out inside the search query itself.

## Quick start (one command)

On any machine with Docker (Docker Desktop on macOS/Windows; on Windows run it from WSL or Git Bash):

```bash
./start.sh
```

It does the following:
- checks Docker and Compose
- creates `.env` with random secrets and a demo password, if they're missing
- picks free ports if 5173 or 8000 are taken
- builds and starts everything, then waits until the documents are indexed
- prints the link and the login details

Other commands: `./start.sh status | logs | stop | reset`.

## Manual start

1. Create `.env` from the example and fill in the three required secrets:

   ```bash
   cp .env.example .env
   # then set, e.g. with `openssl rand -hex 32` for each:
   #   POSTGRES_PASSWORD=...   APP_DB_PASSWORD=...   JWT_SECRET=...
   # and, for the demo users:
   #   SEED_DEV_PASSWORD=...   (10+ characters)
   ```

2. Start everything:

   ```bash
   docker compose up --build
   ```

   - App: http://localhost:5173
   - API docs: http://localhost:8000/docs

   On first start, the one-off `bootstrap` service does the following:
   - applies the database migrations
   - downloads the embedding model (2.2 GB, cached in the `models` volume)
   - seeds the packages and the demo users
   - queues the 15 sample PDFs, which the `worker` then indexes

3. Sign in as one of the demo users with `SEED_DEV_PASSWORD`:

   | User | Role | Sees |
   |---|---|---|
   | `admin` | admin | everything; uploads, versions, rollback, users, metrics |
   | `headoffice` | head office | every document |
   | `eng_pkg1` | engineer | documents for all packages, plus PKG-1 |
   | `eng_pkg2` | engineer | documents for all packages, plus PKG-2 |
   | `eng_pkg12` | engineer | documents for all packages, plus PKG-1 and PKG-2 |

To use your own PDFs, put them in `backend/docs/` with a `manifest.json` before the first start (format below), or upload them from **Manage Documents** as `admin`.

## Services

| Service | What it does |
|---|---|
| `postgres` | `pgvector/pgvector:pg16`. Holds documents, versions, chunks, embeddings, the BM25 inverted index, users and chats. |
| `redis` | The ingestion queue (RQ), progress pub/sub, and login rate limits. |
| `bootstrap` | One-off: migrations, model download, seeds. |
| `backend` | FastAPI. Connects as `roaddoc_app`, which is subject to row-level security. |
| `worker` | `python -m app.worker`. Runs ingestion jobs and loads the model once. Connects as the schema owner. |
| `frontend` | React + Vite. Proxies `/api` to the backend, including SSE. |

## How it works

### Search

Every search query joins on the set of chunks the user may read. That set is chunks from readable documents, from their current version only, in force on the "as on" date if one is given. Search then has three parts:

- **BM25 keyword search** uses our own inverted index (`chunk_terms`: term, chunk, term frequency) with k1 = 1.2 and b = 0.75. Corpus statistics (N, average length, document frequency) are computed over the user's readable set, so they never reveal hidden documents. The same preprocessing (`app/textproc.py`) runs at index time and at query time:
  1. NFKC normalisation and case folding
  2. `%` rewritten to `percent`
  3. a tokenizer that keeps clause numbers (`4.12.3`) and chainages (`28+400`) whole
  4. English and Hindi stopword removal
  5. Snowball stemming (English for Latin script, Hindi for Devanagari)
  6. a small synonym map
- **Semantic search** uses `intfloat/multilingual-e5-large` embeddings (1024 dimensions, Hindi and English, run on CPU with ONNX through `fastembed`). They're stored in pgvector with an HNSW cosine index.
- **Exact clause matching.** If the question names a clause, chunks containing it and circulars amending it get a large boost, so "What does clause 13.3 say?" returns that clause even when vector search ranks it low.

The final score is 0.55 × normalised semantic score + 0.45 × normalised BM25 score, plus the clause and table boosts. Then amendment linking (latest rule wins) and same-rank disagreement detection run, as before.

Row-level security on `chunks` and `chunk_terms` repeats the access rule inside Postgres. If the API ever forgot the filter, a PKG-1 engineer still could not read PKG-2 text.

### Chunking: following the document's structure

The parser (`app/structure.py`) rebuilds each document as a tree: Part › Clause 14 › Sub-Clause 14.3 › 14.3.2, with list items (a), (b) inside it. It uses three signals:
- numbering at the start of a paragraph: "Clause / Sub-Clause / Section n", decimal numbers, MoRTH-style `305.2.1` (305 belongs to section 300), and "PART II"
- bold or larger fonts for headings
- order checks: a number that goes backwards, a measurement (`2.5 m`) or a year is treated as body text

Running headers, footers and page numbers are removed first.

How chunks are made:
- One chunk per clause's own text, so a clause boundary is never crossed. Clauses over 1,200 characters are split at paragraph or list-item boundaries.
- A clause that runs across a page break becomes "part 1 of 2", "part 2 of 2", and each part cites its own page.
- Tables stay whole and belong to the clause they follow. A table continued on the next page gets its column names and caption.
- Documents with no numbering, such as most minutes, fall back to paragraph chunks per page.

The heading path ("14 Contract Price and Payment › 14.3 Application for Interim Payment Certificates") is indexed with the text for both BM25 and embeddings, so a sub-clause can be found by its parents' wording. No LLM writes any chunk context.

When answering, search expands hits from small to big, within about 6,000 tokens of excerpts:
- the missing parts of a split clause are added
- a clause named in the question brings its whole subtree ("clause 14.3" returns 14.3, 14.3.1, 14.3.2 and 14.3.3, word for word)
- if two or more sub-clauses of one parent are hit, the parent clause is added whole

A circular that amends 14.3 also supersedes 14.3.x.

Re-index existing documents in place, without creating new versions, after a chunking change:
`docker compose run --rm bootstrap python -m app.reindex` (add `--sync` to index in that process, or `--document N` for one document).

### Versions and rollback

- A document has a chain of versions. Files and chunks are never overwritten.
- Search uses only `documents.current_version_id`. A database trigger refuses to point it at a version that isn't fully indexed.
- **Replace** (*Versions → Upload corrected version*) indexes the new version in the background. It becomes current only once it is ready. If indexing fails, the previous version keeps answering, and the failure reason is shown.
- **Rollback** is admin only. It moves the current-version pointer to any earlier ready version, instantly, with no re-indexing, and requires a reason. The request includes the version the admin expects to be current; if another admin changed it in the meantime, the request gets 409.
- A version uploaded before a rollback never silently becomes current afterwards.
- Every upload, activation, rollback, failure and metadata change is written to an audit trail.
- Citations store the version they came from, so old answers still open the exact page they cited.

### Upload pipeline

1. The upload is streamed to disk. The API checks the size limit and the PDF signature, and rejects a file identical to the current version.
2. A version row and a job row are created in one transaction. The job is put on the Redis queue after that transaction commits.
3. The worker runs these stages and reports a percentage for each:

   | Stage | Progress |
   |---|---|
   | validating | 0–5% |
   | extracting (per page; shown as `ocr` for scanned pages) | 5–45% |
   | chunking | 45–48% |
   | embedding (per batch) | 48–90% |
   | indexing | 90–97% |
   | activating | 97–100% |

4. Progress is written to `ingestion_jobs` and published on Redis.
5. `GET /api/admin/ingestion/events` (SSE) sends a snapshot of running jobs from Postgres, then live events. The documents page shows a progress bar per version.
6. Temporary database and Redis errors are retried twice. A worker that stops sending heartbeats has its job marked failed after 2 minutes. Failed versions can be retried from the version history.

### Authentication and access

- Passwords are hashed with bcrypt (cost 12).
- A 15-minute JWT access token and a 7-day rotating refresh token travel in `httpOnly`, `SameSite=Strict` cookies. Cookies are used because the browser's `EventSource` can't send an `Authorization` header.
- If a refresh token is reused after rotation, every session of that user is ended.
- Logins are rate-limited to 5 per minute per username and IP.
- Writes must carry `X-Requested-With`, as CSRF protection.
- A user can read a document if any of the following holds:
  - the user's role is admin or head office
  - the document is for all packages
  - the user is assigned the document's package
  - the user has an individual grant on that document

  This rule is defined once in SQL (`app_readable_document_ids`). Search, page rendering, downloads, SSE and RLS all use it.
- Role, package and grant changes apply on the user's next request. Deactivating a user ends their sessions and open SSE streams.
- New users must change their temporary password at first sign-in.

### Metrics

Each answer stores its latency, provider, model, prompt and completion tokens (as reported by OpenAI, DeepSeek, Gemini or Ollama) and an estimated cost. The **Feedback & Metrics** page shows these per answer, plus totals and averages.

## Plugging in an LLM

By default the app runs in `extractive` mode, which needs no API key. To use a model, set it in `.env` and restart:

| Provider | Default model | Settings |
|---|---|---|
| Gemini | `gemini-2.0-flash` | `LLM_PROVIDER=gemini`, `GEMINI_API_KEY=...` |
| OpenAI | `gpt-4o-mini` | `LLM_PROVIDER=openai`, `OPENAI_API_KEY=...` |
| DeepSeek | `deepseek-chat` | `LLM_PROVIDER=deepseek`, `DEEPSEEK_API_KEY=...` |
| Ollama (local) | `llama3.2` | `LLM_PROVIDER=ollama`, `OLLAMA_MODEL=llama3.2` |

Cost estimates use built-in list prices for the default models. Override them with `LLM_PRICE_INPUT_PER_M` and `LLM_PRICE_OUTPUT_PER_M` (USD per 1M tokens).

## Real PDFs via manifest

```json
[
  { "file": "contract.pdf", "title": "Contract Conditions", "doc_type": "contract", "date_of_issue": "2024-01-10", "effective_date": "2024-01-15", "package": "all" },
  { "file": "circ_01.pdf", "title": "Circular 01", "doc_type": "circular", "date_of_issue": "2024-05-20", "effective_date": "2024-06-01", "package": "all", "amends": "Contract Conditions", "amends_clause": "4.12.3" }
]
```

## Database

- Migrations are plain SQL in `backend/db/migrations/NNNN_name.{up,down}.sql`. Run them with `python -m app.migrate up | down [N] | status`.
- Seeds are in `backend/db/seeds/`. Run them with `python -m app.seed packages | users | demo [--sync] | all`.
  - The user seed refuses to run without `SEED_DEV_PASSWORD`.
  - The demo seed sends the PDFs through the normal upload pipeline. `--sync` indexes them in the seed process instead of queueing them.
- `backend/db/docker-init/01-roles.sh` creates the `roaddoc_app` login role when the Postgres volume is first created. For a database outside Docker, use `backend/db/bootstrap/roles.sql`.

## Tests and evaluation

```bash
./scripts/test-services.sh up        # throwaway Postgres + Redis on ports 55432 / 56379
cd backend
pytest                               # fast: lexical test embedder
RUN_MODEL_TESTS=1 EMBEDDING_BACKEND=e5 pytest   # real multilingual-e5-large, incl. Hindi tests
cd .. && ./scripts/test-services.sh down
```

The suite builds a fresh database and seeds and indexes the sample documents. It talks to Postgres as the RLS-restricted role. It covers:
- chunking and OCR
- BM25 SQL against a Python reference implementation
- the access filter in every candidate query, and RLS on raw reads
- grants and package changes
- amendments and the "as on" date
- replace, rollback, stale writes and failed versions
- the Redis queue, monotonic progress, SSE, and the reaper
- auth: cookies, refresh rotation and reuse, rate limit, CSRF, deactivation
- token usage parsing for each provider
- migrations up/down
- the 32-question benchmark (25 original + 7 that need the document structure)

To run the benchmark on its own against a seeded database: `python eval/run_eval.py`.

Latest results with `multilingual-e5-large` and the extractive answerer:
- **Top-5 retrieval recall:** 32/32 (100%)
- **Citation accuracy:** 32/32 (100%)
- **Average time per question:** about 1 s on CPU (retrieval and answer)

## Assumptions

- A corrected version replaces the old one for every "as on" date. Corrections apply retroactively; amendments over time are modelled as circulars.
- Same-rank documents are documents of the same `doc_type` where neither amends the other. When they disagree, both are shown with their dates.
- Citations are checked against the passages actually retrieved; any other citation is dropped.
- When showing chat history, passages and citations from documents the user can no longer read are hidden.
- The API and the worker each load the embedding model (about 2.5 GB of RAM each).
