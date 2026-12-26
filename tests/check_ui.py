"""Playwright E2E browser verification + desktop/mobile captures for live Folio v5 (Illustrated Literary Edition)."""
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

                # 1. Desktop 1440x960 full live journey
                page = browser.new_page(viewport={"width": 1440, "height": 960})
                page.on("console", lambda m: console_errors.append(m.text) if m.type == "error" else None)
                page.on("pageerror", lambda err: page_errors.append(str(err)))

                page.goto(BASE_URL, wait_until="networkidle")
                page.wait_for_selector(".book", timeout=15000)
                page.wait_for_timeout(450)
                assert not page.evaluate("document.documentElement.scrollWidth > window.innerWidth"), "Desktop horizontal overflow"

                # Frame 1: Illustrated Hero + 6-book shelf
                page.screenshot(path=str(CAP_DIR / "folio_v5_01_shelf.png"))

                # Run live Sarvam Prism mood match + 105B curiosity hook
                page.fill("#moodInput", "Tired, 20 min on RLHF and reward hacking")
                page.press("#moodInput", "Enter")
                page.wait_for_selector(".hero.matched", timeout=25000)
                page.wait_for_timeout(250)
                page.screenshot(path=str(CAP_DIR / "folio_v5_02_recommend.png"))

                # Open matched chapter into Reader with oval vignette + live 105B Previously recap
                page.click("#heroReadBtn")
                page.wait_for_selector(".page-sheet", timeout=10000)
                page.wait_for_function("document.querySelector('.page-sheet')?.complete && document.querySelector('.page-sheet')?.naturalWidth > 0")
                page.wait_for_selector("aside.recap p:not(.recap-loading)", timeout=25000)
                page.wait_for_timeout(300)
                page.screenshot(path=str(CAP_DIR / "folio_v5_03_reader.png"))

                # Open 60s ruled recall sheet over misty horizon
                page.click("#openRecallBtn")
                page.wait_for_selector("#recallText")
                page.wait_for_timeout(250)
                page.screenshot(path=str(CAP_DIR / "folio_v5_04a_recall_input.png"))

                # Submit recall -> live Prism depth + 105B reflection + PyMuPDF highlight rects
                page.fill(
                    "#recallText",
                    "The model starts from a supervised policy. A KL penalty keeps it close to that starting point while it learns to earn a higher reward.",
                )
                page.click("#checkRecallBtn")
                page.wait_for_selector(".review .evidence", timeout=35000)
                if page.locator(".clip-img").count() > 0:
                    page.wait_for_function("document.querySelector('.clip-img')?.complete && document.querySelector('.clip-img')?.naturalWidth > 0")
                page.wait_for_timeout(300)
                page.screenshot(path=str(CAP_DIR / "folio_v5_04_recall.png"))

                # Switch to second missed detail if present to verify highlight toggle
                if page.locator('[data-gap="1"]').count() > 0:
                    page.click('[data-gap="1"]')
                    page.wait_for_timeout(250)

                page.click("#doneLibBtn")
                page.wait_for_selector(".book")

                # Verify Reading folder dialog shows filtered decoys & duplicates cleanly
                page.click("#folderBtn")
                page.wait_for_selector(".audit-row")
                page.click("#dlgCloseBtn")

                # 2. Mobile 390x844
                mob = browser.new_page(viewport={"width": 390, "height": 844})
                mob.on("console", lambda m: console_errors.append(m.text) if m.type == "error" else None)
                mob.on("pageerror", lambda err: page_errors.append(str(err)))
                mob.goto(BASE_URL, wait_until="networkidle")
                mob.wait_for_selector(".book", timeout=15000)
                mob.wait_for_timeout(400)
                assert not mob.evaluate("document.documentElement.scrollWidth > window.innerWidth"), "Mobile horizontal overflow"
                mob.screenshot(path=str(CAP_DIR / "folio_v5_05_mobile.png"))

                browser.close()

            assert not console_errors, f"Console errors: {console_errors}"
            assert not page_errors, f"Page errors: {page_errors}"
            print(f"Folio v5 UI E2E PASSED (1440x960 + 390x844, 0 console errors). Captures in {CAP_DIR}")
        finally:
            proc.terminate()
            try:
                proc.wait(timeout=4)
            except subprocess.TimeoutExpired:
                proc.kill()


if __name__ == "__main__":
    main()
