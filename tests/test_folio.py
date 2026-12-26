"""Unit & API integration tests for Folio (library indexing, duplicate detection, chapter rendering, recall & Markdown export)."""
from __future__ import annotations

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

import app as app_mod
import library as lib_mod
import make_demo_library


@pytest.fixture()
def isolated_client(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> TestClient:
    monkeypatch.delenv("SARVAM_API_KEY", raising=False)
    store = lib_mod.LibraryStore(data_dir=tmp_path / "folio_data", memory_dir=tmp_path / "ReadingMemory")
    monkeypatch.setattr(app_mod, "_store", store)
    return TestClient(app_mod.app)


def test_demo_library_generation_includes_scanned_book_decoys_and_duplicate():
    demo = make_demo_library.ensure_demo_library()
    pdfs = list(demo.glob("*.pdf"))
    assert len(pdfs) == 10
    assert (demo / "CamScanner_04_focus_essays.pdf").is_file()
    assert (demo / "sys_notes_final (1).pdf").is_file()
    assert (demo / "Seating_Plan_CS201_Midsem.pdf").is_file()


def test_initial_library_scan_separates_books_decoys_and_duplicates(isolated_client: TestClient):
    r = isolated_client.get("/api/library")
    assert r.status_code == 200
    data = r.json()
    assert len(data["books"]) == 6
    assert len(data["filtered"]) == 3
    assert len(data["duplicates"]) == 1
    assert data["featured"] and data["featured"]["pick"]["book_title"]

    # Verify real page-1 cover image serves cleanly
    first_book = data["books"][0]
    cov = isolated_client.get(first_book["cover_url"])
    assert cov.status_code == 200
    assert cov.content[:2] == b"\xff\xd8"

    # Verify high-DPI single-page PNG renders cleanly
    pg = isolated_client.get(f"/api/books/{first_book['id']}/page/1")
    assert pg.status_code == 200
    assert pg.content[:8] == b"\x89PNG\r\n\x1a\n"


def test_recommend_chapter_recap_reflow_and_recall_markdown_export(isolated_client: TestClient):
    lib = isolated_client.get("/api/library").json()
    rec = isolated_client.post(
        "/api/recommend",
        json={"intent": "I have 15 minutes and want something clear about RLHF reward hacking and KL penalty"},
    )
    assert rec.status_code == 200
    picks = rec.json()["picks"]
    assert len(picks) >= 1
    top = picks[0]
    assert "Reinforcement Learning" in top["book_title"]

    # Previously On recap
    rcp = isolated_client.post(f"/api/chapters/{top['id']}/recap")
    assert rcp.status_code == 200
    assert len(rcp.json()["bullets"]) >= 1

    # Clean Text reflow
    ref = isolated_client.post(f"/api/chapters/{top['id']}/reflow")
    assert ref.status_code == 200
    assert len(ref.json()["markdown"]) > 80

    # Closed-book Recall Lock + Markdown export for Obsidian/Neovim
    ev = isolated_client.post(
        "/api/recall",
        json={
            "chapter_id": top["id"],
            "transcript": "RLHF trains a reward model from pairwise comparisons and adds a KL penalty so the policy does not reward hack the proxy score.",
            "input_mode": "text",
        },
    )
    assert ev.status_code == 200
    body = ev.json()
    assert 0.0 <= body["depth_score"] <= 4.0
    assert body["next_review_days"] >= 1
    assert body["missed"] and isinstance(body["missed"][0].get("rects"), list)
    assert len(body["missed"][0]["rects"]) >= 1
    md_path = Path(body["md_path"])
    assert md_path.is_file()
    md_text = md_path.read_text(encoding="utf-8")
    assert "source_pdf:" in md_text
    assert "RLHF trains a reward model" in md_text
    assert len(body["library"]["recalls"]) == 1


def test_override_rescues_filtered_item_and_fsrs_interval_scales(isolated_client: TestClient):
    lib = isolated_client.get("/api/library").json()
    decoy_id = lib["filtered"][0]["id"]
    r2 = isolated_client.post(f"/api/books/{decoy_id}/override", json={"override": "book"})
    assert r2.status_code == 200
    assert len(r2.json()["books"]) == 7
    assert len(r2.json()["filtered"]) == 2

    # FSRS-lite interval sanity
    assert lib_mod.compute_next_interval_days(1.0, False, 5) == 1
    assert lib_mod.compute_next_interval_days(3.6, True, 5) == 1
    assert lib_mod.compute_next_interval_days(3.7, False, 4) >= 10


def test_astra_audit_regressions_toc_skip_offtopic_recall_and_rescan_persistence(isolated_client: TestClient):
    """Regression suite for the concrete bugs caught in Astra's core audit."""
    lib = isolated_client.get("/api/library").json()
    med = next(b for b in lib["books"] if "Meditations" in b["title"])
    store = app_mod._store
    assert store is not None

    # 1. 105B TOC anchor matcher must skip the Contents page (p. 2) and anchor chapters strictly on pp. 3 and 5
    chs = store._build_chapters_for_doc(
        med["id"],
        Path(med["path"]),
        toc_raw=[],
        extracted_chapters=[
            {"title": "Book II: On Waking Up & Avoiding Distraction", "printed_page": 3},
            {"title": "Book IV: The Inner Citadel & Eliminating Non-Essentials", "printed_page": 5},
        ],
    )
    assert [c["start_page"] for c in chs] == [3, 5]

    # 2. Off-topic recall must NOT fabricate positive praise
    rlhf = next(b for b in lib["books"] if "Reinforcement Learning" in b["title"])
    rlhf_full = isolated_client.get(f"/api/books/{rlhf['id']}").json()
    ch2 = rlhf_full["chapters"][1]
    bad = isolated_client.post(
        "/api/recall",
        json={"chapter_id": ch2["id"], "transcript": "Zeppelins orbit Jupiter annually with purple umbrellas.", "input_mode": "text"},
    )
    assert bad.status_code == 200
    bad_body = bad.json()
    assert bad_body["depth_score"] < 1.0
    assert bad_body["nailed"] == []
    assert "missed" in bad_body["headline"].lower()

    # 3. Reading progress & scheduled review persist across rescanning the same folder
    pr = isolated_client.post(f"/api/chapters/{ch2['id']}/progress", json={"page": ch2["end_page"]})
    assert pr.status_code == 200
    assert pr.json()["last_read_page"] == ch2["end_page"]

    rescan = isolated_client.post("/api/scan", json={"preset": "demo", "clear_existing": True})
    assert rescan.status_code == 200
    rlhf_after = isolated_client.get(f"/api/books/{rlhf['id']}").json()
    ch2_after = next(c for c in rlhf_after["chapters"] if c["id"] == ch2["id"])
    assert ch2_after["last_read_page"] == ch2["end_page"]
    assert ch2_after["next_review_at"] is not None
