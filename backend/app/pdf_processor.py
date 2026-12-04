import io
import json
import re
import shutil
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Dict, List, Optional, Tuple

import fitz  # PyMuPDF
from PIL import Image

from app.structure import Line, Paragraph, ROOT, StructureParser, heading_path, is_list_item, node_numbers, remove_page_furniture

# In documents a clause number starts a line ("13.3 Variation") or follows "Clause"/"Cl."/"Para".
# This skips ratios and measurements like 0.45, 2.5%, or 2.5 mm.
DOC_CLAUSE_PATTERN = re.compile(
    r"(?:\b(?:clause|sub-clause|cl\.?|para|paragraph|section|art\.?|article)\s*(?:no\.?\s*)?|^[ \t]*)"
    r"([1-9]\d{0,3}(?:\.\d{1,3}){1,3})\b"
    r"(?!\s*(?:%|percent|mm|cm|m\b|km|kg|kn|mt|hp|lux|deg|sqm|cum|days|hrs|hours|lakh|crore|rs|inr|to\b))",
    re.IGNORECASE | re.MULTILINE,
)
# In questions people just type the number, so be loose there
QUERY_CLAUSE_PATTERN = re.compile(r"\b([1-9]\d{0,3}(?:\.\d{1,3}){1,3})\b(?!\s*%)")

_rapid_ocr_engine = None


@dataclass
class ExtractedChunk:
    page_number: int
    chunk_index: int
    chunk_type: str  # "text" | "table" | "ocr"
    clause_numbers: List[str]
    content: str
    node_ord: int = 0                      # structural unit this chunk belongs to (0 = document root)
    node_number: Optional[str] = None      # e.g. "4.12.3"
    node_numbers: List[str] = field(default_factory=list)  # the unit and its numbered ancestors
    heading_path: str = ""                 # "4 The Contractor › 4.12 Retention Money › 4.12.3"
    part_no: int = 1                       # parts of one unit (split at page breaks / size)
    part_count: int = 1


def _unique(matches) -> List[str]:
    return list(dict.fromkeys(m.group(1) for m in matches))


def extract_clause_numbers(text: str) -> List[str]:
    """Clause numbers that appear in a document chunk."""
    return _unique(DOC_CLAUSE_PATTERN.finditer(text))


def extract_query_clauses(text: str) -> List[str]:
    """Clause numbers the user typed in a question."""
    return _unique(QUERY_CLAUSE_PATTERN.finditer(text))


def _get_rapid_ocr():
    global _rapid_ocr_engine
    if _rapid_ocr_engine is None:
        try:
            from rapidocr import RapidOCR
        except ImportError:
            from rapidocr_onnxruntime import RapidOCR

        _rapid_ocr_engine = RapidOCR()
    return _rapid_ocr_engine


def run_ocr_on_image(img: Image.Image) -> str:
    """Use Tesseract when installed (e.g. in Docker), else fall back to RapidOCR."""
    if shutil.which("tesseract"):
        import pytesseract

        return pytesseract.image_to_string(img).strip()

    import numpy as np

    engine = _get_rapid_ocr()
    output = engine(np.array(img))
    if not output:
        return ""
    # rapidocr v2+ returns an object with .txts attribute
    if hasattr(output, "txts") and output.txts:
        return "\n".join(str(t) for t in output.txts if t).strip()
    # rapidocr_onnxruntime returns (result_list, elapse)
    result = output[0] if isinstance(output, tuple) else output
    if not result:
        return ""
    lines = [item[1] for item in result if len(item) >= 2 and item[1]]
    return "\n".join(lines).strip()


def _clean_table_rows(rows: List[List[Optional[str]]]) -> List[List[str]]:
    """Normalise cell whitespace, drop empty rows, pad to a rectangle."""
    cleaned_rows = []
    for row in rows:
        cleaned = [re.sub(r"\s+", " ", (cell or "")).strip() for cell in row]
        if any(cleaned):
            cleaned_rows.append(cleaned)
    if not cleaned_rows:
        return []
    col_count = max(len(r) for r in cleaned_rows)
    return [r + [""] * (col_count - len(r)) for r in cleaned_rows]


def _format_table_markdown(rows: List[List[Optional[str]]]) -> str:
    padded = _clean_table_rows(rows)
    if not padded:
        return ""
    col_count = len(padded[0])

    header = "| " + " | ".join(padded[0]) + " |"
    sep = "| " + " | ".join(["---"] * col_count) + " |"
    body = ["| " + " | ".join(r) + " |" for r in padded[1:]]
    return "\n".join([header, sep, *body])


def _rect_overlaps_any(rect: fitz.Rect, boxes: List[fitz.Rect]) -> bool:
    for box in boxes:
        inter = rect & box
        if not inter.is_empty and inter.get_area() > 0.3 * max(rect.get_area(), 1.0):
            return True
    return False


def chunk_prose(text: str, max_chars: int = 750, overlap: int = 120) -> List[str]:
    """Split prose on paragraph/clause boundaries while keeping chunks reasonably sized."""
    text = re.sub(r"\n{3,}", "\n\n", text).strip()
    if not text:
        return []
    if len(text) <= max_chars:
        return [text]

    # Prefer splitting before new numbered clauses or blank lines
    paragraphs = re.split(r"\n\s*\n|(?=\n(?:Clause\s+)?[1-9]\d{0,3}\.\d{1,3})", text)
    paragraphs = [p.strip() for p in paragraphs if p.strip()]

    chunks: List[str] = []
    current = ""

    for para in paragraphs:
        if len(para) > max_chars:
            if current:
                chunks.append(current.strip())
                current = ""
            # Split long paragraph by sentences
            sentences = re.split(r"(?<=[.!?])\s+", para)
            buf = ""
            for sent in sentences:
                if len(buf) + len(sent) + 1 <= max_chars:
                    buf = (buf + " " + sent).strip()
                else:
                    if buf:
                        chunks.append(buf)
                    buf = sent
            if buf:
                current = buf
        elif len(current) + len(para) + 2 <= max_chars:
            current = (current + "\n\n" + para).strip()
        else:
            if current:
                chunks.append(current.strip())
            tail = current[-overlap:].strip() if overlap and current else ""
            current = (tail + "\n\n" + para).strip() if tail and len(tail) + len(para) < max_chars else para

    if current:
        chunks.append(current.strip())

    return chunks


# --- tables that continue across pages -----------------------------------------------
# A table that runs onto the next page often has no header row there. Without the column
# names, the page-2 chunk is a bag of numbers: it retrieves badly and cannot be answered
# from "the right row and column". We detect the continuation and copy the header (and
# caption) from the previous page. The chunk still belongs to, and cites, its own page.

CONTINUATION_PREV_BOTTOM = 0.60   # previous table must end in the lower 40% of its page
CONTINUATION_TOP = 0.35           # continuation must start in the top 35% of the page
CONTINUATION_MAX_TEXT_ABOVE = 200  # only page furniture (running heading) may sit above it
_DIGIT_RE = re.compile(r"\d")


def _norm_row(row: List[str]) -> List[str]:
    return [c.casefold().strip() for c in row]


def _looks_like_header(row: List[str], data_rows: List[List[str]]) -> bool:
    """A header row has no numbers while the data rows do. If the data rows have no numbers
    either, we cannot tell, and treat the row as data (prefer adding column names)."""
    if any(_DIGIT_RE.search(c) for c in row):
        return False
    return any(_DIGIT_RE.search(c) for r in data_rows for c in r)


def _continuation_of(prev: Optional[dict], rows: List[List[str]], rect, page_rect, text_above: str) -> Optional[dict]:
    """Return the previous page's table if `rows` (the first table on this page) continues it."""
    if not prev or not rows:
        return None
    if len(rows[0]) != prev["cols"]:
        return None
    if rect.y0 > page_rect.height * CONTINUATION_TOP or len(text_above) > CONTINUATION_MAX_TEXT_ABOVE:
        return None
    if _norm_row(rows[0]) == _norm_row(prev["header"]):
        return prev  # header repeated on this page
    if _looks_like_header(rows[0], rows[1:] + prev["data"]):
        return None  # a new table with its own header
    return prev


@dataclass
class ExtractedNode:
    ord: int
    parent_ord: Optional[int]
    level: int
    kind: str
    number: Optional[str]
    heading: str
    path: str
    start_page: int
    end_page: int


@dataclass
class ExtractedDocument:
    page_count: int
    chunks: List[ExtractedChunk]
    nodes: List[ExtractedNode]


LEAF_MAX_CHARS = 1200      # a numbered unit longer than this is split at paragraph / list-item boundaries
UNSTRUCTURED_MAX_CHARS = 750


def _page_lines(page, page_num: int, skip_boxes: List[fitz.Rect], block_base: int) -> List[Line]:
    lines = []
    data = page.get_text("dict")
    for b_i, block in enumerate(data.get("blocks", [])):
        if block.get("type") != 0:
            continue
        for ln in block.get("lines", []):
            spans = [s for s in ln.get("spans", []) if s.get("text", "").strip()]
            if not spans:
                continue
            rect = fitz.Rect(ln["bbox"])
            if skip_boxes and _rect_overlaps_any(rect, skip_boxes):
                continue
            text = "".join(s["text"] for s in ln["spans"]).strip()
            chars = sum(len(s["text"]) for s in spans) or 1
            bold_chars = sum(len(s["text"]) for s in spans if (s.get("flags", 0) & 16) or "bold" in s.get("font", "").lower())
            size = max(s.get("size", 0) for s in spans)
            lines.append(Line(page_num, rect.y0, rect.y1, text, size, bold_chars / chars > 0.6, block_base + b_i))
    lines.sort(key=lambda l: (round(l.y0, 1), l.block))
    return lines


_CAPTION_RE = re.compile(r"^(table|tab\.|schedule of)\s", re.IGNORECASE)


def _is_caption(text: str) -> bool:
    """A table caption: "Table 300-4 ...", or a short line that is not a numbered clause."""
    text = text.strip()
    if len(text) >= 160:
        return False
    if _CAPTION_RE.match(text):
        return True
    return len(text) < 90 and not StructureParser.starts_unit(text)


def extract_document(
    pdf_path: Path, on_page: Optional[Callable[[int, int, bool], None]] = None, title: str = ""
) -> ExtractedDocument:
    """Text with fonts, intact tables (headers carried across pages), OCR for image-only
    pages, then a structure tree and structure-aware chunks.

    Chunks: one per numbered unit's own text (its lead-in before sub-units), split at page
    breaks (part_no / part_count) and, if longer than LEAF_MAX_CHARS, at paragraph or
    list-item boundaries. Tables are their own chunks inside the unit they appear in.
    Documents without numbering fall back to paragraph chunks per page.
    """
    doc = fitz.open(str(pdf_path))
    page_count = len(doc)
    items: List[tuple] = []        # (page, y, kind, payload): kind "line" | "table"
    page_heights: Dict[int, float] = {}
    prev_page_table: Optional[dict] = None
    block_base = 0

    try:
        for page_idx in range(page_count):
            if on_page and page_idx:
                on_page(page_idx, page_count, False)
            page = doc[page_idx]
            page_num = page_idx + 1
            page_heights[page_num] = page.rect.height

            text_blocks = [
                (fitz.Rect(b[:4]), (b[4] or "").strip())
                for b in sorted(page.get_text("blocks"), key=lambda x: (round(x[1], 1), round(x[0], 1)))
                if b[6] == 0 and (b[4] or "").strip()
            ]

            table_boxes: List[fitz.Rect] = []
            last_table: Optional[dict] = None
            try:
                tables = sorted(page.find_tables().tables, key=lambda t: t.bbox[1])
                for tbl in tables:
                    rows = _clean_table_rows(tbl.extract())
                    if not rows:
                        continue
                    tbl_rect = fitz.Rect(tbl.bbox)
                    captions = [
                        txt for r, txt in text_blocks
                        if (tbl_rect.y0 - 65) <= r.y1 <= (tbl_rect.y0 + 6)
                        and _is_caption(txt)
                        and not _rect_overlaps_any(r, table_boxes)
                    ]
                    caption = captions[-1] if captions else ""
                    origin = None
                    if not table_boxes:
                        text_above = " ".join(t for r, t in text_blocks if r.y1 <= tbl_rect.y0 + 1)
                        origin = _continuation_of(prev_page_table, rows, tbl_rect, page.rect, text_above)
                    if origin:
                        if _norm_row(rows[0]) != _norm_row(origin["header"]):
                            rows = [origin["header"]] + rows
                        caption = f"{origin['caption'] or 'Table'} (continued from p. {origin['page']})"
                    md_table = _format_table_markdown(rows)
                    if not md_table or len(md_table) <= 20:
                        continue
                    table_boxes.append(tbl_rect)
                    content = f"{caption}\n{md_table}" if caption else md_table
                    items.append((page_num, tbl_rect.y0, "table", content))
                    last_table = {
                        "cols": len(rows[0]), "header": rows[0], "data": rows[1:6],
                        "caption": origin["caption"] if origin else caption,
                        "page": origin["page"] if origin else page_num,
                        "ends_low": tbl_rect.y1 >= page.rect.height * CONTINUATION_PREV_BOTTOM,
                    }
            except Exception:
                pass  # malformed PDFs can fail table detection; fall back to text
            prev_page_table = last_table if last_table and last_table["ends_low"] else None

            # The caption is part of the table chunk; don't repeat it as prose
            caption_boxes = [
                r for r, txt in text_blocks
                for box in table_boxes
                if (box.y0 - 65) <= r.y1 <= (box.y0 + 6) and _is_caption(txt)
            ]
            lines = _page_lines(page, page_num, table_boxes + caption_boxes, block_base)
            block_base += 10_000

            if sum(len(l.text) for l in lines) < 25 and not table_boxes:
                pix = page.get_pixmap(dpi=200)
                img = Image.open(io.BytesIO(pix.tobytes("png"))).convert("RGB")
                ocr_text = run_ocr_on_image(img)
                lines = []
                block = block_base
                for i, raw in enumerate(ocr_text.splitlines()):
                    raw = raw.strip()
                    if not raw:
                        block += 1
                        continue
                    # OCR lines carry no font or block info: a line that starts a numbered
                    # unit or list item starts a new paragraph
                    if lines and (StructureParser.starts_unit(raw) or is_list_item(raw)):
                        block += 1
                    lines.append(Line(page_num, float(i), float(i), raw, 0.0, False, block, ocr=True))
                block_base += 10_000
            for ln in lines:
                items.append((page_num, ln.y0, "line", ln))
        if on_page:
            on_page(page_count, page_count, False)
    finally:
        doc.close()

    # Page furniture removal works on lines only; tables keep their positions
    all_lines = [p for _, _, k, p in items if k == "line"]
    kept = {id(l) for l in remove_page_furniture(all_lines, page_heights)}
    items = [it for it in items if it[2] == "table" or id(it[3]) in kept]
    items.sort(key=lambda it: (it[0], it[1]))
    return _build_chunks(page_count, items, title)


def _build_chunks(page_count: int, items: List[tuple], title: str) -> ExtractedDocument:
    parser = StructureParser(title)
    parser.set_body_size([p for _, _, k, p in items if k == "line"])
    # Parse lines, keeping tables at their place in reading order
    sequence: List[tuple] = []   # ("para", Paragraph) | ("table", page, content, node_ord)
    run: List[Line] = []

    def flush():
        if run:
            _, paras = parser.parse_incremental(list(run))
            sequence.extend(("para", p) for p in paras)
            run.clear()

    for page, _y, kind, payload in items:
        if kind == "line":
            run.append(payload)
        else:
            flush()
            sequence.append(("table", page, payload, parser.current))
    flush()
    nodes = parser.nodes
    structured = any(n.number for n in nodes)

    chunks: List[ExtractedChunk] = []
    pending: List[Paragraph] = []

    def emit_text():
        if not pending:
            return
        node = pending[0].node
        page = pending[0].page
        text = "\n\n".join(p.text for p in pending).strip()
        ctype = "ocr" if any(p.ocr for p in pending) else "text"
        pending.clear()
        if not text:
            return
        n = nodes[node]
        if n.kind == "heading" and text == n.heading and n.children:
            return  # a bare heading: its words live on in the heading path of its children
        unit = structured and node != ROOT
        parts = chunk_prose(text, max_chars=LEAF_MAX_CHARS if unit else UNSTRUCTURED_MAX_CHARS,
                            overlap=0 if unit else 120)
        for part in parts:
            chunks.append(_make_chunk(nodes, node, page, ctype, part))

    for entry in sequence:
        if entry[0] == "para":
            para: Paragraph = entry[1]
            if pending and (pending[0].node != para.node or pending[0].page != para.page):
                emit_text()
            pending.append(para)
        else:
            emit_text()
            _, page, content, node = entry
            chunks.append(_make_chunk(nodes, node, page, "table", content))
    emit_text()

    # Number chunks in reading order and count the parts of each unit
    per_node: Dict[int, List[ExtractedChunk]] = {}
    for i, ch in enumerate(chunks):
        ch.chunk_index = i
        # Parts only make sense for a structural unit; unstructured text is independent chunks
        if ch.chunk_type != "table" and ch.node_ord != ROOT and (ch.node_number or nodes[ch.node_ord].kind == "heading"):
            per_node.setdefault(ch.node_ord, []).append(ch)
    for group in per_node.values():
        for n, ch in enumerate(group, 1):
            ch.part_no, ch.part_count = n, len(group)

    ext_nodes = [
        ExtractedNode(n.ord, n.parent, n.level, n.kind, n.number, n.heading,
                      heading_path(nodes, n.ord), n.start_page, n.end_page)
        for n in nodes
    ]
    return ExtractedDocument(page_count, chunks, ext_nodes)


def _make_chunk(nodes, node_ord: int, page: int, ctype: str, content: str) -> ExtractedChunk:
    nums = node_numbers(nodes, node_ord)
    own = nodes[node_ord].number if nodes[node_ord].kind not in ("part", "chapter", "schedule", "annex", "annexure", "appendix") else None
    clause_numbers = list(dict.fromkeys(([own] if own else []) + extract_clause_numbers(content)))
    return ExtractedChunk(
        page_number=page, chunk_index=0, chunk_type=ctype, clause_numbers=clause_numbers, content=content,
        node_ord=node_ord, node_number=own, node_numbers=nums, heading_path=heading_path(nodes, node_ord),
    )


def extract_pdf_chunks(
    pdf_path: Path, on_page: Optional[Callable[[int, int, bool], None]] = None
) -> Tuple[int, List[ExtractedChunk]]:
    doc = extract_document(pdf_path, on_page)
    return doc.page_count, doc.chunks


def render_highlighted_page(pdf_path: Path, page_number: int, highlight_text: str = "") -> bytes:
    """Render a PDF page as PNG with matching passage lines highlighted in yellow."""
    doc = fitz.open(str(pdf_path))
    try:
        idx = max(0, min(page_number - 1, len(doc) - 1))
        page = doc[idx]

        if highlight_text:
            # Break passage into searchable lines/phrases, skipping markdown table dividers
            raw_lines = [
                ln.strip().strip("|").strip()
                for ln in highlight_text.splitlines()
                if ln.strip() and not set(ln.strip()) <= {"|", "-", " "}
            ]
            phrases = []
            for ln in raw_lines:
                # Split table cells or long lines into clean searchable phrases
                parts = [p.strip() for p in re.split(r"\s*\|\s*", ln) if len(p.strip()) >= 8]
                if parts:
                    phrases.extend(parts)
                elif len(ln) >= 6:
                    phrases.append(ln[:80])

            highlighted_any = False
            for phrase in phrases[:12]:
                rects = page.search_for(phrase)
                if not rects and len(phrase) > 35:
                    rects = page.search_for(phrase[:35])
                for r in rects:
                    annot = page.add_highlight_annot(r)
                    annot.set_colors(stroke=(1.0, 0.92, 0.25))
                    annot.update()
                    highlighted_any = True

            # Fallback: try matching 4-word windows if exact line match missed
            if not highlighted_any:
                words = [w for w in re.findall(r"[A-Za-z0-9./-]+", highlight_text) if len(w) > 2]
                for i in range(0, min(len(words), 24), 4):
                    snippet = " ".join(words[i : i + 4])
                    if len(snippet) < 8:
                        continue
                    for r in page.search_for(snippet):
                        annot = page.add_highlight_annot(r)
                        annot.set_colors(stroke=(1.0, 0.92, 0.25))
                        annot.update()

        pix = page.get_pixmap(dpi=165)
        return pix.tobytes("png")
    finally:
        doc.close()
