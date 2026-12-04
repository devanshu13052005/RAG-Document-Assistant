"""
Run the 25-question RAG evaluation against the configured database.

Reports:
  1. Top-5 retrieval recall: expected document + page among the top 5 passages
  2. Citation accuracy: the answer cites the expected document + page

    python eval/run_eval.py            uses DATABASE_URL (seed it first: python -m app.seed all --sync)
"""

import asyncio
import json
import sys
import time
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BACKEND_DIR))

from app import config, embeddings, pg  # noqa: E402
from app.auth import _to_context, load_user  # noqa: E402
from app.llm import extract_verified_citations, stream_rag_answer  # noqa: E402
from app.retriever import retrieve_passages  # noqa: E402


def _user(username: str):
    with pg.session() as conn:
        row = conn.execute("SELECT id FROM users WHERE username = %s", [username]).fetchone()
        if not row:
            sys.exit(f"user {username!r} not found; seed dev users first")
        return _to_context(load_user(conn, row["id"]))


async def run_evaluation() -> dict:
    questions = json.loads((Path(__file__).resolve().parent / "questions.json").read_text(encoding="utf-8"))
    total = len(questions)
    top5_hits = citation_hits = 0
    misses = []
    users = {}
    t_start = time.perf_counter()

    for item in questions:
        uname = item.get("user", "headoffice")
        user = users.setdefault(uname, _user(uname))
        passages, _ = retrieve_passages(item["question"], user, top_k=5, as_on_date=item.get("as_on_date"))
        exp_doc, exp_page = item["expected_doc"], item["expected_page"]

        in_top5 = any(p.doc_title == exp_doc and p.page_number == exp_page for p in passages[:5])
        top5_hits += in_top5

        tokens = [t async for t in stream_rag_answer(item["question"], passages, as_on_date=item.get("as_on_date"))]
        citations = extract_verified_citations("".join(tokens), passages)
        cited_ok = any(c["doc_title"] == exp_doc and c["page_number"] == exp_page for c in citations)
        citation_hits += cited_ok

        if not (in_top5 and cited_ok):
            misses.append({
                "id": item["id"], "expected": f"{exp_doc}, p. {exp_page}", "in_top5": in_top5,
                "cited_ok": cited_ok, "top_got": [f"{p.doc_title}, p. {p.page_number}" for p in passages[:3]],
            })

    elapsed = time.perf_counter() - t_start
    print(f"Embedding model     : {embeddings.model_name()}")
    print(f"LLM                 : {config.LLM_PROVIDER} ({config.llm_model_name()})")
    print(f"Total Questions     : {total}")
    print(f"Top-5 Recall        : {top5_hits}/{total} ({top5_hits / total * 100:.1f}%)")
    print(f"Citation Accuracy   : {citation_hits}/{total} ({citation_hits / total * 100:.1f}%)")
    print(f"Avg time / question : {elapsed / total * 1000:.0f} ms (retrieval + answer)")
    if misses:
        print("\nMisses:")
        for m in misses:
            print(f"  Q{m['id']}: expected [{m['expected']}] | top5={m['in_top5']} cited={m['cited_ok']} | got={m['top_got']}")
    return {"total": total, "top5": top5_hits, "cited": citation_hits, "misses": misses}


if __name__ == "__main__":
    asyncio.run(run_evaluation())
