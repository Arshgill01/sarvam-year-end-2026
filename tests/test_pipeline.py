"""API and pipeline integration tests for hardened Packet Finisher."""
from __future__ import annotations

import io
import zipfile

from fastapi.testclient import TestClient

import app as app_mod
import pipeline

client = TestClient(app_mod.app)


def test_health_and_contracts_endpoints():
    r = client.get("/api/health")
    assert r.status_code == 200
    body = r.json()
    assert body["status"] == "ok"
    assert body["samples_present"] is True
    assert body["five_lang_samples_present"] is True
    assert len(body["contracts"]) == 3


def test_custom_portal_rule_compiler_offline(monkeypatch):
    monkeypatch.delenv("SARVAM_API_KEY", raising=False)
    r = client.post(
        "/api/contract/compile",
        json={"requirements_text": "PAN ID PDF <= 90 KB; Electricity bill under 140 KB within 90 days; Income certificate <= 180 KB"},
    )
    assert r.status_code == 200
    c = r.json()["contract"]
    assert len(c["slots"]) == 3
    assert c["slots"][0]["max_kb"] == 90
    assert c["slots"][1]["max_age_days"] == 90


def test_sample_heterogeneous_caps_repack_and_five_lang_bundle():
    # 1. Default SBI Education Loan preset (100 KB PAN, 150 KB Marathi bill, 200 KB Hindi/Fee)
    r = client.post("/api/sample", json={"contract_id": "sbi_education_loan", "live": False, "bundle": "default"})
    assert r.status_code == 200
    data = r.json()
    assert len(data["documents"]) == 4
    assert len(data["excluded"]) == 1
    for doc in data["documents"]:
        assert doc["size_kb"] <= doc["max_kb"]
        assert doc["ocr_verification"]["verified"] is True

    sid = data["session_id"]

    # 2. Re-pack doc_1 under an even tighter 70 KB cap
    rr = client.post(f"/api/sessions/{sid}/reassign", json={"doc_id": "doc_1", "slot_id": "pan_card", "max_kb": 70})
    assert rr.status_code == 200
    d1 = next(d for d in rr.json()["documents"] if d["id"] == "doc_1")
    assert d1["max_kb"] == 70
    assert d1["size_kb"] <= 70.0

    # 3. Confirm affidavit & inspect ZIP enforcing per-slot byte budgets
    r2 = client.post(f"/api/sessions/{sid}/decision", json={"decision": "include"})
    assert r2.status_code == 200
    rz = client.get(f"/api/sessions/{sid}/zip")
    assert rz.status_code == 200
    with zipfile.ZipFile(io.BytesIO(rz.content)) as zf:
        assert "99_One_and_Same_Person_Affidavit_Draft.pdf" in zf.namelist()
        assert "00_Packet_Audit_Report.pdf" in zf.namelist()
        for name in zf.namelist():
            assert zf.read(name).startswith(b"%PDF-")

    # 4. Five-language sample bundle (HI + MR + TA + KN + BN + EN)
    r5 = client.post("/api/sample", json={"contract_id": "sbi_education_loan", "live": False, "bundle": "five_lang"})
    assert r5.status_code == 200
    langs = {d["language_code"] for d in r5.json()["documents"]} | {e["language_code"] for e in r5.json()["excluded"]}
    assert {"en-IN", "hi-IN", "mr-IN", "ta-IN", "kn-IN", "bn-IN"}.issubset(langs)


def test_custom_upload_without_key_returns_clear_error(monkeypatch):
    monkeypatch.delenv("SARVAM_API_KEY", raising=False)
    r = client.post("/api/process", files=[("files", ("bill.jpg", b"fake", "image/jpeg"))])
    assert r.status_code == 400
    assert "SARVAM_API_KEY" in r.json()["detail"]


def test_parse_indian_date_handles_devanagari():
    d = pipeline.parse_indian_date("बिल दिनांक: १०/१२/२०२६")
    assert d is not None and (d.day, d.month, d.year) == (10, 12, 2026)


def test_closed_loop_ocr_withholds_verified_flag_when_tokens_degrade():
    """Verify honest failure handling: partial post-compression OCR survival MUST NOT set verified=True."""
    import asyncio
    from pathlib import Path

    class _FakeDegradedSarvam:
        def __init__(self):
            self.calls = 0

        async def parse_file(self, http, file_bytes, filename, mime_type, language="en-IN"):
            self.calls += 1
            # Pass 1 (color) loses both PAN and date; Pass 2 (grayscale retry) recovers PAN but still misses date
            if self.calls == 1:
                return {"plain_text": "KULKARNI"}
            return {"plain_text": "ABCDE1234F KULKARNI"}

    samples = Path(__file__).resolve().parent.parent / "samples"
    marathi = (samples / "marathi_bill_sideways.jpg").read_bytes()
    fake = _FakeDegradedSarvam()
    _, _, ocr_ver = asyncio.run(
        pipeline._compress_and_verify_ocr(
            sarvam=fake,
            http=None,
            raw_bytes=marathi,
            is_pdf=False,
            max_kb=100,
            rotation_cw=270,
            crop_norm=(0.04, 0.03, 0.95, 0.43),
            output_format="pdf",
            annexure_pdf=None,
            critical_tokens=["ABCDE1234F", "KULKARNI", "10/12/2026"],
            lang_code="mr-IN",
            verify_ocr=True,
        )
    )
    assert fake.calls == 2  # automatically escalated to grayscale_adaptive
    assert ocr_ver["escalated"] is True
    assert ocr_ver["survived"] == 2 and ocr_ver["total"] == 3
    assert ocr_ver["verified"] is False
    assert ocr_ver["needs_legibility_review"] is True

