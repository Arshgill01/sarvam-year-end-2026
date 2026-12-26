"""Playwright E2E browser verification + wide/narrow captures for minimal physical document desk."""
from __future__ import annotations

import os
import subprocess
import sys
import time
from pathlib import Path

import httpx
from playwright.sync_api import sync_playwright

ROOT = Path(__file__).resolve().parent.parent
PORT = 8767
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
    proc = subprocess.Popen(
        [sys.executable, "-m", "uvicorn", "app:app", "--host", "127.0.0.1", "--port", str(PORT)],
        cwd=str(ROOT),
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
            page.wait_for_selector("#confirmAffidavitBtn", timeout=10000)
            assert not page.evaluate("document.documentElement.scrollWidth > window.innerWidth"), "Desktop horizontal overflow"

            # Frame 1: Initial raw physical scans + declaration sheet
            page.screenshot(path=str(CAP_DIR / "v3_wide_01_review.png"))

            # Switch synchronized viewer to Marathi electricity bill via filmstrip, then open full repack inspection
            page.click('.film-tab[data-focus-scan="doc_4"]')
            page.wait_for_selector('.viewer-sheet[data-open-doc="doc_4"] .bbox-hl')
            page.click('.viewer-inspect[data-open-doc="doc_4"]')
            page.wait_for_selector(".sheet-frame img")
            page.wait_for_selector(".sheet-frame .bbox-hl")
            page.wait_for_selector(".token-line")
            page.wait_for_selector("[data-back-affidavit]")
            page.screenshot(path=str(CAP_DIR / "v3_wide_02_doc_sheet.png"))

            # Test Repack under tighter cap (95 KB)
            page.fill("#capInput", "95")
            page.click("#repackBtn")
            page.wait_for_selector('[data-sel="doc_4"] .r-sub:has-text("/95K")', timeout=5000)

            # Toggle English draft view on Marathi bill
            page.click('[data-sm="draft"]')
            page.wait_for_selector(".draft-paper")

            # Inspect excluded expired Tamil bill
            page.click('[data-sel="exc_1"]')
            page.wait_for_selector("text=Excluded")

            # Return via inline back button to Affidavit, confirm -> download real ZIP via single header CTA
            page.click("[data-back-affidavit]")
            page.click("#confirmAffidavitBtn")
            page.wait_for_selector("#reopenReviewBtn", timeout=5000)
            page.screenshot(path=str(CAP_DIR / "v3_wide_03_confirmed.png"))

            href = page.get_attribute("#headerZipBtn", "href")
            zr = httpx.get(f"{BASE_URL}{href}")
            assert zr.status_code == 200 and zr.content[:2] == b"PK"

            # Open portal rules popover
            page.click("#contractBtn")
            page.wait_for_selector("#contractPopover.open")
            page.screenshot(path=str(CAP_DIR / "v3_wide_04_popover.png"))

            # 2. Mobile 390x844
            mob = browser.new_page(viewport={"width": 390, "height": 844})
            mob.on("console", lambda m: console_errors.append(m.text) if m.type == "error" else None)
            mob.on("pageerror", lambda err: page_errors.append(str(err)))
            mob.goto(BASE_URL, wait_until="networkidle")
            mob.wait_for_selector("#confirmAffidavitBtn", timeout=10000)
            assert not mob.evaluate("document.documentElement.scrollWidth > window.innerWidth"), "Mobile horizontal overflow"
            mob.screenshot(path=str(CAP_DIR / "v3_narrow_01_review.png"))

            browser.close()

        assert not console_errors, f"Console errors: {console_errors}"
        assert not page_errors, f"Page errors: {page_errors}"
        print(f"UI v3 E2E PASSED (1440x960 + 390x844, 0 console errors). Captures in {CAP_DIR}")
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=4)
        except subprocess.TimeoutExpired:
            proc.kill()


if __name__ == "__main__":
    main()
