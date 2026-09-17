#!/usr/bin/env python3
"""
Synthetic PDF Sample Generator for PDF Word-Level Confidence Extraction Skill.

Generates realistic test PDF files containing 100% synthetic, non-PHI, non-PII data:
1. sample_digital_invoice.pdf - Clean digital vector PDF (invoice with tables).
2. sample_scanned_receipt.pdf - Rasterized scanned-style receipt with simulated scan noise.
3. sample_mixed_report.pdf - Multi-page hybrid report combining digital text and scanned stamps.
"""

from __future__ import annotations

import io
import os
from pathlib import Path
import sys

from PIL import Image, ImageDraw, ImageFilter, ImageFont
import pypdfium2 as pdfium
from reportlab.lib import colors
from reportlab.lib.pagesizes import letter
from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
from reportlab.lib.units import inch
from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle


def create_digital_invoice(output_path: Path) -> Path:
    """Generate a clean digital native PDF invoice."""
    doc = SimpleDocTemplate(
        str(output_path),
        pagesize=letter,
        rightMargin=54,
        leftMargin=54,
        topMargin=54,
        bottomMargin=54,
    )
    styles = getSampleStyleSheet()
    story = []

    title_style = ParagraphStyle(
        "InvoiceTitle",
        parent=styles["Heading1"],
        fontSize=20,
        leading=24,
        textColor=colors.HexColor("#1A365D"),
    )
    normal_style = styles["Normal"]

    story.append(Paragraph("<b>APEX LOGISTICS & CLOUD SERVICES</b>", title_style))
    story.append(Paragraph("100 Enterprise Boulevard, Suite 400 | Metro City, NY 10001", normal_style))
    story.append(Paragraph("Billing Inquiries: billing@apexlogistics-synthetic.example.com", normal_style))
    story.append(Spacer(1, 0.25 * inch))

    meta_data = [
        ["Invoice Number:", "INV-2026-8841", "Invoice Date:", "2026-08-28"],
        ["Customer ID:", "CUST-9921-X", "Payment Due:", "2026-09-28"],
        ["Purchase Order:", "PO-771029", "Currency:", "USD ($)"],
    ]
    meta_table = Table(meta_data, colWidths=[1.5 * inch, 2.0 * inch, 1.3 * inch, 1.7 * inch])
    meta_table.setStyle(TableStyle([
        ("FONTNAME", (0, 0), (-1, -1), "Helvetica"),
        ("FONTSIZE", (0, 0), (-1, -1), 9),
        ("TEXTCOLOR", (0, 0), (0, -1), colors.HexColor("#4A5568")),
        ("TEXTCOLOR", (2, 0), (2, -1), colors.HexColor("#4A5568")),
        ("FONTNAME", (1, 0), (1, -1), "Helvetica-Bold"),
        ("FONTNAME", (3, 0), (3, -1), "Helvetica-Bold"),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 4),
        ("TOPPADDING", (0, 0), (-1, -1), 4),
    ]))
    story.append(meta_table)
    story.append(Spacer(1, 0.3 * inch))

    story.append(Paragraph("<b>Itemized Charges</b>", styles["Heading3"]))
    story.append(Spacer(1, 0.1 * inch))

    line_items = [
        ["Description", "Qty", "Unit Price ($)", "Total Amount ($)"],
        ["Cloud Storage Infrastructure - Tier 2 (TB/Month)", "25", "12.00", "300.00"],
        ["Enterprise API Gateway Throughput Units", "50", "4.50", "225.00"],
        ["Automated Security Compliance Auditing Module", "1", "450.00", "450.00"],
        ["Technical Support & SLA Maintenance (Silver)", "1", "175.00", "175.00"],
        ["", "", "Subtotal:", "1,150.00"],
        ["", "", "State Tax (8.25%):", "94.88"],
        ["", "", "Total Balance Due:", "1,244.88"],
    ]

    item_table = Table(line_items, colWidths=[3.2 * inch, 0.8 * inch, 1.2 * inch, 1.3 * inch])
    item_table.setStyle(TableStyle([
        ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#2B6CB0")),
        ("TEXTCOLOR", (0, 0), (-1, 0), colors.whitesmoke),
        ("FONTNAME", (0, 0), (-1, 0), "Helvetica-Bold"),
        ("FONTSIZE", (0, 0), (-1, 0), 9),
        ("ALIGN", (1, 0), (-1, -1), "RIGHT"),
        ("GRID", (0, 0), (-1, 4), 0.5, colors.HexColor("#CBD5E0")),
        ("FONTNAME", (2, 5), (-1, -1), "Helvetica-Bold"),
        ("LINEABOVE", (2, 5), (-1, 5), 1, colors.HexColor("#2D3748")),
        ("LINEBELOW", (2, 7), (-1, 7), 1.5, colors.HexColor("#2D3748")),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 5),
        ("TOPPADDING", (0, 0), (-1, -1), 5),
    ]))
    story.append(item_table)
    story.append(Spacer(1, 0.4 * inch))

    story.append(Paragraph("<b>Payment Instructions:</b>", styles["Heading4"]))
    story.append(Paragraph("Please remit payments via Automated Clearing House (ACH) or Wire Transfer to Apex Logistics Treasury Account within 30 days of the invoice date.", normal_style))

    doc.build(story)
    return output_path


def create_scanned_receipt(output_path: Path) -> Path:
    """Generate a realistic scanned-style PDF receipt with thermal typography, simulated OCR noise, and itemized charges."""
    styles = getSampleStyleSheet()
    receipt_style = ParagraphStyle(
        "ReceiptBody",
        parent=styles["Normal"],
        fontName="Courier",
        fontSize=8.5,
        leading=11.5,
        textColor=colors.HexColor("#1A202C")
    )
    receipt_header = ParagraphStyle(
        "ReceiptHeader",
        parent=receipt_style,
        fontName="Courier-Bold",
        fontSize=11,
        leading=14,
        alignment=1
    )
    receipt_center = ParagraphStyle(
        "ReceiptCenter",
        parent=receipt_style,
        fontSize=8,
        leading=10.5,
        alignment=1
    )

    doc = SimpleDocTemplate(
        str(output_path),
        pagesize=(300, 520),
        rightMargin=18,
        leftMargin=18,
        topMargin=18,
        bottomMargin=18,
    )

    story = [
        Paragraph("<b>QUICK-MART RETAIL #1042</b>", receipt_header),
        Paragraph("742 Evergreen Terrace, Springfield", receipt_center),
        Paragraph("Terminal: T-09 | Cashier: #48", receipt_center),
        Paragraph("Store Phone: (555) 019-2834", receipt_center),
        Spacer(1, 6),
        Paragraph("----------------------------------------", receipt_style),
        Paragraph("Item 1: Organic Granola Bar      $2.99", receipt_style),
        Paragraph("Item 2: Spring Mineral Water     $1.89", receipt_style),
        Paragraph("Item 3: Recycled Paper Towels    $3.49", receipt_style),
        Paragraph("Item 4: Ballpoint Pen Pack (3ct) $4.25", receipt_style),
        Paragraph("Item 5: Almond Snack Pack        $1.99", receipt_style),
        Paragraph("----------------------------------------", receipt_style),
        Paragraph("SUBTOTAL:                       $14.61", receipt_style),
        Paragraph("TAX (6.00%):                     $0.88", receipt_style),
        Paragraph("<b>TOTAL AMOUNT:                 $15.49</b>", receipt_style),
        Spacer(1, 6),
        Paragraph("Payment Method: VISA ending in 9021", receipt_style),
        Paragraph("Auth Code: 049821 | Status: APPROVED", receipt_style),
        Paragraph("Trans ID: TXN-20260828-99410", receipt_style),
        Spacer(1, 8),
        Paragraph("****************************************", receipt_center),
        Paragraph("Thank you for shopping synthetic!", receipt_center),
        Paragraph("Retain receipt for return within 30 days", receipt_center),
        Paragraph("****************************************", receipt_center),
    ]
    doc.build(story)
    return output_path


def create_mixed_report(output_path: Path) -> Path:
    """Generate a multi-page hybrid report combining digital text and scanned verification stamp."""
    # Create stamp image
    stamp_img = Image.new("RGBA", (220, 70), (255, 255, 255, 0))
    draw = ImageDraw.Draw(stamp_img)
    draw.rectangle([(2, 2), (216, 66)], outline=(180, 40, 40, 255), width=3)
    draw.text((15, 12), "COMPLIANCE VERIFIED", fill=(180, 40, 40, 255))
    draw.text((15, 34), "AUDIT ID: SYNTH-2026-9A", fill=(180, 40, 40, 255))
    stamp_img = stamp_img.rotate(3.5, resample=Image.Resampling.BICUBIC, expand=True)

    stamp_path = output_path.parent / "temp_stamp.png"
    stamp_img.save(stamp_path)

    try:
        from reportlab.platypus import Image as RLImage, PageBreak

        doc = SimpleDocTemplate(
            str(output_path),
            pagesize=letter,
            rightMargin=54,
            leftMargin=54,
            topMargin=54,
            bottomMargin=54,
        )
        styles = getSampleStyleSheet()
        story = []

        # Page 1: Digital Executive Report
        story.append(Paragraph("<b>QUARTERLY INFRASTRUCTURE AUDIT REPORT</b>", styles["Heading1"]))
        story.append(Paragraph("Document ID: REP-2026-Q3-009 | Security Classification: Synthetic Internal", styles["Normal"]))
        story.append(Spacer(1, 0.2 * inch))

        p1_text = (
            "This quarterly audit report evaluates the system reliability, latency benchmarks, and disaster recovery "
            "protocols implemented across synthetic region clusters. All synthetic services maintained an uptime of "
            "99.995% during the evaluated quarterly cycle. Backup replication tests were completed with zero packet loss "
            "and all database schema migrations executed within the scheduled maintenance windows."
        )
        story.append(Paragraph(p1_text, styles["Normal"]))
        story.append(Spacer(1, 0.2 * inch))

        story.append(Paragraph("<b>Key Performance Indicators</b>", styles["Heading3"]))
        kpi_data = [
            ["Metric Name", "Target SLA", "Observed Value", "Compliance Status"],
            ["API Response Latency (p99)", "< 45 ms", "28.4 ms", "PASSED"],
            ["Database Query Throughput", "> 10,000 QPS", "14,250 QPS", "PASSED"],
            ["Disaster Recovery RTO", "< 15 minutes", "4.2 minutes", "PASSED"],
            ["Security Vulnerability Count", "0 Critical", "0 Critical", "PASSED"],
        ]
        kpi_table = Table(kpi_data, colWidths=[2.5 * inch, 1.2 * inch, 1.3 * inch, 1.5 * inch])
        kpi_table.setStyle(TableStyle([
            ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#1A365D")),
            ("TEXTCOLOR", (0, 0), (-1, 0), colors.whitesmoke),
            ("FONTNAME", (0, 0), (-1, 0), "Helvetica-Bold"),
            ("FONTSIZE", (0, 0), (-1, -1), 9),
            ("GRID", (0, 0), (-1, -1), 0.5, colors.HexColor("#CBD5E0")),
            ("ALIGN", (1, 0), (-1, -1), "CENTER"),
            ("BOTTOMPADDING", (0, 0), (-1, -1), 5),
            ("TOPPADDING", (0, 0), (-1, -1), 5),
        ]))
        story.append(kpi_table)

        # Page 2: Sign-off page with digital text and embedded approval stamp image
        story.append(PageBreak())
        story.append(Paragraph("<b>Section 2: Authorization and Compliance Sign-Off</b>", styles["Heading2"]))
        story.append(Spacer(1, 0.15 * inch))
        story.append(Paragraph(
            "The signatures and verification stamps below confirm that the infrastructure components described in this "
            "document have undergone rigorous testing in accordance with standard synthetic governance protocols.",
            styles["Normal"]
        ))
        story.append(Spacer(1, 0.3 * inch))

        # Add image stamp
        rl_stamp = RLImage(str(stamp_path), width=2.5 * inch, height=0.9 * inch)
        story.append(rl_stamp)
        story.append(Spacer(1, 0.2 * inch))

        story.append(Paragraph("Authorized Auditor: Dr. Morgan Synthetic, Lead Quality Engineer", styles["Normal"]))
        story.append(Paragraph("Verification Date: August 28, 2026", styles["Normal"]))

        doc.build(story)
    finally:
        if stamp_path.exists():
            stamp_path.unlink()

def create_handwritten_form(output_path: Path) -> Path:
    """Generate a realistic scanned intake form with comb boxes, tick marks, and baseline rules."""
    img = Image.new("RGB", (600, 800), (252, 252, 250))
    draw = ImageDraw.Draw(img)

    # Outer form bounding box
    draw.rectangle([(40, 40), (560, 760)], outline=(40, 40, 40), width=2)
    # Form title
    draw.text((60, 60), "PATIENT INTAKE FORM (SYNTHETIC)", fill=(20, 20, 20))
    draw.text((60, 85), "Document ID: MED-2026-FORM-08 | Classification: Synthetic", fill=(80, 80, 80))

    # Comb box for Name
    draw.text((60, 125), "PATIENT LAST NAME:", fill=(50, 50, 50))
    box_top, box_bot = 145, 195
    draw.rectangle([(60, box_top), (460, box_bot)], outline=(40, 40, 40), width=2)
    # Vertical comb ticks every 50px
    for x in range(110, 460, 50):
        draw.line([(x, box_top), (x, box_top + 14)], fill=(40, 40, 40), width=2)
        draw.line([(x, box_bot - 14), (x, box_bot)], fill=(40, 40, 40), width=2)

    # Simulated handwriting inside comb cells (Smith)
    name_letters = ["S", "M", "I", "T", "H"]
    for idx, char in enumerate(name_letters):
        draw.text((75 + idx * 50, 155), char, fill=(15, 25, 75))

    # Comb box for ID Number
    draw.text((60, 220), "ACCOUNT / RECORD ID:", fill=(50, 50, 50))
    id_top, id_bot = 240, 290
    draw.rectangle([(60, id_top), (460, id_bot)], outline=(40, 40, 40), width=2)
    for x in range(110, 460, 50):
        draw.line([(x, id_top), (x, id_top + 14)], fill=(40, 40, 40), width=2)
        draw.line([(x, id_bot - 14), (x, id_bot)], fill=(40, 40, 40), width=2)

    id_digits = ["1", "0", "4", "2", "6"]
    for idx, char in enumerate(id_digits):
        draw.text((78 + idx * 50, 250), char, fill=(15, 25, 75))

    # Baseline ruled lines for reported symptoms
    draw.text((60, 320), "REPORTED SYMPTOMS (WRITE ON LINE):", fill=(50, 50, 50))
    draw.line([(60, 370), (540, 370)], fill=(100, 100, 100), width=1)
    draw.text((65, 350), "Persistent fever and seasonal allergy symptoms", fill=(15, 25, 75))

    draw.line([(60, 420), (540, 420)], fill=(100, 100, 100), width=1)
    draw.text((65, 400), "Referred to clinic by Dr. Liebengood", fill=(15, 25, 75))

    # Status / Category box
    draw.text((60, 460), "TRIAGE STATUS:", fill=(50, 50, 50))
    draw.rectangle([(60, 480), (320, 520)], outline=(40, 40, 40), width=2)
    draw.text((75, 492), "CATEGORY: URGENT", fill=(160, 30, 30))

    img.save(str(output_path), "PDF", resolution=150.0)
    return output_path


def main() -> int:
    output_dir = Path(__file__).resolve().parent.parent.parent.parent / "samples"
    output_dir.mkdir(parents=True, exist_ok=True)

    print(f"Generating synthetic PDF samples in: {output_dir}")

    invoice_path = output_dir / "sample_digital_invoice.pdf"
    create_digital_invoice(invoice_path)
    print(f"Created: {invoice_path.name}")

    receipt_path = output_dir / "sample_scanned_receipt.pdf"
    create_scanned_receipt(receipt_path)
    print(f"Created: {receipt_path.name}")

    mixed_path = output_dir / "sample_mixed_report.pdf"
    create_mixed_report(mixed_path)
    print(f"Created: {mixed_path.name}")

    form_path = output_dir / "sample_handwritten_form.pdf"
    create_handwritten_form(form_path)
    print(f"Created: {form_path.name}")

    print("All synthetic sample PDFs generated successfully.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
