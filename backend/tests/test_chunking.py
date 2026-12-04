from app import pg


def _doc_chunks(title):
    with pg.worker_session() as conn:
        doc = conn.execute(
            """SELECT d.id, v.page_count, v.status FROM documents d
               JOIN document_versions v ON v.id = d.current_version_id WHERE d.title = %s""",
            [title],
        ).fetchone()
        chunks = conn.execute(
            """SELECT c.page_number, c.chunk_index, c.chunk_type, c.content, c.token_count
               FROM chunks c JOIN documents d ON d.current_version_id = c.version_id
               WHERE d.id = %s ORDER BY c.chunk_index""",
            [doc["id"]],
        ).fetchall()
    return doc, chunks


def test_tables_stay_in_single_chunk(db):
    _, chunks = _doc_chunks("Quality Control Manual")
    table_chunks = [c for c in chunks if c["chunk_type"] == "table"]
    assert len(table_chunks) >= 2, "Expected both quality tables to be detected as intact table chunks"
    page1_table = [c for c in table_chunks if c["page_number"] == 1][0]["content"]
    for layer in ("Embankment", "Subgrade", "GSB", "WMM", "DBM", "BC"):
        assert layer in page1_table, f"Layer {layer} missing from intact table chunk"


def test_page_numbers_preserved_and_chunk_index_unique(db):
    doc, chunks = _doc_chunks("Contract Conditions")
    assert doc["page_count"] == 4
    assert sorted({c["page_number"] for c in chunks}) == [1, 2, 3, 4]
    indexes = [c["chunk_index"] for c in chunks]
    assert indexes == list(range(len(chunks)))


def test_ocr_extracts_scanned_image_only_pdf(db):
    doc, chunks = _doc_chunks("Scanned Site Directives (OCR)")
    assert doc["status"] == "ready"
    assert doc["page_count"] == 2
    assert chunks and all(c["chunk_type"] == "ocr" for c in chunks)
    combined = " ".join(c["content"].lower() for c in chunks)
    assert "90 days" in combined or "calibration" in combined
    assert "50 lux" in combined or "toll plaza" in combined


def test_every_chunk_has_postings_and_embedding(db):
    with pg.worker_session() as conn:
        missing_terms = conn.execute(
            """SELECT count(*) AS n FROM chunks c
               WHERE NOT EXISTS (SELECT 1 FROM chunk_terms t WHERE t.chunk_id = c.id)"""
        ).fetchone()["n"]
        bad_len = conn.execute(
            """SELECT count(*) AS n FROM chunks c
               WHERE c.token_count <> (SELECT coalesce(sum(tf), 0) FROM chunk_terms t WHERE t.chunk_id = c.id)"""
        ).fetchone()["n"]
        dims = conn.execute("SELECT DISTINCT vector_dims(embedding) AS d FROM chunks").fetchall()
    assert missing_terms == 0
    assert bad_len == 0, "token_count must equal the sum of term frequencies (BM25 |d|)"
    assert [r["d"] for r in dims] == [1024]


def test_clause_detection_skips_ratios_and_measurements():
    from app.pdf_processor import extract_clause_numbers

    sample = (
        "1902.3 Bearing Installation\n"
        "Water-cement ratio shall not exceed 0.45 and slump shall be 2.5 to 7.5 cm.\n"
        "Retention is 2.5% per Cl. 4.12.3 and Clause No. 13.3.\n"
    )
    clauses = extract_clause_numbers(sample)
    assert {"1902.3", "4.12.3", "13.3"} <= set(clauses)
    assert not {"0.45", "2.5", "7.5"} & set(clauses)
