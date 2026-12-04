import io
import json
import shutil
from pathlib import Path
from typing import List, Tuple

import fitz  # PyMuPDF
from PIL import Image, ImageDraw, ImageFont

from app.config import UPLOAD_DIR
from app.db import db_session
from app.pdf_processor import index_document_sync

DOCS_DIR = Path(__file__).resolve().parent.parent / "docs"


def load_manifest(docs_dir: Path, db_path=None, upload_dir: Path = UPLOAD_DIR) -> None:
    """
    Load real PDFs listed in docs/manifest.json. Circulars point to the document
    they amend by title, so they're registered after everything else.
    """
    upload_dir.mkdir(parents=True, exist_ok=True)
    entries = json.loads((docs_dir / "manifest.json").read_text(encoding="utf-8"))
    entries.sort(key=lambda e: e["doc_type"] == "circular")
    ids_by_title = {}

    for e in entries:
        src = docs_dir / e["file"]
        if not src.exists():
            print(f"[manifest] skipping missing file: {src}")
            continue
        dest = upload_dir / src.name
        shutil.copy(src, dest)

        amends_id = ids_by_title.get(e.get("amends")) if e.get("amends") else None
        if e.get("amends") and not amends_id:
            print(f"[manifest] '{e['title']}' amends unknown document '{e['amends']}'")

        with db_session(db_path) as conn:
            cur = conn.execute(
                """
                INSERT INTO documents (title, doc_type, filename, file_path, date_of_issue,
                                       effective_date, package, amends_doc_id, amends_clause, status)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 'queued')
                """,
                (e["title"], e["doc_type"], src.name, str(dest), e["date_of_issue"],
                 e.get("effective_date", e["date_of_issue"]), e.get("package", "all"),
                 amends_id, e.get("amends_clause")),
            )
            ids_by_title[e["title"]] = cur.lastrowid
        index_document_sync(ids_by_title[e["title"]], db_path=db_path)
        print(f"[manifest] indexed {e['title']}")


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


def seed_sample_documents(db_path=None, upload_dir: Path = UPLOAD_DIR) -> None:
    """Generate realistic road project PDFs and index them if the database has no documents yet."""
    with db_session(db_path) as conn:
        count = conn.execute("SELECT COUNT(*) AS c FROM documents").fetchone()["c"]
        if count > 0:
            return

    # Real data provided? Load it instead of the generated sample set
    if (DOCS_DIR / "manifest.json").exists():
        load_manifest(DOCS_DIR, db_path=db_path, upload_dir=upload_dir)
        return

    upload_dir.mkdir(parents=True, exist_ok=True)
    seed_dir = upload_dir / "seed"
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

    # Insert into DB and index each document synchronously during startup seed
    def register(
        title: str,
        doc_type: str,
        path: Path,
        issue: str,
        eff: str,
        pkg: str = "all",
        amends_doc_id=None,
        amends_clause=None,
    ) -> int:
        with db_session(db_path) as conn:
            cur = conn.execute(
                """
                INSERT INTO documents (
                    title, doc_type, filename, file_path, date_of_issue, effective_date,
                    package, amends_doc_id, amends_clause, version, is_active, status
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 1, 1, 'queued')
                """,
                (title, doc_type, path.name, str(path), issue, eff, pkg, amends_doc_id, amends_clause),
            )
            doc_id = cur.lastrowid
        index_document_sync(doc_id, db_path=db_path)
        return doc_id

    contract_id = register("Contract Conditions", "contract", contract_pdf, "2024-01-10", "2024-01-15")
    specs_id = register("Technical Specifications", "specification", specs_pdf, "2024-01-15", "2024-01-20")
    register("Quality Control Manual", "quality_manual", qc_pdf, "2024-01-25", "2024-02-01")

    register("Circular 01 - Retention Money Amendment", "circular", circ1_pdf, "2024-05-20", "2024-06-01", "all", contract_id, "4.12.3")
    register("Circular 02 - DBM Temperature Amendment", "circular", circ2_pdf, "2024-06-25", "2024-07-01", "all", specs_id, "505.4")
    register("Circular 03 - EOT Notice Amendment", "circular", circ3_pdf, "2024-08-05", "2024-08-15", "all", contract_id, "8.4.2")
    register("Circular 04 - DLP Extension Amendment", "circular", circ4_pdf, "2024-08-22", "2024-09-01", "all", contract_id, "10.1.5")
    register("Circular 05 - WMM Compaction Amendment", "circular", circ5_pdf, "2024-09-20", "2024-10-01", "all", specs_id, "406.3")
    register("Circular 06 - Retention Money 2025 Amendment", "circular", circ6_pdf, "2025-01-05", "2025-01-15", "all", contract_id, "4.12.3")

    register("MoM 01 - PKG-1 Land & Utility Review", "mom", mom1_pdf, "2024-09-10", "2024-09-10", "PKG-1")
    register("MoM 02 - PKG-2 Bridge & Borrow Review", "mom", mom2_pdf, "2024-09-18", "2024-09-18", "PKG-2")
    register("MoM 03 - Monsoon Preparedness", "mom", mom3_pdf, "2024-06-15", "2024-06-15", "all")
    register("MoM 04 - Work Zone Safety Review", "mom", mom4_pdf, "2024-07-12", "2024-07-12", "all")
    register("MoM 05 - Highway Traffic Audit", "mom", mom5_pdf, "2024-10-18", "2024-10-18", "all")
    register("Scanned Site Directives (OCR)", "mom", scanned_pdf, "2024-11-05", "2024-11-05", "all")
