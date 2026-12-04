import asyncio
import json
import re
from typing import AsyncGenerator, Dict, List, Optional, Tuple

import httpx

from app import config
from app.pdf_processor import extract_query_clauses as extract_clause_numbers
from app.retriever import RetrievedPassage

MIN_RELEVANCE_SCORE = 0.14
MIN_COVERAGE = 0.50  # offline mode: top passages must contain most of the important question words

SYSTEM_PROMPT = """You are a strict Road Project Document Assistant.
Rules you must follow:
1. Answer ONLY using the provided document excerpts. Never use outside knowledge or guess.
2. Every factual statement must end with an exact citation in the format [Document Title, p. X], matching the excerpt labels verbatim.
3. If a circular amends a base clause, apply the LATEST amended rule, cite BOTH the original clause and the amending circular, and clearly state what changed.
4. If the user asks about a specific clause number, include the exact wording from the excerpt.
5. If the user asks about a table, answer from the exact row and column and include that table row in markdown.
6. If the excerpts do not contain the answer, reply: "I could not find this information in the project documents." Do not fabricate an answer.
7. If the user asks in Hindi, respond in Hindi while keeping exact [Document Title, p. X] citations.
8. If two documents of the same rank (same document type) disagree and neither amends the other, show BOTH with their dates and [Document Title, p. X] citations, and DO NOT choose between them."""


def build_context_block(passages: List[RetrievedPassage], as_on_date: Optional[str] = None) -> str:
    lines = []
    if as_on_date:
        lines.append(f"NOTE: User is querying rules in force as on {as_on_date}.\n")

    for i, p in enumerate(passages, 1):
        status_tag = ""
        if p.is_latest_amendment:
            status_tag = f" | LATEST AMENDED RULE (effective {p.effective_date}, amends clause {p.amends_clause})"
        elif p.is_superseded and p.amended_by:
            latest = p.amended_by[0]
            status_tag = f" | SUPERSEDED by {latest['title']} (effective {latest['effective_date']})"
        elif p.disagrees_with:
            others = ", ".join(f"{d['title']} ({d['effective_date']})" for d in p.disagrees_with)
            status_tag = (
                f" | SAME-RANK DISAGREEMENT with {others} "
                f"(neither amends the other — show both with dates and do not choose)"
            )

        header = (
            f"--- Excerpt {i}: [{p.doc_title}, p. {p.page_number}] "
            f"(type={p.doc_type}, pkg={p.package}, issued={p.date_of_issue}, effective={p.effective_date}{status_tag}) ---"
        )
        lines.append(header)
        lines.append(p.content.strip())
        lines.append("")
    return "\n".join(lines)


def build_not_found_answer(passages: List[RetrievedPassage]) -> str:
    msg = "I could not find a direct answer to this question in the project documents you have access to."
    if passages:
        msg += "\n\nClosest passages found:"
        for p in passages[:3]:
            preview = p.content.replace("\n", " ")[:180].strip()
            msg += f"\n- [{p.doc_title}, p. {p.page_number}]: \"{preview}...\""
    return msg


def extract_verified_citations(answer_text: str, passages: List[RetrievedPassage]) -> List[dict]:
    """
    Build clickable citation objects strictly from retrieved passages.
    Only citations that actually appear in retrieved passages are returned.
    """
    # Map (lower_title, page_number) -> passage
    lookup: Dict[Tuple[str, int], RetrievedPassage] = {}
    for p in passages:
        key = (p.doc_title.lower().strip(), p.page_number)
        if key not in lookup or p.score > lookup[key].score:
            lookup[key] = p

    # Match [Doc Title, p. 3] or [Doc Title, page 3]
    pattern = re.compile(r"\[([^,\]]+),\s*(?:p\.?|page)\s*(\d+)\]", re.IGNORECASE)
    found: List[dict] = []
    seen = set()

    for m in pattern.finditer(answer_text):
        title_raw = m.group(1).strip()
        page_num = int(m.group(2))
        key = (title_raw.lower(), page_num)
        matched = lookup.get(key)

        # Allow slight title match if LLM trimmed a subtitle
        if not matched:
            for (t_low, pg), p in lookup.items():
                if pg == page_num and (title_raw.lower() in t_low or t_low in title_raw.lower()):
                    matched = p
                    break

        if matched and (matched.doc_id, matched.page_number, matched.chunk_id) not in seen:
            seen.add((matched.doc_id, matched.page_number, matched.chunk_id))
            found.append(
                {
                    "label": f"{matched.doc_title}, p. {matched.page_number}",
                    "doc_id": matched.doc_id,
                    "doc_title": matched.doc_title,
                    "page_number": matched.page_number,
                    "chunk_id": matched.chunk_id,
                    "chunk_type": matched.chunk_type,
                    "snippet": matched.content[:300],
                }
            )

    return found


_ROW_STOPWORDS = {
    "what", "is", "are", "the", "for", "of", "in", "on", "to", "and", "or", "a", "an",
    "how", "many", "much", "needed", "required", "require", "requirement", "test", "frequency",
    "table", "layer", "quality", "manual", "maximum", "minimum", "under", "per",
}


def _extractive_answer(query: str, passages: List[RetrievedPassage]) -> str:
    """
    Deterministic offline answer generator used when no external LLM API key is configured.
    Strictly cites retrieved passages, applies latest amended rules, and formats tables/clauses cleanly.
    """
    q_clauses = extract_clause_numbers(query)
    q_tokens = {t for t in re.findall(r"[a-z0-9]+", query.lower()) if t not in _ROW_STOPWORDS}

    # 1. If the top-ranked passage is an active amending circular, format as latest amended rule
    if passages[0].is_latest_amendment:
        circ = passages[0]
        superseded = [p for p in passages if p.is_superseded and p.doc_id == circ.amends_doc_id]
        parts = [
            f"**Latest Amended Rule (effective {circ.effective_date}):**",
            f"{circ.content.strip()} [{circ.doc_title}, p. {circ.page_number}]",
        ]
        if superseded:
            base = superseded[0]
            parts.append(
                f"\n**Original Rule (now superseded):**\n"
                f"{base.content.strip()} [{base.doc_title}, p. {base.page_number}]"
            )
            parts.append(
                f"\n**What Changed:** {circ.doc_title} (effective {circ.effective_date}) "
                f"amends Clause {circ.amends_clause} of {base.doc_title}. "
                f"Apply the circular's updated requirement above [{circ.doc_title}, p. {circ.page_number}] "
                f"[{base.doc_title}, p. {base.page_number}]."
            )
        return "\n\n".join(parts)

    # 1.5 Same-rank disagreement (Variant D): show all conflicting docs with their dates and do not choose
    conflicts = [p for p in passages if p.disagrees_with]
    if len(conflicts) >= 2:
        conflicts.sort(key=lambda p: (p.effective_date, p.date_of_issue, p.doc_id))
        rank_label = conflicts[0].doc_type.replace("_", " ")
        lines = [
            f"**Disagreement between documents of the same rank ({rank_label}) — neither amends the other:**",
            "Both documents are shown below with their dates without choosing between them:",
        ]
        for idx, p in enumerate(conflicts, 1):
            date_info = (
                f"Date: {p.effective_date}"
                if p.date_of_issue == p.effective_date
                else f"Issued: {p.date_of_issue}, Effective: {p.effective_date}"
            )
            lines.append(
                f"{idx}. **{p.doc_title}** ({date_info}):\n"
                f"{p.content.strip()} [{p.doc_title}, p. {p.page_number}]"
            )
        return "\n\n".join(lines)

    # 2. Exact clause lookup (Variant A): return the clause verbatim
    if q_clauses:
        for p in passages:
            if any(c in p.clause_numbers for c in q_clauses):
                return f"{p.content.strip()} [{p.doc_title}, p. {p.page_number}]"

    # 3. Table question (Variant B): return header + best-matching row(s)
    top = passages[0]
    if top.chunk_type == "table":
        all_lines = [ln for ln in top.content.splitlines() if ln.strip()]
        table_lines = [ln for ln in all_lines if ln.strip().startswith("|")]
        caption_lines = [ln for ln in all_lines if not ln.strip().startswith("|")]
        if len(table_lines) >= 3:
            header, sep = table_lines[0], table_lines[1]
            data_rows = table_lines[2:]
            scored_rows = []
            for r in data_rows:
                row_tokens = set(re.findall(r"[a-z0-9]+", r.lower()))
                hits = len(q_tokens & row_tokens)
                if hits > 0:
                    scored_rows.append((hits, r))
            if scored_rows:
                best_hits = max(h for h, _ in scored_rows)
                selected = [r for h, r in scored_rows if h == best_hits][:3]
            else:
                selected = data_rows[:5]
            table_md = "\n".join([header, sep, *selected])
            heading = f"{caption_lines[0]} " if caption_lines else "From the quality table "
            return (
                f"{heading}[{top.doc_title}, p. {top.page_number}]:\n\n"
                f"{table_md}\n\n"
                f"Source: [{top.doc_title}, p. {top.page_number}]"
            )

    # 4. General extractive synthesis from top 1-2 relevant passages
    relevant = [p for p in passages[:2] if p.score >= MIN_RELEVANCE_SCORE]
    if not relevant:
        return build_not_found_answer(passages)

    blocks = []
    for p in relevant:
        blocks.append(f"{p.content.strip()} [{p.doc_title}, p. {p.page_number}]")
    return "\n\n".join(blocks)


def _llm_configured() -> bool:
    p = config.LLM_PROVIDER
    return (p == "gemini" and bool(config.GEMINI_API_KEY)) or (p == "openai" and bool(config.OPENAI_API_KEY)) or p == "ollama"


def _is_relevant(query: str, passages: List[RetrievedPassage]) -> bool:
    if not passages:
        return False
    q_clauses = extract_clause_numbers(query)
    if q_clauses and any(
        any(c in p.clause_numbers for c in q_clauses) or p.amends_clause in q_clauses for p in passages
    ):
        return True
    if passages[0].score < MIN_RELEVANCE_SCORE:
        return False
    # A real LLM can judge whether the passages answer the question; offline mode needs a word check
    if not _llm_configured():
        return max(p.coverage for p in passages[:3]) >= MIN_COVERAGE
    return True


async def _type_out(text: str) -> AsyncGenerator[str, None]:
    for token in re.findall(r"\S+\s*", text):
        yield token
        await asyncio.sleep(0.006)


async def stream_rag_answer(
    query: str,
    passages: List[RetrievedPassage],
    history: Optional[List[dict]] = None,
    as_on_date: Optional[str] = None,
    effective_query: Optional[str] = None,
) -> AsyncGenerator[str, None]:
    """Stream tokens for the RAG answer, falling back cleanly if passages don't answer the question."""
    check_query = effective_query or query
    if not _is_relevant(check_query, passages):
        async for tok in _type_out(build_not_found_answer(passages)):
            yield tok
        return

    if not _llm_configured():
        async for tok in _type_out(_extractive_answer(check_query, passages)):
            yield tok
        return

    hist_text = "\n".join(f"{m['role'].upper()}: {m['content'][:300]}" for m in (history or [])[-4:])
    user_prompt = (
        f"Conversation so far:\n{hist_text or '(none)'}\n\n"
        f"Project Document Excerpts:\n{build_context_block(passages, as_on_date=as_on_date)}\n"
        f"Question: {query}\n"
        f"Answer (cite every statement as [Document Title, p. X]):"
    )
    streamer = {"gemini": _stream_gemini, "openai": _stream_openai, "ollama": _stream_ollama}[config.LLM_PROVIDER]

    written = []
    try:
        async for tok in streamer(user_prompt):
            written.append(tok)
            yield tok
    except Exception as exc:
        if not written:
            # LLM down or bad key before anything was sent: answer offline instead
            async for tok in _type_out(_extractive_answer(check_query, passages)):
                yield tok
            return
        yield f"\n\n_(The model connection dropped: {type(exc).__name__}. Answer may be incomplete.)_"
        return

    # The model decided the passages don't answer it: still show the closest passages
    if "could not find" in "".join(written).lower():
        closest = build_not_found_answer(passages).split("\n\n", 1)
        if len(closest) > 1:
            yield "\n\n" + closest[1]


async def _stream_gemini(user_prompt: str) -> AsyncGenerator[str, None]:
    url = (
        f"https://generativelanguage.googleapis.com/v1beta/models/"
        f"{config.GEMINI_MODEL}:streamGenerateContent?alt=sse&key={config.GEMINI_API_KEY}"
    )
    payload = {
        "systemInstruction": {"parts": [{"text": SYSTEM_PROMPT}]},
        "contents": [{"role": "user", "parts": [{"text": user_prompt}]}],
        "generationConfig": {"temperature": 0.1},
    }
    async with httpx.AsyncClient(timeout=60.0) as client:
        async with client.stream("POST", url, json=payload) as resp:
            resp.raise_for_status()
            async for line in resp.aiter_lines():
                if not line.startswith("data:"):
                    continue
                raw = line[5:].strip()
                if not raw or raw == "[DONE]":
                    continue
                data = json.loads(raw)
                for cand in data.get("candidates", []):
                    for part in cand.get("content", {}).get("parts", []):
                        txt = part.get("text")
                        if txt:
                            yield txt


async def _stream_openai(user_prompt: str) -> AsyncGenerator[str, None]:
    url = "https://api.openai.com/v1/chat/completions"
    headers = {"Authorization": f"Bearer {config.OPENAI_API_KEY}"}
    payload = {
        "model": config.OPENAI_MODEL,
        "temperature": 0.1,
        "stream": True,
        "messages": [
            {"role": "system", "content": SYSTEM_PROMPT},
            {"role": "user", "content": user_prompt},
        ],
    }
    async with httpx.AsyncClient(timeout=60.0) as client:
        async with client.stream("POST", url, headers=headers, json=payload) as resp:
            resp.raise_for_status()
            async for line in resp.aiter_lines():
                if not line.startswith("data:"):
                    continue
                raw = line[5:].strip()
                if not raw or raw == "[DONE]":
                    continue
                data = json.loads(raw)
                delta = data.get("choices", [{}])[0].get("delta", {})
                txt = delta.get("content")
                if txt:
                    yield txt


async def _stream_ollama(user_prompt: str) -> AsyncGenerator[str, None]:
    url = f"{config.OLLAMA_BASE_URL}/api/chat"
    payload = {
        "model": config.OLLAMA_MODEL,
        "stream": True,
        "options": {"temperature": 0.1},
        "messages": [
            {"role": "system", "content": SYSTEM_PROMPT},
            {"role": "user", "content": user_prompt},
        ],
    }
    async with httpx.AsyncClient(timeout=90.0) as client:
        async with client.stream("POST", url, json=payload) as resp:
            resp.raise_for_status()
            async for line in resp.aiter_lines():
                if not line.strip():
                    continue
                data = json.loads(line)
                txt = data.get("message", {}).get("content")
                if txt:
                    yield txt
