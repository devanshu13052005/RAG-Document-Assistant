from app.db import db_session, delete_doc_chunks
from app.llm import _is_relevant, build_not_found_answer
from app.pdf_processor import index_document_sync
from app.retriever import retrieve_passages, rewrite_followup_query
from app.seed_data import _make_text_pdf


def test_exact_clause_lookup(seeded_db, head_office_user):
    db_path, _ = seeded_db
    passages, _ = retrieve_passages("What does clause 13.3 say?", head_office_user, db_path=db_path)
    assert passages[0].doc_title == "Contract Conditions"
    assert passages[0].page_number == 3
    assert "Variation Procedure" in passages[0].content


def test_no_guessing_on_missing_topic(seeded_db, head_office_user):
    db_path, _ = seeded_db
    q = "What is the solar panel warranty for airport runways in Mars?"
    passages, _ = retrieve_passages(q, head_office_user, db_path=db_path)
    assert _is_relevant(q, passages) is False
    msg = build_not_found_answer(passages)
    assert "could not find" in msg.lower()


def test_followup_query_rewriting():
    history = [
        {"role": "user", "content": "What is the test frequency for WMM?"},
        {"role": "assistant", "content": "1 test per 1000 sqm."},
    ]
    rewritten = rewrite_followup_query("and for DBM?", history)
    assert "frequency" in rewritten.lower()
    assert "dbm" in rewritten.lower()
    assert "wmm" not in rewritten.lower()


def test_replace_document_purges_old_text(tmp_path, head_office_user):
    from app.db import init_db

    db_path = tmp_path / "replace_test.db"
    init_db(db_path=db_path)

    v1_pdf = tmp_path / "v1.pdf"
    v2_pdf = tmp_path / "v2.pdf"
    _make_text_pdf(v1_pdf, [("Spec V1", ["Clause 7.1 Maximum bitumen storage time is 12 hours only."])])
    _make_text_pdf(v2_pdf, [("Spec V2", ["Clause 7.1 Maximum bitumen storage time is 48 hours under heating."])])

    with db_session(db_path) as conn:
        cur = conn.execute(
            """
            INSERT INTO documents (title, doc_type, filename, file_path, date_of_issue, effective_date, package, status)
            VALUES ('Storage Spec', 'specification', 'v1.pdf', ?, '2024-01-01', '2024-01-01', 'all', 'queued')
            """,
            (str(v1_pdf),),
        )
        old_id = cur.lastrowid

    index_document_sync(old_id, db_path=db_path)
    p_before, _ = retrieve_passages("maximum bitumen storage time", head_office_user, db_path=db_path)
    assert "12 hours" in p_before[0].content

    # Simulate replacement: purge old chunks, mark inactive, index v2
    with db_session(db_path) as conn:
        delete_doc_chunks(conn, old_id)
        conn.execute("UPDATE documents SET is_active = 0 WHERE id = ?", (old_id,))
        cur = conn.execute(
            """
            INSERT INTO documents (title, doc_type, filename, file_path, date_of_issue, effective_date, package, version, status)
            VALUES ('Storage Spec', 'specification', 'v2.pdf', ?, '2024-02-01', '2024-02-01', 'all', 2, 'queued')
            """,
            (str(v2_pdf),),
        )
        new_id = cur.lastrowid

    index_document_sync(new_id, db_path=db_path)
    p_after, _ = retrieve_passages("maximum bitumen storage time 12 hours", head_office_user, db_path=db_path)

    assert len(p_after) >= 1
    assert all("12 hours" not in p.content for p in p_after)
    assert any("48 hours" in p.content for p in p_after)


def test_no_guessing_when_only_entity_matches(seeded_db, head_office_user):
    db_path, _ = seeded_db
    # "Project Director" appears in Clause 13.3, but "salary" is nowhere in the docs
    q = "What is the salary of the project director?"
    passages, _ = retrieve_passages(q, head_office_user, db_path=db_path)
    assert _is_relevant(q, passages) is False


def test_clause_detection_skips_ratios_and_measurements():
    from app.pdf_processor import extract_clause_numbers

    sample = (
        "1902.3 Bearing Installation\n"
        "Water-cement ratio shall not exceed 0.45 and slump shall be 2.5 to 7.5 cm.\n"
        "Retention is 2.5% per Cl. 4.12.3 and Clause No. 13.3.\n"
    )
    clauses = extract_clause_numbers(sample)
    assert "1902.3" in clauses
    assert "4.12.3" in clauses
    assert "13.3" in clauses
    assert "0.45" not in clauses
    assert "2.5" not in clauses
    assert "7.5" not in clauses


def test_table_answer_picks_specific_row(seeded_db, head_office_user):
    from app.llm import _extractive_answer

    db_path, _ = seeded_db
    q = "What is the test frequency for WMM?"
    passages, _ = retrieve_passages(q, head_office_user, db_path=db_path)
    ans = _extractive_answer(q, passages)
    assert "| WMM |" in ans
    assert "| Embankment |" not in ans


def test_manifest_loader_with_custom_pdfs(tmp_path, head_office_user):
    import json
    from app.db import init_db
    from app.seed_data import load_manifest

    docs_dir = tmp_path / "docs"
    upload_dir = tmp_path / "uploads"
    docs_dir.mkdir()
    db_path = tmp_path / "manifest.db"
    init_db(db_path=db_path)

    _make_text_pdf(docs_dir / "spec.pdf", [("Spec", ["1201.2 Minimum clear cover shall be 50 mm."])])
    _make_text_pdf(
        docs_dir / "circ.pdf",
        [("Circ", ["Clause 1201.2 of Spec is amended: minimum clear cover is 75 mm in marine zone."])],
    )

    manifest = [
        # Put circular first in JSON to verify loader resolves target doc regardless of order
        {
            "file": "circ.pdf",
            "title": "Circular Marine Cover",
            "doc_type": "circular",
            "date_of_issue": "2024-06-01",
            "effective_date": "2024-06-15",
            "package": "all",
            "amends": "Bridge Spec",
            "amends_clause": "1201.2",
        },
        {
            "file": "spec.pdf",
            "title": "Bridge Spec",
            "doc_type": "specification",
            "date_of_issue": "2024-01-01",
            "effective_date": "2024-01-01",
            "package": "all",
        },
    ]
    (docs_dir / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")

    load_manifest(docs_dir, db_path=db_path, upload_dir=upload_dir)
    passages, _ = retrieve_passages("What is the minimum clear cover under clause 1201.2?", head_office_user, db_path=db_path)
    assert passages[0].doc_title == "Circular Marine Cover"
    assert passages[0].is_latest_amendment is True
    assert any(p.doc_title == "Bridge Spec" and p.is_superseded for p in passages)

