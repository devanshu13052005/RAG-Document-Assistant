"""Generated sample road-project PDFs (and the docs/manifest.json loader).

Both return document specs; app/seed.py turns them into documents through the normal
upload pipeline.
"""

import io
import json
from pathlib import Path
from typing import List, Tuple

import fitz  # PyMuPDF
from PIL import Image, ImageDraw, ImageFont



def load_manifest(docs_dir: Path) -> List[dict]:
    """Document specs for real PDFs listed in docs/manifest.json. Circulars name the
    document they amend by title."""
    entries = json.loads((docs_dir / "manifest.json").read_text(encoding="utf-8"))
    specs = []
    for e in entries:
        src = docs_dir / e["file"]
        if not src.exists():
            print(f"[manifest] skipping missing file: {src}")
            continue
        specs.append({
            "title": e["title"],
            "doc_type": e["doc_type"],
            "path": src,
            "date_of_issue": e["date_of_issue"],
            "effective_date": e.get("effective_date", e["date_of_issue"]),
            "package": e.get("package", "all"),
            "amends": e.get("amends"),
            "amends_clause": e.get("amends_clause"),
        })
    return specs


def _make_text_pdf(dest: Path, pages: List[Tuple[str, List[str]]]) -> None:
    """Create a clean multi-page text PDF using PyMuPDF."""
    doc = fitz.open()
    for heading, paragraphs in pages:
        page = doc.new_page(width=595, height=842)
        y = 52
        page.insert_text((50, y), heading, fontsize=14, fontname="helv", color=(0.1, 0.15, 0.35))
        y += 28
        for para in paragraphs:
            rect = fitz.Rect(50, y, 545, 790)
            rc = page.insert_textbox(rect, para, fontsize=10.5, fontname="helv", align=0)
            # Estimate height used
            lines = max(2, len(para) // 82 + para.count("\n") + 1)
            y += lines * 15 + 14
            if rc < 0 or y > 760:
                break
    doc.save(str(dest))
    doc.close()


def _make_table_pdf(dest: Path, pages: List[Tuple[str, str, List[List[str]]]]) -> None:
    """Create a PDF with real bordered tables so PyMuPDF find_tables() detects them cleanly."""
    doc = fitz.open()
    for heading, subtitle, rows in pages:
        page = doc.new_page(width=595, height=842)
        page.insert_text((45, 50), heading, fontsize=14, fontname="helv", color=(0.1, 0.15, 0.35))
        page.insert_text((45, 72), subtitle, fontsize=10, fontname="helv", color=(0.3, 0.3, 0.3))

        top = 95
        left = 45
        table_w = 505
        cols = len(rows[0])
        col_w = table_w / cols
        row_h = 38

        for r_idx, row in enumerate(rows):
            y0 = top + r_idx * row_h
            y1 = y0 + row_h
            for c_idx, cell in enumerate(row):
                x0 = left + c_idx * col_w
                x1 = x0 + col_w
                cell_rect = fitz.Rect(x0, y0, x1, y1)
                if r_idx == 0:
                    page.draw_rect(cell_rect, color=(0.2, 0.2, 0.2), fill=(0.88, 0.91, 0.96), width=0.8)
                else:
                    page.draw_rect(cell_rect, color=(0.35, 0.35, 0.35), width=0.6)
                text_rect = fitz.Rect(x0 + 5, y0 + 5, x1 - 5, y1 - 4)
                page.insert_textbox(text_rect, cell, fontsize=9, fontname="helv")

    doc.save(str(dest))
    doc.close()


def _make_scanned_image_pdf(dest: Path, page_texts: List[List[str]]) -> None:
    """Create an image-only PDF with NO text layer so OCR must extract its content."""
    doc = fitz.open()
    try:
        font_title = ImageFont.truetype("arial.ttf", 34)
        font_body = ImageFont.truetype("arial.ttf", 26)
    except Exception:
        font_title = ImageFont.load_default()
        font_body = ImageFont.load_default()

    for lines in page_texts:
        img = Image.new("RGB", (1240, 1754), color=(252, 252, 248))
        draw = ImageDraw.Draw(img)
        y = 100
        for idx, line in enumerate(lines):
            fnt = font_title if idx == 0 else font_body
            draw.text((90, y), line, fill=(20, 20, 20), font=fnt)
            y += 65 if idx == 0 else 48

        buf = io.BytesIO()
        img.save(buf, format="PNG")
        page = doc.new_page(width=595, height=842)
        page.insert_image(page.rect, stream=buf.getvalue())

    doc.save(str(dest))
    doc.close()


def _make_structured_pdf(dest: Path, running_header: str, pages: List[List[Tuple[str, object]]]) -> None:
    """A legal-style PDF: running header and "Page n of N" footer on every page, bold
    headings, numbered clauses, indented list items and bordered tables.

    Each page is a list of (style, content): "title" | "h1" | "h2" | "p" | "li" take text;
    "table" takes (caption, rows). Text that should continue a clause across a page break
    is simply the first "p" on the next page.
    """
    styles = {
        "title": ("hebo", 15, 50, 10),
        "h1": ("hebo", 12.5, 50, 8),
        "h2": ("hebo", 11.5, 50, 6),
        "p": ("helv", 10.5, 50, 7),
        "li": ("helv", 10.5, 72, 4),
    }
    doc = fitz.open()
    total = len(pages)
    for n, items in enumerate(pages, 1):
        page = doc.new_page(width=595, height=842)
        page.insert_text((50, 34), running_header, fontsize=8, fontname="helv", color=(0.4, 0.4, 0.4))
        page.insert_text((265, 820), f"Page {n} of {total}", fontsize=8, fontname="helv", color=(0.4, 0.4, 0.4))
        y = 62
        for style, content in items:
            if style == "table":
                caption, rows = content
                spare = page.insert_textbox(fitz.Rect(50, y, 545, y + 24), caption, fontsize=10, fontname="hebo")
                if spare < 0:
                    raise ValueError(f"caption does not fit: {caption}")
                y += 24
                cols = len(rows[0])
                col_w, row_h = 495 / cols, 30
                for r_i, row in enumerate(rows):
                    for c_i, cell in enumerate(row):
                        rect = fitz.Rect(50 + c_i * col_w, y, 50 + (c_i + 1) * col_w, y + row_h)
                        page.draw_rect(rect, color=(0.3, 0.3, 0.3), width=0.6,
                                       fill=(0.9, 0.92, 0.96) if r_i == 0 else None)
                        page.insert_textbox(fitz.Rect(rect.x0 + 4, rect.y0 + 4, rect.x1 - 4, rect.y1 - 2),
                                            cell, fontsize=8.5, fontname="hebo" if r_i == 0 else "helv")
                    y += row_h
                y += 12
                continue
            font, size, x, gap = styles[style]
            box = fitz.Rect(x, y, 545, 800)
            spare = page.insert_textbox(box, str(content), fontsize=size, fontname=font)
            if spare < 0:
                raise ValueError(f"text does not fit on page {n}: {str(content)[:40]}")
            y = box.y1 - spare + gap
    doc.save(str(dest))
    doc.close()


def generate_legal_samples(seed_dir: Path) -> List[dict]:
    """Two documents drafted like real contract and specification documents, for testing
    the structure parser: a FIDIC-style General Conditions of Contract (Parts, Clauses,
    Sub-Clauses, list items, a sub-clause that runs across a page break, numbering that
    restarts in Part II) and a MoRTH-style specification section (Section 300 > 301 >
    301.3 > 301.3.1, with a table)."""
    seed_dir.mkdir(parents=True, exist_ok=True)
    gcc = seed_dir / "general_conditions_of_contract.pdf"
    withholding = (
        "14.6.1 Withholding: An Interim Payment Certificate shall not be withheld for any reason other than "
        "the following. If any thing supplied or work done by the Contractor is not in accordance with the "
        "Contract, the cost of rectification or replacement may be withheld until rectification or replacement "
        "has been completed. If the Contractor was or is failing to perform any work or obligation in accordance "
        "with the Contract, and had been so notified by the Engineer, the value of this work or obligation may be "
        "withheld until the work or obligation has been performed."
    )
    filler = (
        "The Engineer may in any Payment Certificate make any correction or modification that should properly be "
        "made to any previous Payment Certificate. A Payment Certificate shall not be deemed to indicate the "
        "Engineer's acceptance, approval, consent or satisfaction with the work done."
    )
    _make_structured_pdf(gcc, "NH-48 Widening Project, Package II  |  General Conditions of Contract", [
        [
            ("title", "GENERAL CONDITIONS OF CONTRACT"),
            ("p", "Based on the FIDIC Conditions of Contract for Construction, adapted for the NH-48 Widening "
                  "Project. These General Conditions apply to all packages unless the Particular Conditions say otherwise."),
            ("h1", "PART I GENERAL PROVISIONS"),
            ("h2", "Clause 14 Contract Price and Payment"),
            ("p", "Sub-Clause 14.3 Application for Interim Payment Certificates: The Contractor shall submit a "
                  "Statement to the Engineer after the end of each month, in a form approved by the Engineer, "
                  "showing in detail the amounts to which the Contractor considers himself to be entitled."),
            ("p", "14.3.1 Timing: The Statement shall be submitted in six paper copies and one electronic copy "
                  "within 7 days after the end of the month to which it relates."),
            ("p", "14.3.2 Supporting documents: Each Statement shall be accompanied by the following documents:"),
            ("li", "(a) the monthly progress report for the period, signed by the Contractor's Representative;"),
            ("li", "(b) measurement sheets jointly recorded with the Engineer's site staff;"),
            ("li", "(c) laboratory test results for every work item claimed in the Statement;"),
            ("li", "(d) copies of insurance renewals falling due in the month; and"),
            ("li", "(e) a statement of materials brought to Site but not yet incorporated in the Works."),
            ("p", "14.3.3 Deductions: The Statement shall show the deductions for retention money, recovery of "
                  "advance payments and statutory taxes, each as a separate line item."),
        ],
        [
            ("p", "Sub-Clause 14.6 Issue of Interim Payment Certificates: The Engineer shall, within 28 days after "
                  "receiving a Statement and supporting documents, issue to the Employer an Interim Payment "
                  "Certificate which shall state the amount which the Engineer fairly determines to be due."),
            ("p", withholding),
            ("p", filler),
            ("p", filler.replace("The Engineer may", "Where a deduction is disputed, the Engineer may")),
            ("p", "Any amount withheld under this Sub-Clause shall be shown separately in the Interim Payment "
                  "Certificate together with the reasons for withholding, so that the Contractor can rectify the "
                  "work or obligation concerned. " * 3),
        ],
        [
            ("p", "If the Engineer does not issue the Interim Payment Certificate within the period stated in "
                  "Sub-Clause 14.6, the Contractor shall be entitled to receive financing charges at 2% above the "
                  "bank rate on the amount due, compounded monthly, for the period of delay."),
            ("h2", "Clause 17 Care of the Works and Indemnities"),
            ("p", "Sub-Clause 17.2 Liability for Care of the Works: The Contractor shall take full responsibility "
                  "for the care of the Works and Goods from the Commencement Date until the Taking-Over Certificate "
                  "is issued for the Works."),
            ("p", "17.2.1 Loss or damage: If any loss or damage happens to the Works, Goods or Contractor's "
                  "Documents during this period, the Contractor shall rectify the loss or damage at the "
                  "Contractor's risk and cost, so that the Works conform with the Contract."),
            ("p", "17.2.2 Exceptions: Sub-Clause 17.2.1 shall not apply to loss or damage caused by any of the "
                  "Employer's Risks listed in Sub-Clause 17.3."),
            ("p", "2.5 m wide inspection walkways shall be kept clear around stockpiles and plant at all times."),
            ("h1", "PART II PARTICULAR CONDITIONS"),
            ("h2", "Clause 1 Definitions"),
            ("p", "1.1 Employer: Employer means the National Highways Authority, acting through its Project Director "
                  "for the NH-48 Widening Project."),
        ],
        [
            ("p", "1.2 Engineer: Engineer means M/s RoadTech Consultants Pvt. Ltd., appointed by the Employer as "
                  "the Authority's Engineer for Package II."),
            ("p", "1.3 Site: Site means the land handed over to the Contractor between Km 25+000 and Km 52+500, "
                  "including borrow areas designated in the Contract."),
        ],
    ])

    spec = seed_dir / "specification_section_300.pdf"
    _make_structured_pdf(spec, "Specifications for Road and Bridge Works (MoRTH, adapted)  |  Section 300", [
        [
            ("title", "SPECIFICATIONS FOR ROAD AND BRIDGE WORKS"),
            ("h1", "Section 300 Earthwork, Erosion Control and Drainage"),
            ("h2", "301 Clearing and Grubbing"),
            ("p", "301.1 Scope: This work shall consist of cutting, removing and disposing of all materials such "
                  "as trees, bushes, shrubs, stumps, roots, grass and rubbish from the area of road land."),
            ("p", "301.3 Construction Operations: The following requirements apply to clearing within the road land:"),
            ("p", "301.3.1 Trees with a girth of 300 mm or more shall be removed only with the written approval "
                  "of the Engineer, and the timber shall remain the property of the Employer."),
            ("p", "301.3.2 Stumps and roots shall be removed to a depth of at least 600 mm below the existing "
                  "ground surface, and the holes back-filled with suitable material compacted in layers."),
        ],
        [
            ("h2", "309 Surface Drainage"),
            ("p", "309.1 Scope: This work shall consist of constructing side drains, catch water drains and "
                  "outfalls to carry surface water away from the roadway."),
            ("p", "309.3 Construction Operations: Side drains shall be constructed as follows:"),
            ("p", "309.3.1 Side drains shall have a minimum longitudinal gradient of 1 in 500 and shall discharge "
                  "into a natural watercourse or an approved outfall."),
            ("p", "309.3.2 Lined drains shall be built with cement concrete of grade not lower than M15 to the "
                  "dimensions given in Table 300-4."),
            ("table", ("Table 300-4 Minimum Dimensions of Side Drains", [
                ["Drain Type", "Bottom Width", "Depth", "Side Slope"],
                ["Unlined trapezoidal", "600 mm", "600 mm", "1 in 1.5"],
                ["Lined trapezoidal", "450 mm", "500 mm", "1 in 1"],
                ["Lined rectangular", "400 mm", "450 mm", "Vertical"],
            ])),
        ],
    ])

    return [
        {"title": "General Conditions of Contract", "doc_type": "contract", "path": gcc,
         "date_of_issue": "2024-01-05", "effective_date": "2024-01-15", "package": "all",
         "amends": None, "amends_clause": None},
        {"title": "Specification Section 300 - Earthwork", "doc_type": "specification", "path": spec,
         "date_of_issue": "2024-01-12", "effective_date": "2024-01-20", "package": "all",
         "amends": None, "amends_clause": None},
    ]


def generate_sample_pdfs(seed_dir: Path) -> List[dict]:
    """Write the sample PDFs into seed_dir and return their document specs (upload order)."""
    seed_dir.mkdir(parents=True, exist_ok=True)

    # 1. Contract Conditions
    contract_pdf = seed_dir / "contract_conditions.pdf"
    _make_text_pdf(
        contract_pdf,
        [
            (
                "NH-48 Widening Project - Contract Conditions (Page 1)",
                [
                    "Clause 4.12.3 Retention Money: The Employer shall retain 5% (five percent) from each Interim Payment Certificate as retention money, up to a maximum limit of 5% of the Accepted Contract Amount. Retention money shall be released in full only upon issuance of the Performance Certificate.",
                    "Clause 6.2.1 Working Hours: Normal site working hours are 07:00 to 19:00 IST. Any concreting or bituminous paving work during night hours requires prior written approval from the Resident Engineer at least 24 hours in advance.",
                ],
            ),
            (
                "NH-48 Widening Project - Contract Conditions (Page 2)",
                [
                    "Clause 8.4.2 Extension of Time (EOT): If the Contractor considers itself entitled to an extension of the Time for Completion due to land hindrance, utility shifting, or force majeure, the Contractor shall submit a formal notice to the Engineer within 28 days of the event.",
                    "Clause 10.1.5 Defect Liability Period (DLP): The Defect Liability Period for all road stretches and structures under this contract shall be 24 months from the date of issue of the Taking-Over Certificate.",
                ],
            ),
            (
                "NH-48 Widening Project - Contract Conditions (Page 3)",
                [
                    "Clause 13.3 Variation Procedure: If the Engineer requests a proposal prior to instructing a Variation, the Contractor shall respond in writing within 14 days with a description of the proposed work, a programme for its execution, and a detailed rate analysis based on the BOQ. No Variation work shall commence without a signed Variation Order from the Project Director.",
                    "Clause 14.2.1 Mobilization Advance: The Employer shall make an interest-bearing Mobilization Advance of 10% of the Contract Price in two equal instalments against an unconditional Bank Guarantee from a scheduled commercial bank.",
                ],
            ),
            (
                "NH-48 Widening Project - Contract Conditions (Page 4)",
                [
                    "Clause 16.4.1 Liquidated Damages: If the Contractor fails to achieve milestone completion dates, Liquidated Damages shall be levied at 0.05% of the Contract Price per day of delay, subject to an overall cap of 10% of the Accepted Contract Amount.",
                ],
            ),
        ],
    )

    # 2. Technical Specifications
    specs_pdf = seed_dir / "technical_specifications.pdf"
    _make_text_pdf(
        specs_pdf,
        [
            (
                "Technical Specifications - Earthwork & Subgrade (Page 1)",
                [
                    "Clause 305.3 Embankment Compaction: Embankment fill material shall be laid in layers not exceeding 250mm compacted thickness and compacted to not less than 95% of Maximum Dry Density (MDD) determined by Heavy Compaction test (IS 2720 Part 8).",
                    "Clause 305.4 Subgrade Requirements: The top 500mm subgrade layer shall have a minimum soaked CBR of 8% and shall be compacted to at least 97% of MDD. Free Swell Index of subgrade soil shall not exceed 50%.",
                ],
            ),
            (
                "Technical Specifications - Granular Layers (Page 2)",
                [
                    "Clause 401.2 Granular Sub-Base (GSB): GSB Grading-V material shall be laid to a compacted thickness of 200mm. Liquid Limit shall not exceed 25% and Plasticity Index shall not exceed 6%.",
                    "Clause 406.3 Wet Mix Macadam (WMM): WMM shall be laid using a mechanical paver finisher to a compacted thickness of 250mm in two layers. Field dry density shall be at least 98% of MDD at optimum moisture content within +/- 1% tolerance.",
                ],
            ),
            (
                "Technical Specifications - Bituminous Layers (Page 3)",
                [
                    "Clause 505.4 Dense Bituminous Macadam (DBM): DBM Grading-2 shall use VG-30 paving grade bitumen with minimum binder content of 4.5% by weight of total mix. The laying temperature at the paver screed shall be maintained between 140 deg C and 160 deg C.",
                    "Clause 507.2 Bituminous Concrete (BC): BC Grading-1 wearing course shall be laid to a compacted thickness of 40mm using VG-40 bitumen with minimum 5.4% binder content. Rolling shall be completed before mix temperature drops below 100 deg C.",
                ],
            ),
            (
                "Technical Specifications - Bituminous Core Testing (Page 4)",
                [
                    "Clause 903.1 Core Cutting for Bituminous Layers: For DBM and BC layers, 100mm diameter cores shall be extracted for density and thickness verification. Core holes shall be immediately filled and compacted with hot bituminous mix on the same day.",
                ],
            ),
        ],
    )

    # 3. Quality Control Manual (with real bordered tables)
    qc_pdf = seed_dir / "quality_control_manual.pdf"
    _make_table_pdf(
        qc_pdf,
        [
            (
                "Quality Control Manual - Section 4: Test Frequencies",
                "Table 4.1 Mandatory Field Quality Control Test Frequencies by Road Layer",
                [
                    ["Road Layer", "Mandatory Test", "Test Frequency", "Acceptance Criteria"],
                    ["Embankment", "Field Dry Density (FDD)", "1 test per 3000 sqm", "Min 95% of MDD"],
                    ["Subgrade", "Field Dry Density & CBR", "1 test per 1500 sqm", "Min 97% MDD; CBR >= 8%"],
                    ["GSB", "Gradation & FDD", "1 test per 1000 sqm", "Min 98% MDD; PI <= 6%"],
                    ["WMM", "Density & Moisture Content", "1 test per 1000 sqm", "Min 98.5% MDD (per Circ 05)"],
                    ["DBM", "Binder Content & Core Density", "1 test per 700 sqm", "Min 92% theoretical max density"],
                    ["BC", "Marshall Stability & Density", "1 test per 500 sqm", "Stability >= 9 kN; 92% TMD"],
                ],
            ),
            (
                "Quality Control Manual - Section 5: Surface Regularity",
                "Table 5.1 Permitted Surface Tolerance Limits (3m Straight Edge)",
                [
                    ["Road Layer", "Longitudinal Profile Tolerance", "Max Undulation (3m Edge)", "Cross-Fall Tolerance"],
                    ["Subgrade", "+/- 20 mm", "15 mm", "+/- 0.5%"],
                    ["GSB", "+/- 15 mm", "12 mm", "+/- 0.4%"],
                    ["WMM", "+/- 10 mm", "8 mm", "+/- 0.3%"],
                    ["DBM", "+/- 6 mm", "6 mm", "+/- 0.25%"],
                    ["BC", "+/- 4 mm", "4 mm", "+/- 0.2%"],
                ],
            ),
        ],
    )

    # 4. Six Circulars amending specific clauses
    circ1_pdf = seed_dir / "circular_01_retention.pdf"
    _make_text_pdf(
        circ1_pdf,
        [
            (
                "Circular No. 01/2024 - Amendment to Retention Money",
                [
                    "Date of Issue: 2024-05-20 | Effective Date: 2024-06-01 | Applies to: All Packages",
                    "Subject: Amendment to Clause 4.12.3 of Contract Conditions.",
                    "In partial modification of Clause 4.12.3 of the Contract Conditions, the retention money deducted from each Interim Payment Certificate is hereby reduced from 5% to 3% (three percent), with the maximum retention limit reduced from 5% to 3% of the Accepted Contract Amount. This relief applies to all bills certified on or after 2024-06-01.",
                ],
            )
        ],
    )

    circ2_pdf = seed_dir / "circular_02_dbm_temp.pdf"
    _make_text_pdf(
        circ2_pdf,
        [
            (
                "Circular No. 02/2024 - Amendment to DBM Laying Temperature & Binder",
                [
                    "Date of Issue: 2024-06-25 | Effective Date: 2024-07-01 | Applies to: All Packages",
                    "Subject: Amendment to Clause 505.4 of Technical Specifications.",
                    "Clause 505.4 of the Technical Specifications is hereby amended. Due to heavy commercial axle loading on NH-48, DBM Grading-2 shall use VG-40 bitumen instead of VG-30, and the laying temperature at the paver screed shall be maintained between 150 deg C and 165 deg C (revised from 140-160 deg C).",
                ],
            )
        ],
    )

    circ3_pdf = seed_dir / "circular_03_eot_notice.pdf"
    _make_text_pdf(
        circ3_pdf,
        [
            (
                "Circular No. 03/2024 - Revised EOT Notice Period",
                [
                    "Date of Issue: 2024-08-05 | Effective Date: 2024-08-15 | Applies to: All Packages",
                    "Subject: Amendment to Clause 8.4.2 of Contract Conditions.",
                    "Clause 8.4.2 of the Contract Conditions is amended to expedite delay claims. The Contractor must now submit formal notice for Extension of Time (EOT) within 14 days of the delay event instead of 28 days. Late notices will not be entertained unless approved by Head Office.",
                ],
            )
        ],
    )

    circ4_pdf = seed_dir / "circular_04_dlp_extension.pdf"
    _make_text_pdf(
        circ4_pdf,
        [
            (
                "Circular No. 04/2024 - Defect Liability Period Revision",
                [
                    "Date of Issue: 2024-08-22 | Effective Date: 2024-09-01 | Applies to: All Packages",
                    "Subject: Amendment to Clause 10.1.5 of Contract Conditions.",
                    "Clause 10.1.5 of the Contract Conditions is hereby amended. The Defect Liability Period (DLP) for all bituminous road stretches is extended from 24 months to 36 months from the Taking-Over Certificate date.",
                ],
            )
        ],
    )

    circ5_pdf = seed_dir / "circular_05_wmm_compaction.pdf"
    _make_text_pdf(
        circ5_pdf,
        [
            (
                "Circular No. 05/2024 - Stricter WMM Compaction Standard",
                [
                    "Date of Issue: 2024-09-20 | Effective Date: 2024-10-01 | Applies to: All Packages",
                    "Subject: Amendment to Clause 406.3 of Technical Specifications.",
                    "Clause 406.3 of the Technical Specifications is amended effective 2024-10-01. Minimum field dry density for Wet Mix Macadam (WMM) is raised from 98% MDD to 98.5% MDD, and every 5th test must be cross-checked using a calibrated Nuclear Density Gauge.",
                ],
            )
        ],
    )

    circ6_pdf = seed_dir / "circular_06_retention_2025.pdf"
    _make_text_pdf(
        circ6_pdf,
        [
            (
                "Circular No. 06/2025 - Further Amendment to Retention Money",
                [
                    "Date of Issue: 2025-01-05 | Effective Date: 2025-01-15 | Applies to: All Packages",
                    "Subject: Superseding Amendment to Clause 4.12.3 of Contract Conditions.",
                    "Superseding Circular No. 01/2024 and amending Clause 4.12.3 of Contract Conditions: effective 2025-01-15, retention money is further revised to 2.5% of each Interim Payment Certificate (cap 2.5% of Contract Amount), and 50% of retained money shall be released upon Provisional Completion Certificate.",
                ],
            )
        ],
    )

    # 5. Minutes of Meetings (some package-restricted!)
    mom1_pdf = seed_dir / "mom_01_pkg1.pdf"
    _make_text_pdf(
        mom1_pdf,
        [
            (
                "Minutes of Meeting - Package 1 Review (CONFIDENTIAL - PKG-1 ONLY)",
                [
                    "Meeting Date: 2024-09-10 | Package: PKG-1 | Chaired by: Project Director",
                    "Item 1 - Utility Shifting (Chainage 4+200 to 5+800): State Power Grid confirmed that shifting of four 132kV high-tension towers in PKG-1 will finish by 2024-11-30. Contractor M/s Apex Infra shall pause embankment work in this stretch until shutdown clearance.",
                    "Item 2 - Quarry Royalty Settlement: For PKG-1 only, the client approved a special quarry royalty reimbursement of Rs. 42 lakh subject to submission of district mining challans.",
                ],
            )
        ],
    )

    mom2_pdf = seed_dir / "mom_02_pkg2.pdf"
    _make_text_pdf(
        mom2_pdf,
        [
            (
                "Minutes of Meeting - Package 2 Bridge Review (CONFIDENTIAL - PKG-2 ONLY)",
                [
                    "Meeting Date: 2024-09-18 | Package: PKG-2 | Chaired by: Project Director",
                    "Item 1 - Major Bridge Pile Load Test (Chainage 28+400): PKG-2 Contractor M/s Shakti Highways shall conduct a 250 MT kentledge initial pile load test on Pier P4 before starting pile cap concreting.",
                    "Item 2 - Borrow Area Compensation: For PKG-2 only, additional borrow area haulage compensation of Rs. 68 lakh was sanctioned due to river-bed excavation restrictions.",
                ],
            )
        ],
    )

    mom3_pdf = seed_dir / "mom_03_all_monsoon.pdf"
    _make_text_pdf(
        mom3_pdf,
        [
            (
                "Minutes of Meeting - Project-Wide Monsoon Preparedness",
                [
                    "Meeting Date: 2024-06-15 | Package: All Packages | Chaired by: Chief Engineer",
                    "Item 1 - Bituminous Paving Suspension: No DBM or BC laying is permitted when rainfall exceeds 2mm/hour or when the base surface has standing water.",
                    "Item 2 - Drainage & Dewatering: Every package contractor must keep at least 6 portable 10 HP dewatering pumps ready at low-lying culvert locations and clear all side drains before 2024-06-30.",
                ],
            )
        ],
    )

    mom4_pdf = seed_dir / "mom_04_workzone_safety.pdf"
    _make_text_pdf(
        mom4_pdf,
        [
            (
                "Minutes of Meeting - Work Zone Safety Review",
                [
                    "Meeting Date: 2024-07-12 | Package: All Packages | Chaired by: Safety Officer",
                    "Item 1 - Work-Zone Speed Limit: All construction vehicles and public traffic passing through active work zones shall observe a maximum speed limit of 40 km/h with rumble strips placed every 100 meters.",
                ],
            )
        ],
    )

    mom5_pdf = seed_dir / "mom_05_traffic_audit.pdf"
    _make_text_pdf(
        mom5_pdf,
        [
            (
                "Minutes of Meeting - Highway Traffic Audit",
                [
                    "Meeting Date: 2024-10-18 | Package: All Packages | Chaired by: Traffic Consultant",
                    "Item 1 - Work-Zone Speed Limit: Due to lane narrowing near diversion stretches, the maximum speed limit in active work zones shall be restricted to 25 km/h with rumble strips placed every 50 meters.",
                ],
            )
        ],
    )

    # 6. Scanned Image-Only PDF (2 pages, zero text layer -> exercises OCR)
    scanned_pdf = seed_dir / "scanned_site_directives.pdf"
    _make_scanned_image_pdf(
        scanned_pdf,
        [
            [
                "SCANNED SITE DIRECTIVE NO. 12",
                "Project: NH-48 Widening | Date: 2024-11-05",
                "Subject: Hot Mix Plant Calibration and Weighbridge Audit",
                "1. Every Hot Mix Plant supplying DBM or BC must hold a",
                "valid calibration certificate renewed every 90 days.",
                "2. Electronic weighbridge accuracy tolerance shall not",
                "exceed plus or minus 0.5 percent during surprise audits.",
                "3. Uncalibrated plants will be barred from batching.",
            ],
            [
                "SCANNED SITE DIRECTIVE NO. 13",
                "Project: NH-48 Widening | Date: 2024-11-05",
                "Subject: Night Paving Safety at Toll Plaza Approaches",
                "1. Night paving on toll plaza approaches requires a",
                "minimum illumination level of 50 lux across the paver.",
                "2. Reflective safety barricades with blinking amber",
                "lights must be placed every 10 meters along the taper.",
            ],
        ],
    )

    def spec(title, doc_type, path, issue, eff, pkg="all", amends=None, clause=None):
        return {"title": title, "doc_type": doc_type, "path": path, "date_of_issue": issue,
                "effective_date": eff, "package": pkg, "amends": amends, "amends_clause": clause}

    contract, specs_title = "Contract Conditions", "Technical Specifications"
    return [
        spec(contract, "contract", contract_pdf, "2024-01-10", "2024-01-15"),
        spec(specs_title, "specification", specs_pdf, "2024-01-15", "2024-01-20"),
        spec("Quality Control Manual", "quality_manual", qc_pdf, "2024-01-25", "2024-02-01"),
        spec("Circular 01 - Retention Money Amendment", "circular", circ1_pdf, "2024-05-20", "2024-06-01", "all", contract, "4.12.3"),
        spec("Circular 02 - DBM Temperature Amendment", "circular", circ2_pdf, "2024-06-25", "2024-07-01", "all", specs_title, "505.4"),
        spec("Circular 03 - EOT Notice Amendment", "circular", circ3_pdf, "2024-08-05", "2024-08-15", "all", contract, "8.4.2"),
        spec("Circular 04 - DLP Extension Amendment", "circular", circ4_pdf, "2024-08-22", "2024-09-01", "all", contract, "10.1.5"),
        spec("Circular 05 - WMM Compaction Amendment", "circular", circ5_pdf, "2024-09-20", "2024-10-01", "all", specs_title, "406.3"),
        spec("Circular 06 - Retention Money 2025 Amendment", "circular", circ6_pdf, "2025-01-05", "2025-01-15", "all", contract, "4.12.3"),
        spec("MoM 01 - PKG-1 Land & Utility Review", "mom", mom1_pdf, "2024-09-10", "2024-09-10", "PKG-1"),
        spec("MoM 02 - PKG-2 Bridge & Borrow Review", "mom", mom2_pdf, "2024-09-18", "2024-09-18", "PKG-2"),
        spec("MoM 03 - Monsoon Preparedness", "mom", mom3_pdf, "2024-06-15", "2024-06-15", "all"),
        spec("MoM 04 - Work Zone Safety Review", "mom", mom4_pdf, "2024-07-12", "2024-07-12", "all"),
        spec("MoM 05 - Highway Traffic Audit", "mom", mom5_pdf, "2024-10-18", "2024-10-18", "all"),
        spec("Scanned Site Directives (OCR)", "mom", scanned_pdf, "2024-11-05", "2024-11-05", "all"),
        *generate_legal_samples(seed_dir),
    ]
