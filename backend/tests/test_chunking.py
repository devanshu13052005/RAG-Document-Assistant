from app.db import db_session
from app.pdf_processor import extract_pdf_chunks


def test_tables_stay_in_single_chunk(seeded_db):
    db_path, _ = seeded_db
    with db_session(db_path) as conn:
        doc = conn.execute(
            "SELECT id, file_path FROM documents WHERE title = 'Quality Control Manual'"
        ).fetchone()
        chunks = conn.execute(
            "SELECT page_number, chunk_type, content FROM chunks WHERE doc_id = ? ORDER BY page_number, chunk_index",
            (doc["id"],),
        ).fetchall()

    table_chunks = [c for c in chunks if c["chunk_type"] == "table"]
    assert len(table_chunks) >= 2, "Expected both quality tables to be detected as intact table chunks"

    page1_table = [c for c in table_chunks if c["page_number"] == 1][0]["content"]
    # All 6 road layers must remain together in the same chunk
    for layer in ("Embankment", "Subgrade", "GSB", "WMM", "DBM", "BC"):
        assert layer in page1_table, f"Layer {layer} missing from intact table chunk"


def test_page_numbers_preserved(seeded_db):
    db_path, _ = seeded_db
    with db_session(db_path) as conn:
        doc = conn.execute(
            "SELECT id, page_count FROM documents WHERE title = 'Contract Conditions'"
        ).fetchone()
        pages = conn.execute(
            "SELECT DISTINCT page_number FROM chunks WHERE doc_id = ? ORDER BY page_number",
            (doc["id"],),
        ).fetchall()

    assert doc["page_count"] == 4
    assert [p["page_number"] for p in pages] == [1, 2, 3, 4]


def test_ocr_extracts_scanned_image_only_pdf(seeded_db):
    db_path, _ = seeded_db
    with db_session(db_path) as conn:
        doc = conn.execute(
            "SELECT id, status, page_count FROM documents WHERE title = 'Scanned Site Directives (OCR)'"
        ).fetchone()
        chunks = conn.execute(
            "SELECT page_number, chunk_type, content FROM chunks WHERE doc_id = ? ORDER BY page_number",
            (doc["id"],),
        ).fetchall()

    assert doc["status"] == "ready"
    assert doc["page_count"] == 2
    assert all(c["chunk_type"] == "ocr" for c in chunks)

    combined = " ".join(c["content"].lower() for c in chunks)
    assert "90 days" in combined or "calibration" in combined
    assert "50 lux" in combined or "toll plaza" in combined
