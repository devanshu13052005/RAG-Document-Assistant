from app.llm import _extractive_answer, extract_verified_citations
from app.retriever import retrieve_passages


def test_latest_circular_wins_over_base_clause(seeded_db, head_office_user):
    db_path, _ = seeded_db
    passages, _ = retrieve_passages(
        query="What is the DBM laying temperature and bitumen grade under clause 505.4?",
        user=head_office_user,
        db_path=db_path,
    )
    assert passages[0].doc_title == "Circular 02 - DBM Temperature Amendment"
    assert passages[0].is_latest_amendment is True
    assert any(p.doc_title == "Technical Specifications" and p.is_superseded for p in passages)

    answer = _extractive_answer("What is the DBM laying temperature?", passages)
    citations = extract_verified_citations(answer, passages)
    cited_titles = {c["doc_title"] for c in citations}

    assert "150 deg C" in answer
    assert "Circular 02 - DBM Temperature Amendment" in cited_titles
    assert "Technical Specifications" in cited_titles


def test_chained_amendments_and_as_on_date(seeded_db, head_office_user):
    db_path, _ = seeded_db
    q = "What is the retention money percentage under clause 4.12.3?"

    # Before any circular (2024-03-01): base contract 5%
    p_early, _ = retrieve_passages(q, head_office_user, as_on_date="2024-03-01", db_path=db_path)
    assert p_early[0].doc_title == "Contract Conditions"
    assert not any(p.doc_type == "circular" for p in p_early)

    # After Circular 01 (2024-08-01): 3%
    p_mid, _ = retrieve_passages(q, head_office_user, as_on_date="2024-08-01", db_path=db_path)
    assert p_mid[0].doc_title == "Circular 01 - Retention Money Amendment"
    assert p_mid[0].is_latest_amendment is True
    assert not any(p.doc_title == "Circular 06 - Retention Money 2025 Amendment" for p in p_mid)

    # Current (no date / after 2025-01-15): Circular 06 (2.5%) wins
    p_now, _ = retrieve_passages(q, head_office_user, db_path=db_path)
    assert p_now[0].doc_title == "Circular 06 - Retention Money 2025 Amendment"
    assert p_now[0].is_latest_amendment is True


def test_variant_d_same_rank_disagreement_shows_both_with_dates(seeded_db, head_office_user):
    db_path, _ = seeded_db
    q = "What is the maximum speed limit in active work zones?"

    # Both MoM 04 (2024-07-12: 40 km/h) and MoM 05 (2024-10-18: 25 km/h) are same rank and neither amends the other
    passages, _ = retrieve_passages(q, head_office_user, db_path=db_path)
    conflicts = [p for p in passages if p.disagrees_with]
    assert {p.doc_title for p in conflicts} == {
        "MoM 04 - Work Zone Safety Review",
        "MoM 05 - Highway Traffic Audit",
    }

    answer = _extractive_answer(q, passages)
    citations = extract_verified_citations(answer, passages)
    cited_titles = {c["doc_title"] for c in citations}

    assert "40 km/h" in answer and "25 km/h" in answer
    assert "2024-07-12" in answer and "2024-10-18" in answer
    assert "MoM 04 - Work Zone Safety Review" in cited_titles
    assert "MoM 05 - Highway Traffic Audit" in cited_titles

    # If querying "as on" 2024-08-01 before MoM 05 existed, only MoM 04 is in force (no disagreement)
    early_passages, _ = retrieve_passages(q, head_office_user, as_on_date="2024-08-01", db_path=db_path)
    assert not any(p.disagrees_with for p in early_passages)
    assert early_passages[0].doc_title == "MoM 04 - Work Zone Safety Review"


def test_variant_d_opposite_polarity_and_unseen_specs(tmp_path, head_office_user):
    from app.db import db_session, init_db
    from app.pdf_processor import index_document_sync
    from app.seed_data import _make_text_pdf

    db_path = tmp_path / "polarity.db"
    init_db(db_path=db_path)

    spec_a = tmp_path / "spec_a.pdf"
    spec_b = tmp_path / "spec_b.pdf"
    _make_text_pdf(spec_a, [("Spec A", ["Crushed steel slag is permitted in GSB layer after washing."])])
    _make_text_pdf(spec_b, [("Spec B", ["Crushed steel slag is prohibited and shall not be used in GSB layer."])])

    ids = []
    for title, path, dt in [
        ("Spec A - Aggregate Note", spec_a, "2024-03-10"),
        ("Spec B - Pavement Addendum", spec_b, "2024-05-22"),
    ]:
        with db_session(db_path) as conn:
            cur = conn.execute(
                """
                INSERT INTO documents (title, doc_type, filename, file_path, date_of_issue, effective_date, package, status)
                VALUES (?, 'specification', ?, ?, ?, ?, 'all', 'queued')
                """,
                (title, path.name, str(path), dt, dt),
            )
            ids.append(cur.lastrowid)
    for did in ids:
        index_document_sync(did, db_path=db_path)

    q = "Is crushed steel slag permitted in GSB?"
    passages, _ = retrieve_passages(q, head_office_user, db_path=db_path)
    assert len([p for p in passages if p.disagrees_with]) == 2

    answer = _extractive_answer(q, passages)
    assert "2024-03-10" in answer and "2024-05-22" in answer
    assert "permitted" in answer.lower() and "prohibited" in answer.lower()

