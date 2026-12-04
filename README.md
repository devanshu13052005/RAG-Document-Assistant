# RoadDoc RAG — Project Document Assistant

A web chatbot for road project engineers that answers questions strictly from uploaded project PDFs (contracts, technical specs, quality manuals, circulars, and minutes of meetings). Every answer carries clickable `[Document, p. X]` citations, applies the latest amended rule when circulars override older clauses, and filters restricted package documents before retrieval.

## Quick Start (One Command)

Make sure Docker is running, then from the project root:

```bash
docker compose up --build
```

- Frontend: `http://localhost:5173`
- Backend API: `http://localhost:8000` (Swagger docs at `/docs`)

On first startup, if `backend/docs/manifest.json` exists, the backend loads and indexes those real PDFs automatically; otherwise it generates a sample road project dataset (Contract Conditions, Technical Specifications, Quality Control Manual with tables, 6 amending Circulars, package-restricted MoMs for `PKG-1` and `PKG-2`, and a 2-page scanned image-only PDF processed via OCR).

## Plugging in Real Project PDFs

You can either upload PDFs from the **Manage Documents** tab as `admin`, or drop your PDFs + a `manifest.json` into `backend/docs/` before first startup:

```json
[
  { "file": "contract.pdf", "title": "Contract Conditions", "doc_type": "contract", "date_of_issue": "2024-01-10", "effective_date": "2024-01-15", "package": "all" },
  { "file": "circ_01.pdf", "title": "Circular 01", "doc_type": "circular", "date_of_issue": "2024-05-20", "effective_date": "2024-06-01", "package": "all", "amends": "Contract Conditions", "amends_clause": "4.12.3" }
]
```

## Plugging in an LLM Key

By default, the app runs in `extractive` mode so it works right out of the box with zero API keys. To enable a full LLM, copy `.env.example` to `.env` and add your key:

```bash
cp .env.example .env
```

Supported providers:

| Provider | Default Model | Env Variables to Set |
| --- | --- | --- |
| **Gemini** (recommended free tier) | `gemini-2.0-flash` | `LLM_PROVIDER=gemini` and `GEMINI_API_KEY=...` |
| **OpenAI** | `gpt-4o-mini` | `LLM_PROVIDER=openai` and `OPENAI_API_KEY=...` |
| **Ollama** (local) | `llama3.2` | `LLM_PROVIDER=ollama` and `OLLAMA_MODEL=llama3.2` |
| **Extractive** (offline fallback) | `extractive-local` | `LLM_PROVIDER=extractive` (default) |

Restart `docker compose up` after updating `.env`.

## Why This Stack

- **FastAPI (Python)**: Clean async streaming (SSE) for chat, built-in background tasks for PDF indexing, and easy access to Python PDF/OCR libraries.
- **SQLite + FTS5 + scikit-learn TF-IDF**: Zero extra database containers to break during a demo. Most importantly, package access control (`WHERE package IN (...) AND is_active = 1`) runs inside the SQL query itself before any ranking or LLM call happens.
- **PyMuPDF + Tesseract / RapidOCR**: Extracts page-numbered text, keeps tables intact in a single chunk via `find_tables()`, runs OCR on image-only pages, and renders highlighted PDF pages on the fly when a user clicks a citation.
- **React + Vite + Tailwind**: Fast, clean UI with a one-click user/role switcher so anyone testing can verify package restrictions immediately.

## Architecture

```
PDF Upload -> Background Worker (PyMuPDF text + intact tables + OCR)
                    |
                    v
         SQLite (documents, chunks, chunks_fts)
                    |
User Query -> SQL Access Filter (role/package + is_active + as-on date)
                    |
                    v
         Hybrid Search (FTS5 BM25 + TF-IDF cosine + exact clause boost)
                    |
                    v
         Amendment Linker (pulls latest effective circular + base clause)
                    |
                    v
         Streaming LLM / Extractive Answer -> Verified [Doc, p. X] Citations
```

## Data Model

- `users`: demo users with `role` (`admin`, `head_office`, `engineer`) and assigned `packages` JSON array.
- `documents`: metadata (`title`, `doc_type`, `package`, `date_of_issue`, `effective_date`, `amends_doc_id`, `amends_clause`, `version`, `is_active`, `status`, `error_reason`).
- `chunks` & `chunks_fts`: extracted text/table/OCR chunks with `page_number`, `chunk_type`, and detected `clause_numbers`.
- `conversations`, `messages`, `feedback`: chat history, stored citations, answer latency, and thumbs up/down feedback.

## Demo Users

Switch users anytime from the top-left sidebar dropdown (sent via the `X-User` header):

- `admin` — Project Admin (upload/replace docs, view feedback & metrics, sees all packages)
- `headoffice` — Chief Engineer (sees all packages)
- `eng_pkg1` — PKG-1 Engineer (sees `all` + `PKG-1` only; blocked from `PKG-2` MoMs)
- `eng_pkg2` — PKG-2 Engineer (sees `all` + `PKG-2` only; blocked from `PKG-1` MoMs)
- `eng_pkg12` — Multi-package Engineer (sees `all`, `PKG-1`, `PKG-2`)

## Running Locally (Without Docker)

Backend:
```bash
cd backend
python -m venv .venv
# Windows: .venv\Scripts\activate | Mac/Linux: source .venv/bin/activate
pip install -r requirements.txt
uvicorn app.main:app --reload --port 8000
```

Frontend:
```bash
cd frontend
npm install
npm run dev
```

## Tests & Evaluation

Run the automated test suite (chunking, OCR, package access filter, latest-rule-wins amendments, "as on" date, same-rank disagreements, document replacement):

```bash
cd backend
pytest -v
```

Run the 25-question evaluation benchmark (Top-5 retrieval recall & citation accuracy):

```bash
cd backend
python eval/run_eval.py
```

Latest benchmark output on the sample dataset:
- **Top-5 Retrieval Recall**: 25/25 (100.0%)
- **Citation Accuracy**: 25/25 (100.0%)

## Assumptions

- Auth uses a lightweight demo user switcher (`X-User` header) instead of passwords/JWT so reviewers can test role and package isolation in one click.
- When a document is replaced, old chunks are deleted immediately from both `chunks` and `chunks_fts`, and active circulars pointing to the old document are re-linked to the new version.
- Chained amendments (e.g., Circular 06 superseding Circular 01 on Clause 4.12.3) are ordered by `effective_date DESC`, respecting the optional "As on" date filter.
- Same-rank documents mean documents sharing the same `doc_type` where neither amends or supersedes the other; when they disagree on values or permissions, both are shown with their dates without choosing between them (e.g., `MoM 04` vs `MoM 05` on work-zone speed limits).
- Citation links are verified against actually retrieved passages only; any citation not present in retrieved chunks is ignored.
