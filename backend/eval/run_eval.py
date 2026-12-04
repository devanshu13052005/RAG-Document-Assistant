"""
Run the 25-question RAG evaluation suite.
Reports:
  1. Top-5 Retrieval Recall (expected doc + page in top 5 passages)
  2. Citation Accuracy (answer cites the expected doc + page)
"""

import asyncio
import json
import sys
from pathlib import Path

# Allow running directly as: python eval/run_eval.py
BACKEND_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BACKEND_DIR))

from app.db import get_user_by_username, init_db
from app.llm import extract_verified_citations, stream_rag_answer
from app.retriever import retrieve_passages
from app.seed_data import seed_sample_documents


async def run_evaluation() -> None:
    init_db()
    seed_sample_documents()

    q_path = Path(__file__).resolve().parent / "questions.json"
    questions = json.loads(q_path.read_text(encoding="utf-8"))

    total = len(questions)
    top5_hits = 0
    citation_hits = 0
    misses = []

    for item in questions:
        user = get_user_by_username(item.get("user", "headoffice"))
        passages, _ = retrieve_passages(
            query=item["question"],
            user=user,
            top_k=5,
            as_on_date=item.get("as_on_date"),
        )

        exp_doc = item["expected_doc"]
        exp_page = item["expected_page"]

        in_top5 = any(
            p.doc_title == exp_doc and p.page_number == exp_page
            for p in passages[:5]
        )
        if in_top5:
            top5_hits += 1

        tokens = []
        async for tok in stream_rag_answer(
            query=item["question"],
            passages=passages,
            as_on_date=item.get("as_on_date"),
        ):
            tokens.append(tok)
        answer = "".join(tokens)

        citations = extract_verified_citations(answer, passages)
        cited_ok = any(
            c["doc_title"] == exp_doc and c["page_number"] == exp_page
            for c in citations
        )
        if cited_ok:
            citation_hits += 1

        if not (in_top5 and cited_ok):
            misses.append(
                {
                    "id": item["id"],
                    "question": item["question"],
                    "expected": f"{exp_doc}, p. {exp_page}",
                    "in_top5": in_top5,
                    "cited_ok": cited_ok,
                    "top_got": [f"{p.doc_title}, p. {p.page_number}" for p in passages[:3]],
                }
            )

    print(f"Total Questions     : {total}")
    print(f"Top-5 Recall        : {top5_hits}/{total} ({(top5_hits / total) * 100:.1f}%)")
    print(f"Citation Accuracy   : {citation_hits}/{total} ({(citation_hits / total) * 100:.1f}%)")

    if misses:
        print("\nMisses:")
        for m in misses:
            print(f"  Q{m['id']}: expected [{m['expected']}] | top5={m['in_top5']} cited={m['cited_ok']} | got={m['top_got']}")


if __name__ == "__main__":
    asyncio.run(run_evaluation())
