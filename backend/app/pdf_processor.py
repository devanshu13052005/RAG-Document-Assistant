import io
import json
import re
import shutil
from dataclasses import dataclass
from pathlib import Path
from typing import List, Optional, Tuple

import fitz  # PyMuPDF
from PIL import Image

from app.db import db_session, delete_doc_chunks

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


def _format_table_markdown(rows: List[List[Optional[str]]]) -> str:
    cleaned_rows = []
    for row in rows:
        cleaned = [re.sub(r"\s+", " ", (cell or "")).strip() for cell in row]
        if any(cleaned):
            cleaned_rows.append(cleaned)
    if not cleaned_rows:
        return ""

    col_count = max(len(r) for r in cleaned_rows)
    padded = [r + [""] * (col_count - len(r)) for r in cleaned_rows]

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


def extract_pdf_chunks(pdf_path: Path) -> Tuple[int, List[ExtractedChunk]]:
    """Extract text, intact tables, and OCR from image-only pages with page numbers."""
    doc = fitz.open(str(pdf_path))
    page_count = len(doc)
    all_chunks: List[ExtractedChunk] = []

    try:
        for page_idx in range(page_count):
            page = doc[page_idx]
            page_num = page_idx + 1
            chunk_idx = 0

            text_blocks = [
                (fitz.Rect(b[:4]), (b[4] or "").strip())
                for b in sorted(page.get_text("blocks"), key=lambda x: (round(x[1], 1), round(x[0], 1)))
                if b[6] == 0 and (b[4] or "").strip()
            ]

            # 1. Detect tables and keep each table intact in a single chunk (with nearby caption)
            table_boxes: List[fitz.Rect] = []
            try:
                tables = page.find_tables()
                for tbl in tables.tables:
                    rows = tbl.extract()
                    md_table = _format_table_markdown(rows)
                    if md_table and len(md_table) > 20:
                        tbl_rect = fitz.Rect(tbl.bbox)
                        table_boxes.append(tbl_rect)

                        # Grab immediate caption/heading line right above the table if present
                        captions = [
                            txt for r, txt in text_blocks
                            if (tbl_rect.y0 - 65) <= r.y1 <= (tbl_rect.y0 + 6)
                            and len(txt) < 160
                            and not _rect_overlaps_any(r, table_boxes)
                        ]
                        content = f"{captions[-1]}\n{md_table}" if captions else md_table

                        all_chunks.append(
                            ExtractedChunk(
                                page_number=page_num,
                                chunk_index=chunk_idx,
                                chunk_type="table",
                                clause_numbers=extract_clause_numbers(content),
                                content=content,
                            )
                        )
                        chunk_idx += 1
            except Exception:
                # Some malformed PDFs fail table detection; fall back to plain text
                pass

            # 2. Extract non-table text blocks
            non_table_lines = [
                txt for rect, txt in text_blocks
                if not (table_boxes and _rect_overlaps_any(rect, table_boxes))
            ]

            page_text = "\n\n".join(non_table_lines).strip()

            # 3. If page has almost no text and no tables, treat as scanned and run OCR
            if len(page_text) < 25 and not table_boxes:
                pix = page.get_pixmap(dpi=200)
                img = Image.open(io.BytesIO(pix.tobytes("png"))).convert("RGB")
                ocr_text = run_ocr_on_image(img)
                if ocr_text:
                    for part in chunk_prose(ocr_text):
                        all_chunks.append(
                            ExtractedChunk(
                                page_number=page_num,
                                chunk_index=chunk_idx,
                                chunk_type="ocr",
                                clause_numbers=extract_clause_numbers(part),
                                content=part,
                            )
                        )
                        chunk_idx += 1
                continue

            # 4. Chunk regular prose text
            for part in chunk_prose(page_text):
                all_chunks.append(
                    ExtractedChunk(
                        page_number=page_num,
                        chunk_index=chunk_idx,
                        chunk_type="text",
                        clause_numbers=extract_clause_numbers(part),
                        content=part,
                    )
                )
                chunk_idx += 1
    finally:
        doc.close()

    return page_count, all_chunks


def index_document_sync(doc_id: int, db_path: Optional[Path] = None) -> None:
    """Background worker that extracts chunks from a PDF and writes them to SQLite + FTS5."""
    with db_session(db_path) as conn:
        row = conn.execute("SELECT id, file_path FROM documents WHERE id = ?", (doc_id,)).fetchone()
        if not row:
            return
        file_path = Path(row["file_path"])
        conn.execute(
            "UPDATE documents SET status = 'processing', error_reason = NULL WHERE id = ?",
            (doc_id,),
        )

    try:
        if not file_path.exists():
            raise FileNotFoundError(f"PDF file not found: {file_path}")

        page_count, extracted = extract_pdf_chunks(file_path)
        if not extracted:
            raise ValueError("No readable text, tables, or OCR content found in PDF")

        with db_session(db_path) as conn:
            # Make sure no stale chunks remain for this doc
            delete_doc_chunks(conn, doc_id)

            for ch in extracted:
                cur = conn.execute(
                    """
                    INSERT INTO chunks (doc_id, page_number, chunk_index, chunk_type, clause_numbers, content)
                    VALUES (?, ?, ?, ?, ?, ?)
                    """,
                    (
                        doc_id,
                        ch.page_number,
                        ch.chunk_index,
                        ch.chunk_type,
                        json.dumps(ch.clause_numbers),
                        ch.content,
                    ),
                )
                chunk_id = cur.lastrowid
                conn.execute(
                    "INSERT INTO chunks_fts (chunk_id, doc_id, content) VALUES (?, ?, ?)",
                    (chunk_id, doc_id, ch.content),
                )

            conn.execute(
                "UPDATE documents SET status = 'ready', page_count = ?, error_reason = NULL WHERE id = ?",
                (page_count, doc_id),
            )
    except Exception as exc:
        with db_session(db_path) as conn:
            conn.execute(
                "UPDATE documents SET status = 'failed', error_reason = ? WHERE id = ?",
                (str(exc)[:500], doc_id),
            )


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
