"""API and pipeline integration tests for Packet Finisher."""
from __future__ import annotations

import io
import zipfile

from fastapi.testclient import TestClient

import app as app_mod
import pipeline

client = TestClient(app_mod.app)


def test_health_endpoint():
    r = client.get("/api/health")
    assert r.status_code == 200
    body = r.json()
    assert body["status"] == "ok"
    assert body["samples_present"] is True


def test_sample_replay_decision_and_zip_download():
    r = client.post("/api/sample?live=false")
    assert r.status_code == 200
    data = r.json()
    assert data["mode"] == "offline_sample_trace"
    assert data["affidavit_decision"] == "pending"
    assert len(data["documents"]) == 4
    assert len(data["excluded"]) == 1
    assert data["excluded"][0]["language_code"] == "ta-IN"
    for doc in data["documents"]:
        assert doc["size_kb"] <= 200.0

    sid = data["session_id"]

    # Confirm affidavit -> should add 05_One_and_Same_Person_Affidavit_Draft.pdf
    r2 = client.post(f"/api/sessions/{sid}/decision", json={"decision": "include"})
    assert r2.status_code == 200
    d2 = r2.json()
    assert d2["affidavit_decision"] == "include"

    # Download ZIP and verify EVERY PDF inside is valid and <= 200 KB
    rz = client.get(f"/api/sessions/{sid}/zip")
    assert rz.status_code == 200
    assert rz.headers["content-type"] == "application/zip"
    with zipfile.ZipFile(io.BytesIO(rz.content)) as zf:
        names = zf.namelist()
        assert "00_Packet_Audit_Report.pdf" in names
        assert "05_One_and_Same_Person_Affidavit_Draft.pdf" in names
        assert len(names) == 6
        for name in names:
            raw = zf.read(name)
            assert raw.startswith(b"%PDF-")
            assert len(raw) <= 200 * 1024

    # Inline PDF preview works
    rp = client.get(f"/api/sessions/{sid}/pdf/05_One_and_Same_Person_Affidavit_Draft.pdf")
    assert rp.status_code == 200
    assert rp.content.startswith(b"%PDF-")

    # Flip to 'different_people' -> affidavit MUST be removed from ZIP
    r3 = client.post(f"/api/sessions/{sid}/decision", json={"decision": "different_people"})
    assert r3.status_code == 200
    rz2 = client.get(f"/api/sessions/{sid}/zip")
    with zipfile.ZipFile(io.BytesIO(rz2.content)) as zf:
        assert "05_One_and_Same_Person_Affidavit_Draft.pdf" not in zf.namelist()


def test_custom_upload_without_key_returns_clear_error(monkeypatch):
    monkeypatch.delenv("SARVAM_API_KEY", raising=False)
    r = client.post(
        "/api/process",
        files=[("files", ("bill.jpg", b"fakejpeg", "image/jpeg"))],
    )
    assert r.status_code == 400
    assert "SARVAM_API_KEY" in r.json()["detail"]


def test_parse_indian_date_handles_devanagari():
    d = pipeline.parse_indian_date("बिल दिनांक: १०/१२/२०२६")
    assert d is not None
    assert (d.day, d.month, d.year) == (10, 12, 2026)
