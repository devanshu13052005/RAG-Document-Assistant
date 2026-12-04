"""Chat endpoints: conversations, streaming answers, feedback."""

import json
import time
import uuid
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field
from psycopg.types.json import Jsonb

from app import pg
from app.auth import UserContext, get_current_user
from app.llm import estimate_cost_usd, extract_verified_citations, stream_rag_answer
from app.retriever import retrieve_passages

router = APIRouter(prefix="/api", tags=["chat"])


class ChatRequest(BaseModel):
    message: str = Field(min_length=1, max_length=2000)
    conversation_id: Optional[uuid.UUID] = None
    as_on_date: Optional[str] = None


class FeedbackRequest(BaseModel):
    message_id: int
    rating: str
    comment: str = Field(default="", max_length=2000)


def _readable_ids(conn, user: UserContext) -> set:
    return {r["document_id"] for r in conn.execute("SELECT document_id FROM app_readable_document_ids(%s)", [user.id])}


@router.get("/conversations")
def list_conversations(user: UserContext = Depends(get_current_user)):
    with pg.session(user.id) as conn:
        rows = conn.execute(
            "SELECT id, title, created_at FROM conversations WHERE user_id = %s ORDER BY updated_at DESC LIMIT 30",
            [user.id],
        ).fetchall()
    return {"conversations": rows}


@router.get("/conversations/{conv_id}/messages")
def get_messages(conv_id: uuid.UUID, user: UserContext = Depends(get_current_user)):
    with pg.session(user.id) as conn:
        conv = conn.execute("SELECT user_id FROM conversations WHERE id = %s", [conv_id]).fetchone()
        if not conv or conv["user_id"] != user.id:
            raise HTTPException(status_code=404, detail="Conversation not found")
        rows = conn.execute(
            """SELECT m.id, m.role, m.content, m.citations, m.retrieved_passages, m.latency_ms,
                      m.prompt_tokens, m.completion_tokens, m.cost_usd, m.created_at,
                      f.rating AS feedback_rating, f.comment AS feedback_comment
               FROM messages m
               LEFT JOIN feedback f ON f.message_id = m.id AND f.user_id = %s
               WHERE m.conversation_id = %s ORDER BY m.id""",
            [user.id, conv_id],
        ).fetchall()
        readable = _readable_ids(conn, user)
    out = []
    for r in rows:
        r = dict(r)
        # Access may have been revoked since the answer was written
        r["citations"] = [c for c in r["citations"] if c.get("doc_id") in readable]
        r["retrieved_passages"] = [p for p in r["retrieved_passages"] if p.get("doc_id") in readable]
        r["cost_usd"] = float(r["cost_usd"]) if r["cost_usd"] is not None else None
        out.append(r)
    return {"messages": out}


@router.post("/chat/stream")
async def chat_stream(req: ChatRequest, user: UserContext = Depends(get_current_user)):
    question = req.message.strip()
    if not question:
        raise HTTPException(status_code=400, detail="Message cannot be empty")
    as_on = (req.as_on_date or "").strip() or None
    conv_id = req.conversation_id or uuid.uuid4()

    def prepare():
        with pg.session(user.id) as conn:
            existing = conn.execute("SELECT user_id FROM conversations WHERE id = %s", [conv_id]).fetchone()
            if not existing:
                conn.execute(
                    "INSERT INTO conversations (id, user_id, title) VALUES (%s, %s, %s)",
                    [conv_id, user.id, question[:60]],
                )
            elif existing["user_id"] != user.id:
                raise HTTPException(status_code=404, detail="Conversation not found")
            else:
                conn.execute("UPDATE conversations SET updated_at = now() WHERE id = %s", [conv_id])
            history = conn.execute(
                "SELECT role, content FROM messages WHERE conversation_id = %s ORDER BY id", [conv_id]
            ).fetchall()
            conn.execute(
                "INSERT INTO messages (conversation_id, role, content, as_on_date) VALUES (%s, 'user', %s, %s)",
                [conv_id, question, as_on],
            )
        return history

    t0 = time.perf_counter()
    history = await run_in_threadpool(prepare)
    # Retrieval embeds the question (CPU) and queries Postgres: keep it off the event loop
    passages, effective_query = await run_in_threadpool(
        retrieve_passages, question, user, 5, as_on, history
    )

    async def events():
        out = []
        usage: dict = {}
        async for tok in stream_rag_answer(
            question, passages, history=history, as_on_date=as_on, effective_query=effective_query, usage=usage
        ):
            out.append(tok)
            yield f"data: {json.dumps({'type': 'token', 'text': tok})}\n\n"

        full_answer = "".join(out).strip()
        latency_ms = int((time.perf_counter() - t0) * 1000)
        citations = extract_verified_citations(full_answer, passages)
        for c in citations:  # citations open the exact version they came from
            c["version_id"] = next((p.version_id for p in passages if p.chunk_id == c["chunk_id"]), None)
        passages_json = [p.to_dict() for p in passages]
        cost = estimate_cost_usd(usage)

        def save():
            with pg.session(user.id) as conn:
                return conn.execute(
                    """INSERT INTO messages (conversation_id, role, content, citations, retrieved_passages,
                                             as_on_date, latency_ms, llm_provider, llm_model,
                                             prompt_tokens, completion_tokens, cost_usd)
                       VALUES (%s, 'assistant', %s, %s, %s, %s, %s, %s, %s, %s, %s, %s) RETURNING id""",
                    [conv_id, full_answer, Jsonb(citations), Jsonb(passages_json), as_on, latency_ms,
                     usage.get("provider"), usage.get("model"), usage.get("prompt_tokens"),
                     usage.get("completion_tokens"), cost],
                ).fetchone()["id"]

        msg_id = await run_in_threadpool(save)
        done = {
            "type": "done", "conversation_id": str(conv_id), "message_id": msg_id,
            "effective_query": effective_query, "citations": citations, "retrieved_passages": passages_json,
            "latency_ms": latency_ms, "prompt_tokens": usage.get("prompt_tokens"),
            "completion_tokens": usage.get("completion_tokens"), "cost_usd": cost, "model": usage.get("model"),
        }
        yield f"data: {json.dumps(done)}\n\n"

    return StreamingResponse(events(), media_type="text/event-stream", headers={"Cache-Control": "no-cache"})


@router.post("/feedback")
def submit_feedback(req: FeedbackRequest, user: UserContext = Depends(get_current_user)):
    if req.rating not in ("up", "down"):
        raise HTTPException(status_code=400, detail="rating must be 'up' or 'down'")
    with pg.session(user.id) as conn:
        owner = conn.execute(
            """SELECT c.user_id FROM messages m JOIN conversations c ON c.id = m.conversation_id
               WHERE m.id = %s AND m.role = 'assistant'""",
            [req.message_id],
        ).fetchone()
        if not owner or owner["user_id"] != user.id:
            raise HTTPException(status_code=404, detail="Message not found")
        conn.execute(
            """INSERT INTO feedback (message_id, user_id, rating, comment) VALUES (%s, %s, %s, %s)
               ON CONFLICT (message_id, user_id) DO UPDATE SET rating = EXCLUDED.rating,
                   comment = EXCLUDED.comment, created_at = now()""",
            [req.message_id, user.id, req.rating, req.comment.strip()],
        )
    return {"status": "saved"}
