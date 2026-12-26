"""Unit tests for Vision-guided cropping, adaptive compression, OCR survival checks, and ZIP budgets."""
from __future__ import annotations

import io
import zipfile
from pathlib import Path

import pymupdf as fitz
import pytest
from PIL import Image

import contracts
import pdf_engine
from sarvam_client import _strip_html_table_to_lines, detect_indic_language

SAMPLES = Path(__file__).resolve().parent.parent / "samples"


def test_split_pdf_pages_extracts_exact_single_pages():
    raw = (SAMPLES / "merged_cybercafe_scan.pdf").read_bytes()
    assert pdf_engine.pdf_page_count(raw) == 3
    for pno in (1, 2, 3):
        assert pdf_engine.pdf_page_count(pdf_engine.split_pdf_pages(raw, [pno])) == 1


def test_deskew_rotation_cw_restores_portrait_orientation():
    im_portrait = Image.new("RGB", (400, 600), color=(240, 240, 240))
    assert pdf_engine.deskew_pil_image(im_portrait.rotate(-90, expand=True), rotation_cw=270).size == (400, 600)
    assert pdf_engine.deskew_pil_image(im_portrait.rotate(90, expand=True), rotation_cw=90).size == (400, 600)
    assert pdf_engine.deskew_pil_image(im_portrait, rotation_cw=180).size == (400, 600)


def test_fine_deskew_straightens_tilted_marathi_scan_and_preserves_straight_image():
    marathi = Image.open(SAMPLES / "marathi_bill_sideways.jpg")
    upright = pdf_engine.deskew_pil_image(marathi, rotation_cw=270)
    cropped = pdf_engine._apply_crop_norm(upright, (0.04, 0.03, 0.95, 0.43))
    straight, angle = pdf_engine.fine_deskew_image(cropped)
    assert straight.size == cropped.size
    assert abs(angle) >= 1.0  # detects the ~2° handheld camera tilt

    # Re-running fine_deskew_image on the straightened scan should report ~0°
    _, residual = pdf_engine.fine_deskew_image(straight)
    assert abs(residual) <= 0.4


def test_vision_crop_and_bbox_remapping():
    blocks = [
        {"block_id": "b1", "text": "Header", "bbox_norm": [0.10, 0.05, 0.90, 0.15]},
        {"block_id": "b2", "text": "Table", "bbox_norm": [0.10, 0.15, 0.90, 0.40]},
    ]
    crop = pdf_engine.compute_content_crop_norm(blocks, pad=0.05)
    assert crop is not None
    assert crop[3] < 0.50  # trimmed dead bottom half!
    remapped = pdf_engine.remap_blocks_after_crop(blocks, crop)
    assert len(remapped) == 2
    assert remapped[1]["bbox_norm"][3] > 0.80  # fills cropped frame cleanly


def test_compress_marathi_under_tight_100kb_with_grayscale_adaptive():
    img_bytes = (SAMPLES / "marathi_bill_sideways.jpg").read_bytes()
    crop = (0.04, 0.03, 0.95, 0.43)
    out_pdf, meta = pdf_engine.compress_to_under_kb(
        img_bytes,
        is_pdf=False,
        max_kb=100,
        rotation_cw=270,
        crop_norm=crop,
        strategy="grayscale_adaptive",
    )
    assert len(out_pdf) <= 100 * 1024
    assert meta["vision_cropped"] is True
    assert meta["strategy"] == "grayscale_adaptive"
    assert meta["kb"] <= 100.0


def test_critical_token_survival_normalizes_indic_numerals():
    ocr_text = "ग्राहक क्रमांक: १७००२९४८५६१२\nग्राहकाचे नाव: राजेश कृ. कुलकर्णी\nदेयक दिनांक: १०/१२/२०२६\nदेय रक्कम: ₹२,३४०/-"
    res = pdf_engine.check_critical_token_survival(["170029485612", "कुलकर्णी", "10/12/2026", "2340"], ocr_text)
    assert res["all_survived"] is True
    assert res["survived"] == 4 and res["total"] == 4

    res_miss = pdf_engine.check_critical_token_survival(["170029485612", "MISSING_TOKEN"], ocr_text)
    assert res_miss["all_survived"] is False
    assert res_miss["survived"] == 1


def test_zip_enforces_per_file_caps():
    aff = pdf_engine.build_affidavit_pdf(
        canonical_name="Rajesh Krishna Kulkarni",
        name_variants=[{"doc_label": "PAN", "language": "English", "name_roman_or_en": "R. K. KULKARNI"}],
        pan_or_id="ABCDE1234F",
        portal_name="Education loan",
        statement_text="I, Rajesh Krishna Kulkarni, declare that the names refer to me.",
        today_str="25/12/2026",
    )
    zbytes = pdf_engine.build_packet_zip([("05_Affidavit.pdf", aff)], slot_caps={"05_Affidavit.pdf": 100})
    with zipfile.ZipFile(io.BytesIO(zbytes)) as zf:
        assert zf.namelist() == ["05_Affidavit.pdf"]

    with pytest.raises(ValueError, match="exceeds 1 KB limit"):
        pdf_engine.build_packet_zip([("oversize.pdf", b"x" * 2048)], slot_caps={"oversize.pdf": 1})


def test_five_indian_scripts_detection_and_offline_contract_compiler():
    assert detect_indic_language("महाराष्ट्र राज्य विद्युत वितरण कंपनी मर्यादित ग्राहकाचे नाव")[0] == "mr-IN"
    assert detect_indic_language("आय प्रमाण पत्र उत्तर प्रदेश शासन जारी दिनांक 12/11/2026 वार्षिक आय")[0] == "hi-IN"
    assert detect_indic_language("தமிழ்நாடு மின் உற்பத்தி மற்றும் பகிர்மான கழகம்")[0] == "ta-IN"
    assert detect_indic_language("ಬೆಂಗಳೂರು ವಿದ್ಯುತ್ ಸರಬರಾಜು ಕಂಪನಿ ನಿಯಮಿತ ಗ್ರಾಹಕರ ಹೆಸರು")[0] == "kn-IN"
    assert detect_indic_language("পশ্চিমবঙ্গ সরকার রাজস্ব বিভাগ আয়ের শংসাপত্র আবেদনকারীর নাম")[0] == "bn-IN"
    assert detect_indic_language("INCOME TAX DEPARTMENT PERMANENT ACCOUNT NUMBER")[0] == "en-IN"

    compiled = contracts.compile_contract_offline(
        "PAN card PDF max 80 KB; Electricity bill under 150 KB within 90 days; Income certificate under 200 KB"
    )
    assert len(compiled["slots"]) == 3
    assert compiled["slots"][0]["max_kb"] == 80
    assert compiled["slots"][1]["max_kb"] == 150
    assert compiled["slots"][1]["max_age_days"] == 90

    plain = _strip_html_table_to_lines("<table><tr><td>ग्राहक नाव</td><td>राजेश कृ. कुलकर्णी</td></tr></table>")
    assert "ग्राहक नाव: राजेश कृ. कुलकर्णी" in plain
