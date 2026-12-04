"""Document structure: turn the lines of a PDF into a tree of numbered units.

Contracts and specifications are drafted as a hierarchy (Part > Clause 4 > Sub-Clause
4.12 > 4.12.3 > list items (a), (b)). We rebuild that tree so every chunk knows its
place, a clause is never cut in the middle by a size limit, and "clause 4.12" can be
answered with 4.12 and all its sub-clauses.

Signals, in order of trust:
  1. Numbering at the start of a paragraph: "Clause 4.12.3", "Sub-Clause 14.3", "4.12.3",
     "Section 300", MoRTH-style "305.2.1" (305 belongs to section 300), "PART II".
  2. Font: a short line in bold or a larger size than body text is a heading.
  3. Order: a number must make sense where it appears. 4.12.3 needs an increasing
     sequence under its parent; "2.5 mm" or a number that goes backwards is body text.

Running headers/footers (the same line in the page margin on most pages) and bare page
numbers are removed before parsing, so they never become clause text.
"""

import re
from collections import defaultdict
from dataclasses import dataclass, field
from statistics import median
from typing import Dict, List, Optional, Tuple

ROOT = 0

_SEP = r"[\s:.\-–—)]*"
_LABELLED = re.compile(
    r"^(sub-?clause|clause|article|section|para(?:graph)?|regulation|rule)\s+"
    r"([1-9]\d{0,3}(?:\.\d{1,3}){0,4})\b" + _SEP + r"(.*)$",
    re.IGNORECASE,
)
_DECIMAL = re.compile(r"^([1-9]\d{0,3}(?:\.\d{1,3}){1,4})\.?(?=\s|$)" + _SEP + r"(.*)$")
_TOPLEVEL = re.compile(r"^([1-9]\d{0,3})\.?\s+(\S.*)$")
_CONTAINER = re.compile(
    r"^(part|chapter|schedule|annex(?:ure)?|appendix)\s+([ivxlc]+|\d{1,3}|[a-z])\b" + _SEP + r"(.*)$",
    re.IGNORECASE,
)
_UNIT_AFTER = re.compile(
    r"^(%|percent|per\b|mm|cm|m\b|m2|m3|km|kg|kn|mt|t\b|hp|lux|deg|°|sqm|cum|days?\b|hrs?\b|hours?\b|"
    r"lakh|crore|rs\b|inr|to\b|x\b|nos?\b|metres?|meters?|times|and\b|or\b)",
    re.IGNORECASE,
)
_LIST_ITEM = re.compile(r"^\(?([a-z]{1,2}|[ivx]{1,5}|\d{1,2})\)\s+")
_PAGE_NUMBER = re.compile(r"^(page\s*)?#+(\s*(of|/)\s*#+)?$|^-\s*#+\s*-$", re.IGNORECASE)

MARGIN_BAND = 0.10        # top/bottom share of the page where running headers live
HEADING_MAX_CHARS = 100


@dataclass
class Line:
    page: int
    y0: float
    y1: float
    text: str
    size: float = 0.0
    bold: bool = False
    block: int = 0            # lines in the same block form one paragraph
    ocr: bool = False


@dataclass
class Node:
    ord: int
    parent: Optional[int]
    level: int
    kind: str                 # document | part | section | clause | sub-clause | article | paragraph ...
    number: Optional[str]
    heading: str
    start_page: int
    end_page: int
    children: List[int] = field(default_factory=list)

    @property
    def label(self) -> str:
        if self.kind in ("part", "chapter", "schedule", "annex", "annexure", "appendix"):
            return f"{self.kind.title()} {self.number or ''} {self.heading}".strip()
        return f"{self.number or ''} {self.heading}".strip()


@dataclass
class Paragraph:
    node: int
    page: int
    text: str
    ocr: bool


# --- running headers / footers ------------------------------------------------------

def _furniture_key(text: str) -> str:
    return re.sub(r"\d+", "#", text.casefold()).strip()


def remove_page_furniture(lines: List[Line], page_heights: Dict[int, float]) -> List[Line]:
    """Drop lines in the page margins that repeat on most pages, and bare page numbers."""
    page_count = len(page_heights)
    in_margin = {}
    pages_by_key = defaultdict(set)
    for i, ln in enumerate(lines):
        h = page_heights.get(ln.page) or 842.0
        margin = ln.y1 <= h * MARGIN_BAND or ln.y0 >= h * (1 - MARGIN_BAND)
        in_margin[i] = margin
        if margin and not ln.ocr:
            pages_by_key[_furniture_key(ln.text)].add(ln.page)
    repeated = {
        k for k, pages in pages_by_key.items()
        if page_count >= 2 and len(pages) >= 2 and len(pages) >= 0.5 * page_count
    }
    out = []
    for i, ln in enumerate(lines):
        key = _furniture_key(ln.text)
        if in_margin[i] and (key in repeated or _PAGE_NUMBER.match(key)):
            continue
        out.append(ln)
    return out


# --- heading detection --------------------------------------------------------------

def _num_tuple(number: str) -> Tuple[int, ...]:
    return tuple(int(x) for x in number.split("."))


def _split_heading(rest: str, heading_like: bool) -> str:
    """Heading text after the number: up to a colon, or the whole short line if styled."""
    rest = rest.strip()
    if ":" in rest[:HEADING_MAX_CHARS]:
        return rest.split(":", 1)[0].strip()
    if heading_like and len(rest) <= HEADING_MAX_CHARS:
        return rest.rstrip(".").strip()
    words = rest.split()
    # e.g. "4.12.3 Retention Money. The Employer shall ..." -> "Retention Money"
    m = re.match(r"^((?:[A-Z][\w()/&,'-]*\s?){1,8})\.\s", rest)
    if m and len(words) > 3:
        return m.group(1).strip()
    return ""


class StructureParser:
    def __init__(self, title: str = ""):
        self.nodes: List[Node] = [Node(ROOT, None, 0, "document", None, title, 1, 1)]
        self.by_number: Dict[Tuple[Optional[int], str], int] = {}   # (container, number) -> ord
        self.container: int = ROOT
        self.heading_ctx: Optional[int] = None   # last unnumbered heading in this container
        self.current: int = ROOT
        self.body_size: float = 0.0

    # The nearest existing ancestor for a number (parents may be missing in the PDF)
    def _parent_for(self, number: str) -> int:
        parts = number.split(".")
        for cut in range(len(parts) - 1, 0, -1):
            hit = self.by_number.get((self.container, ".".join(parts[:cut])))
            if hit is not None:
                return hit
        head = int(parts[0])
        if head >= 100:
            hundreds = str(head // 100 * 100)
            if hundreds != parts[0] or len(parts) > 1:
                hit = self.by_number.get((self.container, hundreds))
                if hit is not None and hundreds != number:
                    return hit
        # No numbered ancestor: group under the unnumbered heading above it, if any
        return self.heading_ctx if self.heading_ctx is not None else self.container

    def _accept(self, number: str, parent: int) -> bool:
        if (self.container, number) in self.by_number:
            return False
        siblings = [self.nodes[c] for c in self.nodes[parent].children if self.nodes[c].number]
        numbered = [s for s in siblings if s.number and s.number.replace(".", "").isdigit()]
        if numbered:
            last = _num_tuple(numbered[-1].number)
            new = _num_tuple(number)
            if len(new) == len(last) and new <= last:
                return False   # going backwards at the same depth: a reference, not a heading
        return True

    def _add(self, parent: int, kind: str, number: Optional[str], heading: str, page: int) -> int:
        node = Node(len(self.nodes), parent, self.nodes[parent].level + 1, kind, number, heading, page, page)
        self.nodes.append(node)
        self.nodes[parent].children.append(node.ord)
        if number:
            self.by_number[(self.container if kind not in _CONTAINER_KINDS else ROOT, number)] = node.ord
        return node.ord

    def classify(self, first: Line, block_lines: List[Line]) -> Optional[int]:
        """If this paragraph starts a structural unit, create its node and return its ord."""
        text = first.text.strip()
        styled = (first.bold or (self.body_size and first.size > self.body_size * 1.08)) and len(text) <= HEADING_MAX_CHARS
        alone = len(block_lines) == 1 and len(text) <= HEADING_MAX_CHARS

        m = _CONTAINER.match(text)
        if m and (styled or alone or text.isupper()):
            kind = m.group(1).lower()
            self.container = self._add(ROOT, kind, m.group(2).upper(), m.group(3).strip(), first.page)
            self.heading_ctx = None
            return self.container

        number = rest = kind = None
        m = _LABELLED.match(text)
        if m:
            kind, number, rest = m.group(1).lower().replace("subclause", "sub-clause"), m.group(2), m.group(3)
        else:
            m = _DECIMAL.match(text)
            if m:
                number, rest = m.group(1), m.group(2)
            else:
                m = _TOPLEVEL.match(text)
                if m and (styled or alone) and not _UNIT_AFTER.match(m.group(2)):
                    number, rest = m.group(1), m.group(2)
        if number is None:
            return self._maybe_heading(first, block_lines)
        if _UNIT_AFTER.match(rest or ""):
            return None
        if "." not in number and kind is None and 1900 <= int(number) <= 2100:
            return None  # a year ("2024 monsoon review"), not a clause

        parent = self._parent_for(number)
        if not self._accept(number, parent):
            return None
        if kind is None:
            depth = number.count(".") + 1
            n0 = int(number.split(".")[0])
            kind = "section" if depth == 1 and n0 >= 100 and n0 % 100 == 0 else ("clause" if depth == 1 else "sub-clause")
        if kind.startswith("para"):
            kind = "paragraph"
        heading = _split_heading(rest or "", styled or alone)
        return self._add(parent, kind, number, heading, first.page)

    def _maybe_heading(self, first: Line, block_lines: List[Line]) -> Optional[int]:
        """An unnumbered heading: clearly larger than body text, or bold and on its own line."""
        text = first.text.strip()
        if first.ocr or not self.body_size or len(text) > HEADING_MAX_CHARS or is_list_item(text):
            return None
        larger = first.size > self.body_size * 1.15
        if not (larger or (first.bold and len(block_lines) == 1)):
            return None
        node = self._add(self.container, "heading", None, text, first.page)
        self.heading_ctx = node
        return node

    # --- main entry ---

    @staticmethod
    def starts_unit(text: str) -> bool:
        """Cheap check used to split OCR text (no fonts) into paragraphs."""
        t = text.strip()
        if _CONTAINER.match(t) or _LABELLED.match(t):
            return True
        m = _DECIMAL.match(t)
        return bool(m and not _UNIT_AFTER.match(m.group(2) or ""))

    def set_body_size(self, lines: List[Line]) -> None:
        sizes = [ln.size for ln in lines if ln.size and not ln.ocr]
        self.body_size = median(sizes) if sizes else 0.0

    def parse(self, lines: List[Line]) -> Tuple[List[Node], List[Paragraph]]:
        self.set_body_size(lines)
        return self.parse_incremental(lines)

    def parse_incremental(self, lines: List[Line]) -> Tuple[List[Node], List[Paragraph]]:
        """Parse more lines, continuing the tree built so far (tables sit between runs)."""
        paragraphs: List[Paragraph] = []

        blocks: List[List[Line]] = []
        for ln in lines:
            if blocks and blocks[-1][-1].block == ln.block and blocks[-1][-1].page == ln.page:
                blocks[-1].append(ln)
            else:
                blocks.append([ln])

        for block in blocks:
            first = block[0]
            # A styled heading line inside a block also starts a unit (some PDFs merge blocks)
            segments: List[List[Line]] = [[]]
            for ln in block:
                if segments[-1] and (ln.bold and not segments[-1][-1].bold) and len(ln.text) <= HEADING_MAX_CHARS:
                    segments.append([])
                segments[-1].append(ln)
            for seg in segments:
                if not seg:
                    continue
                node = self.classify(seg[0], seg)
                if node is not None:
                    self.current = node
                target = self.nodes[self.current]
                for anc in self._ancestry(self.current):
                    self.nodes[anc].end_page = max(self.nodes[anc].end_page, seg[-1].page)
                paragraphs.append(Paragraph(target.ord, seg[0].page, "\n".join(l.text for l in seg), first.ocr))
        return self.nodes, paragraphs

    def _ancestry(self, ord_: int) -> List[int]:
        out = []
        while ord_ is not None:
            out.append(ord_)
            ord_ = self.nodes[ord_].parent
        return out


_CONTAINER_KINDS = {"part", "chapter", "schedule", "annex", "annexure", "appendix"}


def heading_path(nodes: List[Node], ord_: int) -> str:
    labels = []
    cur = nodes[ord_]
    while cur.parent is not None:
        labels.append(cur.label)
        cur = nodes[cur.parent]
    return " › ".join(reversed([l for l in labels if l]))


def node_numbers(nodes: List[Node], ord_: int) -> List[str]:
    """Numbers of the node and all its numbered ancestors, outermost first."""
    nums = []
    cur = nodes[ord_]
    while cur.parent is not None:
        if cur.number and cur.kind not in _CONTAINER_KINDS:
            nums.append(cur.number)
        cur = nodes[cur.parent]
    return list(reversed(nums))


def is_list_item(text: str) -> bool:
    return bool(_LIST_ITEM.match(text.strip()))
