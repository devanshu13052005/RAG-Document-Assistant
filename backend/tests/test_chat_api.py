import asyncio
import json

import httpx
import pytest

from app import config, llm, pg


def _chat(client, message, conversation_id=None, as_on_date=None):
    r = client.post("/api/chat/stream", json={
        "message": message, "conversation_id": conversation_id, "as_on_date": as_on_date})
    assert r.status_code == 200, r.text
    events = [json.loads(line[5:]) for line in r.text.split("\n\n") if line.startswith("data:")]
    tokens = "".join(e["text"] for e in events if e["type"] == "token")
    return tokens, events[-1]


def test_chat_streams_cites_and_records_metrics(make_client):
    eng = make_client("eng_pkg1")
    answer, done = _chat(eng, "What does clause 13.3 say?")
    assert done["type"] == "done"
    assert "Variation Procedure" in answer
    cite = done["citations"][0]
    assert cite["doc_title"] == "Contract Conditions" and cite["page_number"] == 3 and cite["version_id"]
    assert done["latency_ms"] > 0 and done["cost_usd"] == 0 and done["prompt_tokens"] == 0

    # Follow-up uses the conversation
    _, done2 = _chat(eng, "and what about clause 6.2.1?", conversation_id=done["conversation_id"])
    assert done2["conversation_id"] == done["conversation_id"]

    msgs = eng.get(f"/api/conversations/{done['conversation_id']}/messages").json()["messages"]
    assert [m["role"] for m in msgs] == ["user", "assistant", "user", "assistant"]
    assert msgs[1]["citations"] and msgs[1]["latency_ms"] > 0

    # Feedback, visible to admin with latency and cost
    assert eng.post("/api/feedback", json={"message_id": done["message_id"], "rating": "down",
                                           "comment": "needs the date"}).status_code == 200
    admin = make_client("admin")
    fb = admin.get("/api/admin/feedback").json()["feedback"]
    assert any(f["comment"] == "needs the date" and f["question"] == "What does clause 13.3 say?" for f in fb)
    stats = admin.get("/api/admin/stats").json()
    assert stats["total_answers"] >= 2 and stats["avg_latency_ms"] > 0
    assert "total_cost_usd" in stats and stats["recent_answers"]


def test_other_users_conversations_are_private(make_client):
    a = make_client("eng_pkg1")
    b = make_client("eng_pkg2")
    _, done = _chat(a, "What are the normal site working hours?")
    assert b.get(f"/api/conversations/{done['conversation_id']}/messages").status_code == 404
    assert b.post("/api/chat/stream", json={"message": "hi", "conversation_id": done["conversation_id"]}).status_code == 404
    assert b.post("/api/feedback", json={"message_id": done["message_id"], "rating": "up"}).status_code == 404


def test_restricted_minutes_never_reach_the_answer(make_client):
    eng1 = make_client("eng_pkg1")
    answer, done = _chat(eng1, "What pile load test is required at chainage 28+400 and what is the borrow area compensation?")
    assert all(p["package"] in ("all", "PKG-1") for p in done["retrieved_passages"])
    assert "kentledge" not in answer.lower()


def test_history_hides_passages_after_access_is_revoked(make_client, db):
    admin = make_client("admin")
    eng = make_client("eng_pkg12")
    _, done = _chat(eng, "What pile load test is required at chainage 28+400?")
    conv = done["conversation_id"]
    before = eng.get(f"/api/conversations/{conv}/messages").json()["messages"][1]
    assert any(p["package"] == "PKG-2" for p in before["retrieved_passages"])
    uid = db["eng_pkg12"].id
    try:
        admin.put(f"/api/admin/users/{uid}/packages", json={"packages": ["PKG-1"]})
        after = eng.get(f"/api/conversations/{conv}/messages").json()["messages"][1]
        assert not any(p["package"] == "PKG-2" for p in after["retrieved_passages"])
        assert not any(c["doc_title"].startswith("MoM 02") for c in after["citations"])
    finally:
        admin.put(f"/api/admin/users/{uid}/packages", json={"packages": ["PKG-1", "PKG-2"]})


def _sse_body(chunks):
    return "".join(f"data: {json.dumps(c)}\n\n" for c in chunks) + "data: [DONE]\n\n"


@pytest.mark.parametrize("provider,model", [("deepseek", "deepseek-chat"), ("openai", "gpt-4o-mini")])
def test_openai_compatible_usage_and_cost(monkeypatch, provider, model):
    body = _sse_body([
        {"choices": [{"delta": {"content": "Hello "}}]},
        {"choices": [{"delta": {"content": "world"}}]},
        {"choices": [], "usage": {"prompt_tokens": 1200, "completion_tokens": 300}},
    ])
    seen = {}

    def handler(request):
        seen["payload"] = json.loads(request.content)
        return httpx.Response(200, text=body)

    real = httpx.AsyncClient
    monkeypatch.setattr(httpx, "AsyncClient", lambda **kw: real(transport=httpx.MockTransport(handler), **kw))
    usage = {"prompt_tokens": 0, "completion_tokens": 0, "model": model}
    streamer = llm._stream_deepseek if provider == "deepseek" else llm._stream_openai

    async def run():
        return "".join([t async for t in streamer("q", usage)])

    assert asyncio.run(run()) == "Hello world"
    assert seen["payload"]["stream_options"] == {"include_usage": True}
    assert (usage["prompt_tokens"], usage["completion_tokens"]) == (1200, 300)
    price_in, price_out = config.DEFAULT_PRICES[model]
    assert llm.estimate_cost_usd(usage) == pytest.approx((1200 * price_in + 300 * price_out) / 1e6)


def test_gemini_and_ollama_usage(monkeypatch):
    gem = _sse_body([
        {"candidates": [{"content": {"parts": [{"text": "A"}]}}], "usageMetadata": {"promptTokenCount": 10}},
        {"candidates": [{"content": {"parts": [{"text": "B"}]}}],
         "usageMetadata": {"promptTokenCount": 10, "candidatesTokenCount": 4}},
    ])
    oll = "\n".join(json.dumps(x) for x in [
        {"message": {"content": "X"}, "done": False},
        {"message": {"content": ""}, "done": True, "prompt_eval_count": 7, "eval_count": 3},
    ])

    def handler(request):
        return httpx.Response(200, text=gem if "googleapis" in str(request.url) else oll)

    real = httpx.AsyncClient
    monkeypatch.setattr(httpx, "AsyncClient", lambda **kw: real(transport=httpx.MockTransport(handler), **kw))

    async def run(streamer, usage):
        return "".join([t async for t in streamer("q", usage)])

    u1 = {"prompt_tokens": 0, "completion_tokens": 0}
    assert asyncio.run(run(llm._stream_gemini, u1)) == "AB" and (u1["prompt_tokens"], u1["completion_tokens"]) == (10, 4)
    u2 = {"prompt_tokens": 0, "completion_tokens": 0}
    assert asyncio.run(run(llm._stream_ollama, u2)) == "X" and (u2["prompt_tokens"], u2["completion_tokens"]) == (7, 3)
