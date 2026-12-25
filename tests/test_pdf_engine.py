"""Unit tests for deterministic PDF splitting, rotation deskew, <200 KB compression, and ZIP output."""
from __future__ import annotations

import io
import zipfile
from pathlib import Path

import pymupdf as fitz
import pytest
from PIL import Image

import pdf_engine
from sarvam_client import _strip_html_table_to_lines, detect_indic_language

SAMPLES = Path(__file__).resolve().parent.parent / "samples"


def test_split_pdf_pages_extracts_exact_single_pages():
    raw = (SAMPLES / "merged_cybercafe_scan.pdf").read_bytes()
    assert pdf_engine.pdf_page_count(raw) == 3
    for pno in (1, 2, 3):
        child = pdf_engine.split_pdf_pages(raw, [pno])
        assert pdf_engine.pdf_page_count(child) == 1


def test_deskew_rotation_cw_restores_portrait_orientation():
    im_portrait = Image.new("RGB", (400, 600), color=(240, 240, 240))
    # Rotate 90° clockwise (PIL -90) -> landscape (600x400); Document AI reports rotation_cw=270
    sideways = im_portrait.rotate(-90, expand=True)
    assert sideways.size == (600, 400)
    fixed = pdf_engine.deskew_pil_image(sideways, rotation_cw=270)
    assert fixed.size == (400, 600)

    # Rotate 90° CCW (PIL +90) -> landscape; Document AI reports rotation_cw=90
    sideways_ccw = im_portrait.rotate(90, expand=True)
    assert pdf_engine.deskew_pil_image(sideways_ccw, rotation_cw=90).size == (400, 600)

    # 180° preserves dimensions
    assert pdf_engine.deskew_pil_image(im_portrait, rotation_cw=180).size == (400, 600)


def test_compress_marathi_sideways_with_annexure_strictly_under_200kb():
    img_bytes = (SAMPLES / "marathi_bill_sideways.jpg").read_bytes()
    annexure = pdf_engine.build_translation_annexure_pdf(
        doc_title="Marathi Electricity Bill",
        source_lang_label="Marathi",
        issuing_authority="MSEDCL",
        fields=[("Consumer Name", "Rajesh K. Kulkarni"), ("Bill Date", "10/12/2026")],
        translated_text="Consumer No: 170029485612\nAmount Due: Rs. 2,340",
    )
    out_pdf, meta = pdf_engine.compress_to_under_kb(
        img_bytes, is_pdf=False, max_kb=200, rotation_cw=270, append_pdf_bytes=annexure
    )
    assert len(out_pdf) <= 200 * 1024
    assert meta["kb"] <= 200.0
    # Contains both deskewed page + translation annexure
    assert pdf_engine.pdf_page_count(out_pdf) == 2
    # Page 1 should be portrait after 270° correction
    with fitz.open(stream=out_pdf, filetype="pdf") as doc:
        rect = doc[0].rect
        assert rect.height > rect.width


def test_affidavit_and_zip_enforce_byte_limit():
    aff = pdf_engine.build_affidavit_pdf(
        canonical_name="Rajesh Krishna Kulkarni",
        name_variants=[
            {"doc_label": "PAN", "language": "English", "name_roman_or_en": "R. K. KULKARNI"},
            {"doc_label": "Income Cert", "language": "Hindi", "name_roman_or_en": "Rajesh Krishna Kulkarni"},
        ],
        pan_or_id="ABCDE1234F",
        portal_name="Education loan / Co-applicant KYC",
        statement_text="I, Rajesh Krishna Kulkarni, declare that the names refer to me.",
        today_str="25/12/2026",
    )
    assert len(aff) <= 200 * 1024
    zbytes = pdf_engine.build_packet_zip([("05_Affidavit.pdf", aff)], max_kb=200)
    with zipfile.ZipFile(io.BytesIO(zbytes)) as zf:
        assert zf.namelist() == ["05_Affidavit.pdf"]

    with pytest.raises(ValueError, match="exceeds 1 KB limit"):
        pdf_engine.build_packet_zip([("oversize.pdf", b"x" * 2048)], max_kb=1)


def test_indic_language_detection_and_html_table_stripping():
    assert detect_indic_language("महाराष्ट्र राज्य विद्युत वितरण कंपनी मर्यादित ग्राहकाचे नाव")[0] == "mr-IN"
    assert detect_indic_language("आय प्रमाण पत्र उत्तर प्रदेश शासन जारी दिनांक 12/11/2026 वार्षिक आय")[0] == "hi-IN"
    assert detect_indic_language("தமிழ்நாடு மின் உற்பத்தி மற்றும் பகிர்மான கழகம்")[0] == "ta-IN"
    assert detect_indic_language("INCOME TAX DEPARTMENT PERMANENT ACCOUNT NUMBER")[0] == "en-IN"

    table_html = "<table><tr><td>ग्राहक नाव</td><td>राजेश कृ. कुलकर्णी</td></tr><tr><td>बिल दिनांक</td><td>१०/१२/२०२६</td></tr></table>"
    plain = _strip_html_table_to_lines(table_html)
    assert "ग्राहक नाव: राजेश कृ. कुलकर्णी" in plain
    assert "बिल दिनांक: १०/१२/२०२६" in plain
    assert "<td" not in plain
