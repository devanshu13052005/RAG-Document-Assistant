"""Structure tree and structure-aware chunks on the legal-style sample documents."""

from pathlib import Path

import pytest

from app.pdf_processor import extract_document
from app.seed_data import generate_legal_samples
from app.structure import Line, StructureParser, remove_page_furniture


@pytest.fixture(scope="module")
def legal(tmp_path_factory):
    specs = generate_legal_samples(tmp_path_factory.mktemp("legal"))
    return {s["title"]: extract_document(Path(s["path"]), title=s["title"]) for s in specs}


def _nodes(doc):
    return {n.number: n for n in doc.nodes if n.number}


def _chunks(doc, number):
    return [c for c in doc.chunks if c.node_number == number]


def test_fidic_tree_parents(legal):
    doc = legal["General Conditions of Contract"]
    nodes = {n.ord: n for n in doc.nodes}
    by_num = _nodes(doc)

    def parent_number(num):
        return nodes[by_num[num].parent_ord].number

    assert parent_number("14.3.2") == "14.3"
    assert parent_number("14.3") == "14"
    assert parent_number("14.6.1") == "14.6"
    assert nodes[by_num["14"].parent_ord].kind == "part" and nodes[by_num["14"].parent_ord].number == "I"
    assert by_num["14.3"].heading == "Application for Interim Payment Certificates"
    assert by_num["17.2.1"].heading == "Loss or damage"


def test_numbering_restarts_in_a_new_part(legal):
    doc = legal["General Conditions of Contract"]
    nodes = {n.ord: n for n in doc.nodes}
    one = next(n for n in doc.nodes if n.number == "1")
    assert nodes[one.parent_ord].number == "II"
    assert [n.number for n in doc.nodes if n.parent_ord == one.ord] == ["1.1", "1.2", "1.3"]


def test_heading_path_on_every_clause_chunk(legal):
    doc = legal["General Conditions of Contract"]
    c = _chunks(doc, "14.3.2")[0]
    assert c.heading_path == (
        "Part I GENERAL PROVISIONS › 14 Contract Price and Payment › "
        "14.3 Application for Interim Payment Certificates › 14.3.2 Supporting documents"
    )
    assert c.node_numbers == ["14", "14.3", "14.3.2"]


def test_list_items_stay_inside_their_clause(legal):
    doc = legal["General Conditions of Contract"]
    chunks = _chunks(doc, "14.3.2")
    assert len(chunks) == 1
    for item in ("(a) the monthly progress report", "(c) laboratory test results", "(e) a statement of materials"):
        assert item in chunks[0].content
    assert not any("(b) measurement sheets" in c.content for c in doc.chunks if c.node_number != "14.3.2")


def test_each_clause_is_its_own_chunk(legal):
    doc = legal["General Conditions of Contract"]
    for num in ("14.3.1", "14.3.3", "17.2.2"):
        (chunk,) = _chunks(doc, num)
        assert chunk.content.startswith(num)
    assert not any("14.3.1 Timing" in c.content and "14.3.3 Deductions" in c.content for c in doc.chunks)


def test_clause_split_at_page_break_keeps_parts_and_pages(legal):
    doc = legal["General Conditions of Contract"]
    parts = _chunks(doc, "14.6.1")
    assert [(c.part_no, c.part_count) for c in parts] == [(i, len(parts)) for i in range(1, len(parts) + 1)]
    assert {c.page_number for c in parts} == {2, 3}
    assert parts[-1].page_number == 3 and "financing charges" in parts[-1].content
    assert all(len(c.content) <= 1200 for c in parts)


def test_running_header_and_page_numbers_removed(legal):
    for doc in legal.values():
        for c in doc.chunks:
            assert "Page 1 of" not in c.content and "Page 2 of" not in c.content
            assert "General Conditions of Contract\n" not in c.content.split("|")[0][-40:]
            assert "NH-48 Widening Project, Package II" not in c.content
            assert "(MoRTH, adapted)" not in c.content


def test_measurement_at_line_start_is_not_a_clause(legal):
    doc = legal["General Conditions of Contract"]
    assert "2.5" not in _nodes(doc)
    walkway = next(c for c in doc.chunks if "2.5 m wide inspection walkways" in c.content)
    assert walkway.node_number == "17.2.2"


def test_morth_sections_nest_under_hundreds(legal):
    doc = legal["Specification Section 300 - Earthwork"]
    nodes = {n.ord: n for n in doc.nodes}
    by_num = _nodes(doc)
    assert nodes[by_num["301"].parent_ord].number == "300"
    assert nodes[by_num["309"].parent_ord].number == "300"
    assert nodes[by_num["301.3.2"].parent_ord].number == "301.3"
    assert by_num["300"].kind == "section"


def test_table_belongs_to_the_clause_it_follows(legal):
    doc = legal["Specification Section 300 - Earthwork"]
    table = next(c for c in doc.chunks if c.chunk_type == "table")
    assert table.content.startswith("Table 300-4 Minimum Dimensions of Side Drains")
    assert table.node_number == "309.3.2"
    assert "| Lined trapezoidal | 450 mm | 500 mm | 1 in 1 |" in table.content


def _lines(*texts, bold=()):
    return [Line(1, 100 + i * 20, 110 + i * 20, t, 10.0, i in bold, i) for i, t in enumerate(texts)]


def test_numbers_that_go_backwards_are_references_not_headings():
    nodes, paras = StructureParser().parse(_lines(
        "4.2 Access: The Contractor shall provide access.",
        "4.3 Security: The Contractor shall keep the Site secure.",
        "4.1 applies to all access routes listed above.",
    ))
    assert [n.number for n in nodes if n.number] == ["4.2", "4.3"]
    assert paras[-1].node == next(n.ord for n in nodes if n.number == "4.3")


def test_years_and_units_are_not_clauses():
    nodes, _ = StructureParser().parse(_lines(
        "2024 Monsoon Review", "300 mm thick layers shall be compacted.", "12.5 percent of the bid price.",
        bold=(0,),
    ))
    assert not any(n.number for n in nodes)


def test_unnumbered_document_falls_back_to_paragraph_chunks(tmp_path, make_pdf):
    pdf = make_pdf("minutes", ["Attendees discussed the haul road. Dust control by water sprinkling twice daily."])
    doc = extract_document(pdf)
    assert all(c.node_number is None and c.part_count == 1 for c in doc.chunks)


def test_page_furniture_needs_repetition():
    lines = [Line(p, 20, 30, f"Project X | Page {p} of 3") for p in (1, 2, 3)]
    lines += [Line(1, 20, 30, "Unique heading on page one")]
    kept = remove_page_furniture(lines, {1: 842, 2: 842, 3: 842})
    assert [l.text for l in kept] == ["Unique heading on page one"]
