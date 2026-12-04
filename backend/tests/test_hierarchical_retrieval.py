"""Retrieval and answers that use the structure tree (legal-style sample documents)."""

import pytest

from app import pg
from app.llm import _extractive_answer
from app.retriever import retrieve_passages

GCC = "General Conditions of Contract"
SPEC = "Specification Section 300 - Earthwork"


def test_named_clause_returns_whole_subtree_in_order(head_office_user):
    q = "What does Sub-Clause 14.3 say?"
    passages, _ = retrieve_passages(q, head_office_user)
    assert passages[0].doc_title == GCC and passages[0].node_number == "14.3"
    answer = _extractive_answer(q, passages)
    positions = [answer.index(s) for s in ("Sub-Clause 14.3 Application", "14.3.1 Timing",
                                           "14.3.2 Supporting documents", "(e) a statement of materials",
                                           "14.3.3 Deductions")]
    assert positions == sorted(positions)
    assert "14.6" not in answer
    assert f"[{GCC}, p. 1]" in answer


def test_section_number_returns_its_sub_units(head_office_user):
    q = "What does clause 301.3 require?"
    passages, _ = retrieve_passages(q, head_office_user)
    answer = _extractive_answer(q, passages)
    assert "301.3.1 Trees with a girth of 300 mm" in answer and "301.3.2 Stumps and roots" in answer
    assert "301.1 Scope" not in answer


def test_list_item_question_finds_its_clause(head_office_user):
    passages, _ = retrieve_passages(
        "Which documents must accompany the Contractor's monthly Statement for interim payment?", head_office_user)
    assert passages[0].node_number == "14.3.2"


def test_parent_heading_words_reach_the_sub_clause(head_office_user):
    # "care of the works" appears only in the parent heading of 17.2.1
    passages, _ = retrieve_passages(
        "Under liability for care of the works, who must rectify loss or damage and at whose cost?", head_office_user)
    assert "17.2.1" in [p.node_number for p in passages[:2]]


def test_split_clause_is_expanded_with_its_other_parts(head_office_user):
    passages, _ = retrieve_passages(
        "What financing charges apply if the Interim Payment Certificate is issued late?", head_office_user)
    hit = next(p for p in passages if not p.expanded and p.node_number == "14.6.1")
    assert hit.page_number == 3 and hit.part_no == hit.part_count
    parts = sorted((p for p in passages if p.node_number == "14.6.1"), key=lambda p: p.part_no)
    assert [p.part_no for p in parts] == list(range(1, hit.part_count + 1))
    # Parts not ranked on their own are added by expansion
    assert {p.page_number for p in parts} == {2, 3}  # each part keeps its own page for citations


def test_expansion_stays_within_budget(head_office_user):
    from app import retriever

    passages, _ = retrieve_passages("What does Sub-Clause 14.3 say?", head_office_user)
    assert sum(len(p.content) for p in passages) <= retriever.EXPANSION_BUDGET_CHARS


def test_table_in_a_clause_answers_row_question(head_office_user):
    q = "What is the bottom width of a lined trapezoidal side drain in Table 300-4?"
    passages, _ = retrieve_passages(q, head_office_user)
    assert passages[0].chunk_type == "table" and passages[0].doc_title == SPEC
    assert "| Lined trapezoidal | 450 mm |" in _extractive_answer(q, passages)


def test_circular_amending_a_parent_clause_supersedes_its_sub_clauses(make_client, make_pdf, run_worker, head_office_user):
    admin = make_client("admin")
    with pg.worker_session() as conn:
        gcc_id = conn.execute("SELECT id FROM documents WHERE title = %s", [GCC]).fetchone()["id"]
    circ = make_pdf("circular-14-3", [
        "Circular 14 amends Sub-Clause 14.3 of the General Conditions of Contract: the monthly Statement shall "
        "now be submitted within 5 days after the end of the month, in electronic form only."])
    with open(circ, "rb") as f:
        r = admin.post("/api/documents", files={"file": ("c14.pdf", f, "application/pdf")}, data={
            "title": "Circular 14 - Interim Payment Statement", "doc_type": "circular",
            "date_of_issue": "2024-07-01", "effective_date": "2024-07-15", "package": "all",
            "amends_doc_id": str(gcc_id), "amends_clause": "14.3"})
    assert r.status_code == 201, r.text
    run_worker()
    try:
        passages, _ = retrieve_passages(
            "Within how many days must the Statement be submitted under 14.3.1 Timing?", head_office_user)
        timing = next(p for p in passages if p.node_number == "14.3.1")
        assert timing.is_superseded
        assert timing.amended_by[0]["title"] == "Circular 14 - Interim Payment Statement"
        assert any(p.doc_title == "Circular 14 - Interim Payment Statement" and p.is_latest_amendment for p in passages)

        before, _ = retrieve_passages("Within how many days must the Statement be submitted under 14.3.1 Timing?",
                                      head_office_user, as_on_date="2024-07-01")
        assert not next(p for p in before if p.node_number == "14.3.1").is_superseded
    finally:
        admin.delete(f"/api/documents/{r.json()['document_id']}")


def test_context_block_shows_section_and_parts(head_office_user):
    from app.llm import build_context_block

    passages, _ = retrieve_passages(
        "What financing charges apply if the Interim Payment Certificate is issued late?", head_office_user)
    block = build_context_block(passages)
    assert 'section="Part I GENERAL PROVISIONS › 14 Contract Price and Payment › 14.6' in block
    assert 'part="1 of' in block


def test_doc_nodes_follow_access_rules(pkg1_user, pkg2_user):
    with pg.worker_session() as conn:
        hidden = conn.execute(
            "SELECT d.id FROM documents d WHERE d.title = 'MoM 02 - PKG-2 Bridge & Borrow Review'").fetchone()["id"]
    with pg.session(pkg1_user.id) as conn:
        assert conn.execute("SELECT count(*) AS n FROM doc_nodes WHERE document_id = %s", [hidden]).fetchone()["n"] == 0
        assert conn.execute("SELECT count(*) AS n FROM doc_nodes").fetchone()["n"] > 0
    with pg.session(pkg2_user.id) as conn:
        assert conn.execute("SELECT count(*) AS n FROM doc_nodes WHERE document_id = %s", [hidden]).fetchone()["n"] >= 1


def test_reindex_in_place_keeps_version_ready_and_answers(head_office_user):
    from app.reindex import queue_reindex
    from app.ingest import run_ingestion

    with pg.worker_session() as conn:
        doc = conn.execute("SELECT id, current_version_id FROM documents WHERE title = %s", [SPEC]).fetchone()
        before = {r["id"] for r in conn.execute("SELECT id FROM chunks WHERE version_id = %s", [doc["current_version_id"]])}
    queued = queue_reindex(doc["id"])
    assert [q.version_id for q in queued] == [doc["current_version_id"]]
    assert queued[0].attempt >= 2
    assert run_ingestion(queued[0].version_id)["chunks"] > 0
    with pg.worker_session() as conn:
        v = conn.execute("SELECT status FROM document_versions WHERE id = %s", [doc["current_version_id"]]).fetchone()
        after = {r["id"] for r in conn.execute("SELECT id FROM chunks WHERE version_id = %s", [doc["current_version_id"]])}
        current = conn.execute("SELECT current_version_id FROM documents WHERE id = %s", [doc["id"]]).fetchone()
    assert v["status"] == "ready" and current["current_version_id"] == doc["current_version_id"]
    assert after and not (after & before)  # rebuilt
    passages, _ = retrieve_passages("What does clause 301.3 require?", head_office_user)
    assert passages[0].doc_title == SPEC


def test_failed_reindex_leaves_old_index(head_office_user):
    from app.reindex import queue_reindex
    from app.ingest import run_ingestion

    with pg.worker_session() as conn:
        doc = conn.execute(
            """SELECT d.id, v.id AS vid, v.storage_path FROM documents d
               JOIN document_versions v ON v.id = d.current_version_id WHERE d.title = %s""", [SPEC]).fetchone()
        before = conn.execute("SELECT count(*) AS n FROM chunks WHERE version_id = %s", [doc["vid"]]).fetchone()["n"]
        conn.execute("UPDATE document_versions SET storage_path = 'missing/file.pdf' WHERE id = %s", [doc["vid"]])
    try:
        (qv,) = queue_reindex(doc["id"])
        assert run_ingestion(qv.version_id).get("failed")
        with pg.worker_session() as conn:
            v = conn.execute("SELECT status FROM document_versions WHERE id = %s", [doc["vid"]]).fetchone()
            n = conn.execute("SELECT count(*) AS n FROM chunks WHERE version_id = %s", [doc["vid"]]).fetchone()["n"]
            job = conn.execute(
                "SELECT status FROM ingestion_jobs WHERE version_id = %s ORDER BY attempt DESC LIMIT 1", [doc["vid"]]
            ).fetchone()
        assert v["status"] == "ready" and n == before and job["status"] == "failed"
    finally:
        with pg.worker_session() as conn:
            conn.execute("UPDATE document_versions SET storage_path = %s WHERE id = %s", [doc["storage_path"], doc["vid"]])


def test_expansion_adds_missing_parts_of_a_hit(head_office_user):
    passages, _ = retrieve_passages(
        "What financing charges apply if the Interim Payment Certificate is issued late?", head_office_user, top_k=1)
    ranked = [p for p in passages if not p.expanded]
    expanded = [p for p in passages if p.expanded]
    assert ranked[0].node_number == "14.6.1"
    assert {p.part_no for p in expanded if p.node_number == "14.6.1"} >= (
        set(range(1, ranked[0].part_count + 1)) - {p.part_no for p in ranked if p.node_number == "14.6.1"})
    assert all(p.node_number == "14.6.1" for p in expanded)
