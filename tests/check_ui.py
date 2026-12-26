"""Playwright E2E browser verification + wide/narrow captures for Folio v3 Editorial Broadsheet & Endpaper."""
from __future__ import annotations

import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path

import httpx
from playwright.sync_api import sync_playwright

ROOT = Path(__file__).resolve().parent.parent
PORT = 8769
BASE_URL = f"http://127.0.0.1:{PORT}"
CAP_DIR = Path(os.environ.get("CAPTURE_DIR", ROOT / ".ui_captures"))


def wait_for_server(url: str, timeout_s: float = 12.0) -> None:
    t0 = time.perf_counter()
    while time.perf_counter() - t0 < timeout_s:
        try:
            if httpx.get(f"{url}/api/health", timeout=1.5).status_code == 200:
                return
        except Exception:
            pass
        time.sleep(0.25)
    raise RuntimeError(f"Server did not start at {url}")


def main() -> None:
    CAP_DIR.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory() as td:
        env = dict(os.environ)
        env["FOLIO_DATA_DIR"] = str(Path(td) / "data")
        env["FOLIO_MEMORY_DIR"] = str(Path(td) / "ReadingMemory")
        proc = subprocess.Popen(
            [sys.executable, "-m", "uvicorn", "app:app", "--host", "127.0.0.1", "--port", str(PORT)],
            cwd=str(ROOT),
            env=env,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )
        console_errors: list[str] = []
        page_errors: list[str] = []

        try:
            wait_for_server(BASE_URL)
            with sync_playwright() as p:
                browser = p.chromium.launch(channel="chrome")

                # 1. Desktop 1440x960 flow
                page = browser.new_page(viewport={"width": 1440, "height": 960})
                page.on("console", lambda m: console_errors.append(m.text) if m.type == "error" else None)
                page.on("pageerror", lambda err: page_errors.append(str(err)))

                page.goto(BASE_URL, wait_until="networkidle")
                page.wait_for_selector(".book-card", timeout=15000)
                page.wait_for_timeout(450)
                assert not page.evaluate("document.documentElement.scrollWidth > window.innerWidth"), "Desktop horizontal overflow"

                # Frame 1: Broadsheet Desk + 6-book balanced shelf
                page.screenshot(path=str(CAP_DIR / "folio_v3_01_shelf.png"))

                # Run recommendation -> Unboxed Broadsheet Feature Spread
                page.fill("#promptInput", "20 minutes, tired, clear intuition on RLHF and reward hacking")
                page.click("#promptBtn")
                page.wait_for_selector(".broadsheet-pick", timeout=20000)
                page.screenshot(path=str(CAP_DIR / "folio_v3_02_recommend.png"))

                # Open recommended chapter into Quiet Reading Room + toggle Inline Editorial Headnote
                page.click('.broadsheet-pick [data-open-ch]')
                page.wait_for_selector(".page-sheet", timeout=10000)
                page.wait_for_function("document.querySelector('.page-sheet')?.complete && document.querySelector('.page-sheet')?.naturalWidth > 0")
                page.click("#contextBtn")
                page.wait_for_selector(".headnote-beats .beat-line", timeout=20000)
                page.screenshot(path=str(CAP_DIR / "folio_v3_03_reader.png"))

                # Close book onto Full-Plane Archival Endpaper + capture input + grade recall
                page.click("#finishRecallBtn")
                page.wait_for_selector("#recallText")
                page.screenshot(path=str(CAP_DIR / "folio_v3_04a_recall_input.png"))
                page.fill(
                    "#recallText",
                    "RLHF uses pairwise human preferences to train a reward model and adds a KL penalty so the policy does not game the proxy reward.",
                )
                page.click("#gradeRecallBtn")
                page.wait_for_selector(".endpaper-colophon", timeout=35000)
                page.screenshot(path=str(CAP_DIR / "folio_v3_04_recall.png"))
                page.click("#doneRecallBtn")

                # Verify filtered items audit view
                page.click('[data-shelf="filtered"]')
                page.wait_for_selector(".quiet-row")

                # 2. Mobile 390x844
                mob = browser.new_page(viewport={"width": 390, "height": 844})
                mob.on("console", lambda m: console_errors.append(m.text) if m.type == "error" else None)
                mob.on("pageerror", lambda err: page_errors.append(str(err)))
                mob.goto(BASE_URL, wait_until="networkidle")
                mob.wait_for_selector(".book-card", timeout=15000)
                mob.wait_for_timeout(350)
                assert not mob.evaluate("document.documentElement.scrollWidth > window.innerWidth"), "Mobile horizontal overflow"
                mob.screenshot(path=str(CAP_DIR / "folio_v3_05_mobile.png"))

                browser.close()

            assert not console_errors, f"Console errors: {console_errors}"
            assert not page_errors, f"Page errors: {page_errors}"
            print(f"Folio v3 UI E2E PASSED (1440x960 + 390x844, 0 console errors). Captures in {CAP_DIR}")
        finally:
            proc.terminate()
            try:
                proc.wait(timeout=4)
            except subprocess.TimeoutExpired:
                proc.kill()


if __name__ == "__main__":
    main()
