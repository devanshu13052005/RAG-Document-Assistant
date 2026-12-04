import json
import time
import uuid
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Optional

from fastapi import BackgroundTasks, Depends, FastAPI, File, Form, HTTPException, Query, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, Response, StreamingResponse
from pydantic import BaseModel

from app import config
from app.db import UserContext, db_session, delete_doc_chunks, get_current_user, init_db, require_admin
from app.llm import extract_verified_citations, stream_rag_answer
from app.pdf_processor import index_document_sync, render_highlighted_page
from app.retriever import retrieve_passages
from app.seed_data import seed_sample_documents

VALID_DOC_TYPES = {"contract", "specification", "quality_manual", "circular", "mom"}


@asynccontextmanager
async def lifespan(_app: FastAPI):
    init_db()
    seed_sample_documents()
    yield


app = FastAPI(title="RoadDoc RAG Assistant", version="1.0.0", lifespan=lifespan)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


class ChatRequest(BaseModel):
    message: str
    conversation_id: Optional[str] = None
    as_on_date: Optional[str] = None


class FeedbackRequest(BaseModel):
    message_id: int
    rating: str
    comment: str = ""


def _check_doc_access(doc_row, user: UserContext) -> None:
    if not doc_row or (not doc_row["is_active"] and not user.is_admin):
        raise HTTPException(status_code=404, detail="Document not found")
    allowed = user.allowed_packages()
    if allowed is not None and doc_row["package"] not in allowed:
        raise HTTPException(status_code=403, detail="You do not have access to this document")


# --- Health & Users ---

@app.get("/api/health")
def health():
    return {"status": "ok"}


@app.get("/api/auth/users")
def list_users():
    with db_session() as conn:
        rows = conn.execute("SELECT id, username, name, role, packages FROM users ORDER BY id").fetchall()
    return {
        "users": [
            {**dict(r), "packages": json.loads(r["packages"])}
            for r in rows
        ]
    }


# --- Documents (Upload, Replace, Status, Highlighted PDF View) ---

@app.get("/api/documents")
def list_documents(user: UserContext = Depends(get_current_user)):
    clauses = ["d.is_active = 1"]
    params = []
    allowed = user.allowed_packages()
    if allowed is not None:
        clauses.append(f"d.package IN ({','.join('?' for _ in allowed)})")
        params.extend(allowed)

    with db_session() as conn:
        rows = conn.execute(
            f"""
            SELECT d.*, target.title AS amends_doc_title,
                   (SELECT COUNT(*) FROM chunks c WHERE c.doc_id = d.id) AS chunk_count
            FROM documents d
            LEFT JOIN documents target ON d.amends_doc_id = target.id
            WHERE {' AND '.join(clauses)}
            ORDER BY d.created_at DESC, d.id DESC
            """,
            params,
        ).fetchall()
    return {"documents": [dict(r) for r in rows]}


@app.post("/api/documents")
async def upload_document(
    background_tasks: BackgroundTasks,
    file: UploadFile = File(...),
    title: str = Form(...),
    doc_type: str = Form(...),
    date_of_issue: str = Form(...),
    effective_date: str = Form(...),
    package: str = Form("all"),
    amends_doc_id: Optional[int] = Form(None),
    amends_clause: Optional[str] = Form(None),
    _admin: UserContext = Depends(require_admin),
):
    if doc_type not in VALID_DOC_TYPES:
        raise HTTPException(status_code=400, detail="Invalid doc_type")
    if not (file.filename or "").lower().endswith(".pdf"):
        raise HTTPException(status_code=400, detail="Only PDF files are supported")

    config.UPLOAD_DIR.mkdir(parents=True, exist_ok=True)
    dest = config.UPLOAD_DIR / f"{uuid.uuid4().hex[:10]}_{Path(file.filename).name}"
    dest.write_bytes(await file.read())

    with db_session() as conn:
        cur = conn.execute(
            """
            INSERT INTO documents (
                title, doc_type, filename, file_path, date_of_issue, effective_date,
                package, amends_doc_id, amends_clause, version, is_active, status
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 1, 1, 'queued')
            """,
            (
                title.strip(),
                doc_type,
                file.filename,
                str(dest),
                date_of_issue.strip(),
                effective_date.strip(),
                package.strip() or "all",
                amends_doc_id if doc_type == "circular" else None,
                (amends_clause or "").strip() or None if doc_type == "circular" else None,
            ),
        )
        doc_id = cur.lastrowid
        row = conn.execute("SELECT * FROM documents WHERE id = ?", (doc_id,)).fetchone()

    background_tasks.add_task(index_document_sync, doc_id)
    return {"document": dict(row)}


@app.post("/api/documents/{doc_id}/replace")
async def replace_document(
    doc_id: int,
    background_tasks: BackgroundTasks,
    file: UploadFile = File(...),
    date_of_issue: Optional[str] = Form(None),
    effective_date: Optional[str] = Form(None),
    _admin: UserContext = Depends(require_admin),
):
    if not (file.filename or "").lower().endswith(".pdf"):
        raise HTTPException(status_code=400, detail="Only PDF files are supported")

    config.UPLOAD_DIR.mkdir(parents=True, exist_ok=True)
    dest = config.UPLOAD_DIR / f"{uuid.uuid4().hex[:10]}_{Path(file.filename).name}"
    dest.write_bytes(await file.read())

    with db_session() as conn:
        old = conn.execute("SELECT * FROM documents WHERE id = ?", (doc_id,)).fetchone()
        if not old:
            raise HTTPException(status_code=404, detail="Document not found")

        # Purge old chunks immediately so old text can never be cited again
        delete_doc_chunks(conn, doc_id)
        conn.execute("UPDATE documents SET is_active = 0 WHERE id = ?", (doc_id,))

        cur = conn.execute(
            """
            INSERT INTO documents (
                title, doc_type, filename, file_path, date_of_issue, effective_date,
                package, amends_doc_id, amends_clause, version, is_active, status
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 1, 'queued')
            """,
            (
                old["title"],
                old["doc_type"],
                file.filename,
                str(dest),
                (date_of_issue or old["date_of_issue"]).strip(),
                (effective_date or old["effective_date"]).strip(),
                old["package"],
                old["amends_doc_id"],
                old["amends_clause"],
                old["version"] + 1,
            ),
        )
        new_id = cur.lastrowid
        conn.execute(
            "UPDATE documents SET amends_doc_id = ? WHERE amends_doc_id = ? AND is_active = 1",
            (new_id, doc_id),
        )
        new_row = conn.execute("SELECT * FROM documents WHERE id = ?", (new_id,)).fetchone()

    background_tasks.add_task(index_document_sync, new_id)
    return {"document": dict(new_row)}


@app.get("/api/documents/{doc_id}/page/{page_number}")
def get_highlighted_page(
    doc_id: int,
    page_number: int,
    chunk_id: Optional[int] = Query(default=None),
    user: UserContext = Depends(get_current_user),
):
    with db_session() as conn:
        doc = conn.execute("SELECT * FROM documents WHERE id = ?", (doc_id,)).fetchone()
        _check_doc_access(doc, user)
        highlight = ""
        if chunk_id is not None:
            ch = conn.execute(
                "SELECT content FROM chunks WHERE id = ? AND doc_id = ?", (chunk_id, doc_id)
            ).fetchone()
            if ch:
                highlight = ch["content"]

    pdf_path = Path(doc["file_path"])
    if not pdf_path.exists():
        raise HTTPException(status_code=404, detail="PDF file missing on disk")
    headers = {"X-Page-Count": str(doc["page_count"])} if doc["page_count"] else {}
    return Response(
        content=render_highlighted_page(pdf_path, page_number, highlight),
        media_type="image/png",
        headers=headers,
    )


@app.get("/api/documents/{doc_id}/file")
def download_pdf(doc_id: int, user: UserContext = Depends(get_current_user)):
    with db_session() as conn:
        doc = conn.execute("SELECT * FROM documents WHERE id = ?", (doc_id,)).fetchone()
        _check_doc_access(doc, user)
    pdf_path = Path(doc["file_path"])
    if not pdf_path.exists():
        raise HTTPException(status_code=404, detail="PDF file missing on disk")
    return FileResponse(str(pdf_path), media_type="application/pdf", filename=doc["filename"])


# --- Chat & Feedback ---

@app.get("/api/conversations")
def list_conversations(user: UserContext = Depends(get_current_user)):
    with db_session() as conn:
        rows = conn.execute(
            "SELECT id, title, created_at FROM conversations WHERE user_id = ? ORDER BY created_at DESC LIMIT 30",
            (user.id,),
        ).fetchall()
    return {"conversations": [dict(r) for r in rows]}


@app.get("/api/conversations/{conv_id}/messages")
def get_messages(conv_id: str, user: UserContext = Depends(get_current_user)):
    with db_session() as conn:
        conv = conn.execute("SELECT user_id FROM conversations WHERE id = ?", (conv_id,)).fetchone()
        if not conv or conv["user_id"] != user.id:
            raise HTTPException(status_code=404, detail="Conversation not found")

        rows = conn.execute(
            """
            SELECT m.*, f.rating AS feedback_rating, f.comment AS feedback_comment
            FROM messages m
            LEFT JOIN feedback f ON f.message_id = m.id AND f.user_id = ?
            WHERE m.conversation_id = ?
            ORDER BY m.id ASC
            """,
            (user.id, conv_id),
        ).fetchall()

    return {
        "messages": [
            {
                **dict(r),
                "citations": json.loads(r["citations"] or "[]"),
                "retrieved_passages": json.loads(r["retrieved_passages"] or "[]"),
            }
            for r in rows
        ]
    }


@app.post("/api/chat/stream")
async def chat_stream(req: ChatRequest, user: UserContext = Depends(get_current_user)):
    question = req.message.strip()
    if not question:
        raise HTTPException(status_code=400, detail="Message cannot be empty")

    as_on = (req.as_on_date or "").strip() or None
    conv_id = req.conversation_id or uuid.uuid4().hex[:12]

    with db_session() as conn:
        existing = conn.execute("SELECT user_id FROM conversations WHERE id = ?", (conv_id,)).fetchone()
        if not existing:
            conn.execute(
                "INSERT INTO conversations (id, user_id, title) VALUES (?, ?, ?)",
                (conv_id, user.id, question[:60]),
            )
        elif existing["user_id"] != user.id:
            raise HTTPException(status_code=403, detail="Cannot access another user's conversation")

        history = [
            dict(r)
            for r in conn.execute(
                "SELECT role, content FROM messages WHERE conversation_id = ? ORDER BY id ASC",
                (conv_id,),
            ).fetchall()
        ]
        conn.execute(
            "INSERT INTO messages (conversation_id, role, content) VALUES (?, 'user', ?)",
            (conv_id, question),
        )

    t0 = time.perf_counter()
    passages, effective_query = retrieve_passages(question, user, top_k=5, as_on_date=as_on, history=history)

    async def events():
        out = []
        async for tok in stream_rag_answer(
            question, passages, history=history, as_on_date=as_on, effective_query=effective_query
        ):
            out.append(tok)
            yield f"data: {json.dumps({'type': 'token', 'text': tok})}\n\n"

        full_answer = "".join(out).strip()
        latency_ms = int((time.perf_counter() - t0) * 1000)
        citations = extract_verified_citations(full_answer, passages)
        passages_json = [p.to_dict() for p in passages]

        with db_session() as conn:
            cur = conn.execute(
                """
                INSERT INTO messages (conversation_id, role, content, citations, retrieved_passages, latency_ms)
                VALUES (?, 'assistant', ?, ?, ?, ?)
                """,
                (conv_id, full_answer, json.dumps(citations), json.dumps(passages_json), latency_ms),
            )
            msg_id = cur.lastrowid

        yield f"data: {json.dumps({'type': 'done', 'conversation_id': conv_id, 'message_id': msg_id, 'effective_query': effective_query, 'citations': citations, 'retrieved_passages': passages_json, 'latency_ms': latency_ms})}\n\n"

    return StreamingResponse(events(), media_type="text/event-stream")


@app.post("/api/feedback")
def submit_feedback(req: FeedbackRequest, user: UserContext = Depends(get_current_user)):
    if req.rating not in ("up", "down"):
        raise HTTPException(status_code=400, detail="rating must be 'up' or 'down'")
    with db_session() as conn:
        if not conn.execute("SELECT 1 FROM messages WHERE id = ?", (req.message_id,)).fetchone():
            raise HTTPException(status_code=404, detail="Message not found")
        conn.execute("DELETE FROM feedback WHERE message_id = ? AND user_id = ?", (req.message_id, user.id))
        conn.execute(
            "INSERT INTO feedback (message_id, user_id, rating, comment) VALUES (?, ?, ?, ?)",
            (req.message_id, user.id, req.rating, req.comment.strip()),
        )
    return {"status": "saved"}


# --- Admin Feedback & Stats ---

@app.get("/api/admin/feedback")
def admin_feedback(_admin: UserContext = Depends(require_admin)):
    with db_session() as conn:
        rows = conn.execute(
            """
            SELECT f.id, f.rating, f.comment, f.created_at,
                   u.name AS user_name, m.content AS answer,
                   (SELECT um.content FROM messages um
                    WHERE um.conversation_id = m.conversation_id AND um.role = 'user' AND um.id < m.id
                    ORDER BY um.id DESC LIMIT 1) AS question
            FROM feedback f
            JOIN users u ON f.user_id = u.id
            JOIN messages m ON f.message_id = m.id
            ORDER BY f.created_at DESC
            """
        ).fetchall()
    return {"feedback": [dict(r) for r in rows]}


@app.get("/api/admin/stats")
def admin_stats(_admin: UserContext = Depends(require_admin)):
    with db_session() as conn:
        msg_stats = conn.execute(
            "SELECT COUNT(*) AS total_answers, COALESCE(AVG(latency_ms), 0) AS avg_latency_ms FROM messages WHERE role = 'assistant'"
        ).fetchone()
    model_map = {
        "gemini": config.GEMINI_MODEL,
        "openai": config.OPENAI_MODEL,
        "ollama": config.OLLAMA_MODEL,
        "extractive": "extractive-local (no key)",
    }
    return {
        "llm_provider": config.LLM_PROVIDER,
        "llm_model": model_map.get(config.LLM_PROVIDER, config.LLM_PROVIDER),
        "total_answers": msg_stats["total_answers"],
        "avg_latency_ms": round(msg_stats["avg_latency_ms"], 1),
    }
