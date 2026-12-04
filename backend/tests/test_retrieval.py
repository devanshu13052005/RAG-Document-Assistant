import math
from collections import Counter

import pytest

from app import pg, retriever
from app.llm import _extractive_answer, _is_relevant, build_not_found_answer, extract_verified_citations
from app.retriever import retrieve_passages, rewrite_followup_query
from app.textproc import analyze


def test_exact_clause_lookup(head_office_user):
    passages, _ = retrieve_passages("What does clause 13.3 say?", head_office_user)
    assert passages[0].doc_title == "Contract Conditions"
    assert passages[0].page_number == 3
    assert "Variation Procedure" in passages[0].content


def test_no_guessing_on_missing_topic(head_office_user):
    q = "What is the solar panel warranty for airport runways in Mars?"
    passages, _ = retrieve_passages(q, head_office_user)
    assert _is_relevant(q, passages) is False
    assert "could not find" in build_not_found_answer(passages).lower()


def test_no_guessing_when_only_entity_matches(head_office_user):
    # "Project Director" appears in Clause 13.3, but "salary" is nowhere in the docs
    q = "What is the salary of the project director?"
    passages, _ = retrieve_passages(q, head_office_user)
    assert _is_relevant(q, passages) is False


def test_followup_query_rewriting():
    history = [
        {"role": "user", "content": "What is the test frequency for WMM?"},
        {"role": "assistant", "content": "1 test per 1000 sqm."},
    ]
    rewritten = rewrite_followup_query("and for DBM?", history)
    assert "frequency" in rewritten.lower()
    assert "dbm" in rewritten.lower()
    assert "wmm" not in rewritten.lower()


def test_table_answer_picks_specific_row(head_office_user):
    q = "What is the test frequency for WMM?"
    passages, _ = retrieve_passages(q, head_office_user)
    ans = _extractive_answer(q, passages)
    assert "| WMM |" in ans
    assert "| Embankment |" not in ans


def test_answer_from_scanned_page(head_office_user):
    q = "How often must weighbridges be calibrated?"
    passages, _ = retrieve_passages(q, head_office_user)
    assert passages[0].doc_title == "Scanned Site Directives (OCR)"
    assert passages[0].chunk_type == "ocr"


def test_passages_carry_both_scores(head_office_user):
    passages, _ = retrieve_passages("DBM laying temperature", head_office_user)
    assert passages[0].keyword_score > 0
    assert passages[0].semantic_score > 0


def _python_bm25(user, query):
    """Reference BM25 over the same live set, computed in Python from the raw tables."""
    with pg.session(user.id) as conn:
        rows = conn.execute(
            """SELECT c.id, c.token_count FROM chunks c
               JOIN documents d ON d.current_version_id = c.version_id
               JOIN app_readable_document_ids(%s) r ON r.document_id = d.id""",
            [user.id],
        ).fetchall()
        lengths = {r["id"]: r["token_count"] for r in rows}
        terms = list(dict.fromkeys(analyze(query)))
        postings = conn.execute(
            "SELECT term, chunk_id, tf FROM chunk_terms WHERE term = ANY(%s) AND chunk_id = ANY(%s)",
            [terms, list(lengths)],
        ).fetchall()
    n, avgdl = len(lengths), sum(lengths.values()) / len(lengths)
    df = Counter(p["term"] for p in postings)
    scores = Counter()
    for p in postings:
        idf = math.log(1 + (n - df[p["term"]] + 0.5) / (df[p["term"]] + 0.5))
        tf = p["tf"]
        scores[p["chunk_id"]] += idf * tf * 2.2 / (tf + 1.2 * (1 - 0.75 + 0.75 * lengths[p["chunk_id"]] / avgdl))
    return scores


@pytest.mark.parametrize("query", ["retention money percentage", "DBM laying temperature bitumen", "pile load test"])
def test_sql_bm25_matches_reference_implementation(head_office_user, query):
    expected = _python_bm25(head_office_user, query)
    params = {"uid": head_office_user.id, "as_on": None}
    terms = list(dict.fromkeys(analyze(query)))
    with pg.session(head_office_user.id) as conn:
        corpus = retriever._corpus_stats(conn, params, terms)
        got = retriever._bm25(conn, params, corpus, terms)
    assert set(got) == set(expected)
    for chunk_id, score in got.items():
        assert score == pytest.approx(expected[chunk_id], rel=1e-9)


def test_bm25_statistics_exclude_unreadable_documents(pkg1_user, head_office_user):
    params = lambda u: {"uid": u.id, "as_on": None}  # noqa: E731
    with pg.session(pkg1_user.id) as conn:
        restricted = retriever._corpus_stats(conn, params(pkg1_user), ["pile"])
    with pg.session(head_office_user.id) as conn:
        full = retriever._corpus_stats(conn, params(head_office_user), ["pile"])
    assert restricted.n < full.n
    assert restricted.df.get("pile", 0) < full.df.get("pile", 0)


@pytest.mark.model
def test_hindi_question_finds_english_clause(head_office_user):
    # Needs semantic search: no Hindi word appears in the English documents
    passages, _ = retrieve_passages("खंड 6.2.1 के अनुसार साइट पर काम के सामान्य घंटे क्या हैं?", head_office_user)
    assert any(p.doc_title == "Contract Conditions" and "6.2.1" in p.clause_numbers for p in passages[:3])


@pytest.mark.model
def test_hindi_question_without_clause_number(head_office_user):
    passages, _ = retrieve_passages("डीबीएम बिछाने का तापमान क्या है?", head_office_user)
    titles = [p.doc_title for p in passages[:5]]
    assert "Circular 02 - DBM Temperature Amendment" in titles or "Technical Specifications" in titles


def test_citations_only_from_retrieved_passages(head_office_user):
    q = "What does clause 13.3 say?"
    passages, _ = retrieve_passages(q, head_office_user)
    fake = "Per [Imaginary Manual, p. 9] and [Contract Conditions, p. 3]."
    cites = extract_verified_citations(fake, passages)
    assert [c["doc_title"] for c in cites] == ["Contract Conditions"]
