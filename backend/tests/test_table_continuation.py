"""Tables that continue on the next page get the column names (and caption) of their first page."""

from app.pdf_processor import extract_pdf_chunks
from app.seed_data import _make_table_pdf

HEADER = ["Chainage", "Layer", "Thickness", "Test Frequency"]


def _rows(start, n):
    return [[f"{10 + i}+{i * 100:03d}", f"WMM lot {i}", f"{150 + i} mm", f"1 per {500 + i * 10} sqm"]
            for i in range(start, start + n)]


def _tables(path):
    _, chunks = extract_pdf_chunks(path)
    return {c.page_number: c.content for c in chunks if c.chunk_type == "table"}


def test_continued_table_without_header_gets_header_and_caption(tmp_path):
    pdf = tmp_path / "long_table.pdf"
    _make_table_pdf(pdf, [
        ("Quality Register (Page 1)", "Table 7.2 WMM test register", [HEADER] + _rows(0, 15)),
        ("Quality Register (Page 2)", "", _rows(15, 6)),  # no header row on page 2
    ])
    t = _tables(pdf)
    page2 = t[2].splitlines()
    assert page2[0] == "Table 7.2 WMM test register (continued from p. 1)"
    assert page2[1] == "| " + " | ".join(HEADER) + " |"
    assert "WMM lot 15" in t[2] and "WMM lot 0" not in t[2]
    assert t[1].splitlines()[0] == "Table 7.2 WMM test register"


def test_repeated_header_is_not_duplicated(tmp_path):
    pdf = tmp_path / "repeated.pdf"
    _make_table_pdf(pdf, [
        ("Register (Page 1)", "Table 3 Compaction log", [HEADER] + _rows(0, 15)),
        ("Register (Page 2)", "", [HEADER] + _rows(15, 4)),
    ])
    page2 = _tables(pdf)[2]
    assert page2.startswith("Table 3 Compaction log (continued from p. 1)")
    assert page2.count("| Chainage |") == 1


def test_new_table_with_its_own_header_is_not_a_continuation(tmp_path):
    pdf = tmp_path / "two_tables.pdf"
    other_header = ["Material", "Source", "Grade", "Approval"]
    _make_table_pdf(pdf, [
        ("Register (Page 1)", "Table 1 WMM tests", [HEADER] + _rows(0, 15)),
        ("Register (Page 2)", "Table 2 Approved sources",
         [other_header] + [[f"Aggregate {i}", f"Quarry {i}", f"G-{i}0", f"2024-0{i}-01"] for i in range(1, 5)]),
    ])
    page2 = _tables(pdf)[2]
    assert "continued" not in page2
    assert page2.splitlines()[0] == "Table 2 Approved sources"
    assert "| Chainage |" not in page2


def test_short_table_on_previous_page_is_not_continued(tmp_path):
    pdf = tmp_path / "short.pdf"
    _make_table_pdf(pdf, [
        ("Register (Page 1)", "Table 1 Short", [HEADER] + _rows(0, 3)),  # ends high on the page
        ("Register (Page 2)", "", _rows(3, 3)),
    ])
    page2 = _tables(pdf)[2]
    assert "continued" not in page2 and "| Chainage |" not in page2


def test_chain_of_three_pages_points_to_first_page(tmp_path):
    pdf = tmp_path / "three.pdf"
    _make_table_pdf(pdf, [
        ("Register (Page 1)", "Table 9 Long register", [HEADER] + _rows(0, 15)),
        ("Register (Page 2)", "", _rows(15, 16)),
        ("Register (Page 3)", "", _rows(31, 3)),
    ])
    t = _tables(pdf)
    assert t[3].startswith("Table 9 Long register (continued from p. 1)")
    assert t[3].splitlines()[1].startswith("| Chainage |")
