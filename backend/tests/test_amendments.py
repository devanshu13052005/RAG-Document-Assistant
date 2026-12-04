from app.llm import _extractive_answer, extract_verified_citations
from app.retriever import retrieve_passages


def test_latest_circular_wins_over_base_clause(head_office_user):
    passages, _ = retrieve_passages(
        "What is the DBM laying temperature and bitumen grade under clause 505.4?", head_office_user
    )
    assert passages[0].doc_title == "Circular 02 - DBM Temperature Amendment"
    assert passages[0].is_latest_amendment is True
    assert any(p.doc_title == "Technical Specifications" and p.is_superseded for p in passages)

    answer = _extractive_answer("What is the DBM laying temperature?", passages)
    cited_titles = {c["doc_title"] for c in extract_verified_citations(answer, passages)}
    assert "150 deg C" in answer
    assert {"Circular 02 - DBM Temperature Amendment", "Technical Specifications"} <= cited_titles


def test_chained_amendments_and_as_on_date(head_office_user):
    q = "What is the retention money percentage under clause 4.12.3?"

    p_early, _ = retrieve_passages(q, head_office_user, as_on_date="2024-03-01")
    assert p_early[0].doc_title == "Contract Conditions"
    assert not any(p.doc_type == "circular" for p in p_early)

    p_mid, _ = retrieve_passages(q, head_office_user, as_on_date="2024-08-01")
    assert p_mid[0].doc_title == "Circular 01 - Retention Money Amendment"
    assert p_mid[0].is_latest_amendment is True
    assert not any(p.doc_title == "Circular 06 - Retention Money 2025 Amendment" for p in p_mid)

    p_now, _ = retrieve_passages(q, head_office_user)
    assert p_now[0].doc_title == "Circular 06 - Retention Money 2025 Amendment"
    assert p_now[0].is_latest_amendment is True


def test_variant_d_same_rank_disagreement_shows_both_with_dates(head_office_user):
    q = "What is the maximum speed limit in active work zones?"
    passages, _ = retrieve_passages(q, head_office_user)
    conflicts = [p for p in passages if p.disagrees_with]
    assert {p.doc_title for p in conflicts} == {"MoM 04 - Work Zone Safety Review", "MoM 05 - Highway Traffic Audit"}

    answer = _extractive_answer(q, passages)
    cited_titles = {c["doc_title"] for c in extract_verified_citations(answer, passages)}
    assert "40 km/h" in answer and "25 km/h" in answer
    assert "2024-07-12" in answer and "2024-10-18" in answer
    assert {"MoM 04 - Work Zone Safety Review", "MoM 05 - Highway Traffic Audit"} <= cited_titles

    early, _ = retrieve_passages(q, head_office_user, as_on_date="2024-08-01")
    assert not any(p.disagrees_with for p in early)
    assert early[0].doc_title == "MoM 04 - Work Zone Safety Review"


def test_circular_amending_two_clauses_links_both(make_client, make_pdf, run_worker, head_office_user):
    admin = make_client("admin")
    spec = make_pdf("Drainage Spec", [
        "Clause 2101.1 Minimum longitudinal drain slope shall be 1 in 500.",
        "Clause 2101.4 Drain lining concrete shall be M15 grade.",
    ])
    with open(spec, "rb") as f:
        r = admin.post("/api/documents", files={"file": ("drain.pdf", f, "application/pdf")}, data={
            "title": "Drainage Spec", "doc_type": "specification", "date_of_issue": "2024-01-01",
            "effective_date": "2024-01-01", "package": "all"})
    assert r.status_code == 201, r.text
    spec_id = r.json()["document_id"]
    run_worker()

    circ = make_pdf("Circular 21", [
        "Circular 21 amends Clause 2101.1: minimum longitudinal drain slope is now 1 in 300. "
        "It also amends Clause 2101.4: drain lining concrete shall be M20 grade."
    ])
    amendments = f'[{{"document_id": {spec_id}, "clause": "2101.1"}}, {{"document_id": {spec_id}, "clause": "2101.4"}}]'
    with open(circ, "rb") as f:
        r = admin.post("/api/documents", files={"file": ("c21.pdf", f, "application/pdf")}, data={
            "title": "Circular 21 - Drainage Amendment", "doc_type": "circular", "date_of_issue": "2024-03-01",
            "effective_date": "2024-03-01", "package": "all", "amendments": amendments})
    assert r.status_code == 201, r.text
    run_worker()

    for clause, base_text in (("2101.1", "1 in 500"), ("2101.4", "M15")):
        passages, _ = retrieve_passages(f"What does clause {clause} require?", head_office_user)
        assert passages[0].doc_title == "Circular 21 - Drainage Amendment", clause
        assert any(p.doc_title == "Drainage Spec" and p.is_superseded and base_text in p.content for p in passages)
