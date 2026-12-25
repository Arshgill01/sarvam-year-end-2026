"""Playwright end-to-end browser verification + wide/narrow ui-craft screenshot capture."""
from __future__ import annotations

import os
import subprocess
import sys
import time
from pathlib import Path

import httpx
from playwright.sync_api import sync_playwright

ROOT = Path(__file__).resolve().parent.parent
PORT = 8765
BASE_URL = f"http://127.0.0.1:{PORT}"
CAP_DIR = Path(os.environ.get("CAPTURE_DIR", ROOT / ".ui_captures"))


def wait_for_server(url: str, timeout_s: float = 12.0) -> None:
    t0 = time.perf_counter()
    while time.perf_counter() - t0 < timeout_s:
        try:
            r = httpx.get(f"{url}/api/health", timeout=1.5)
            if r.status_code == 200:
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

            # Verify no horizontal overflow on desktop
            overflow = page.evaluate("document.documentElement.scrollWidth > window.innerWidth")
            assert not overflow, "Desktop layout has horizontal overflow"

            # Capture Frame 1: Initial Final Review screen (for blind ui-craft review)
            page.screenshot(path=str(CAP_DIR / "wide_01_review.png"))

            # Test clicking Compare originals -> Deskewed scans & EN drafts
            page.click("#viewMenuBtn")
            page.click('[data-view="originals"]')
            page.wait_for_selector(".compare-grid img")
            page.screenshot(path=str(CAP_DIR / "wide_02_originals.png"))

            # Test footer click -> Excluded expired Tamil bill
            page.click("#footExcludedBtn")
            page.wait_for_selector("text=Over 90 days old")
            page.screenshot(path=str(CAP_DIR / "wide_03_excluded.png"))

            # Return to fan view and confirm affidavit
            page.click("#viewMenuBtn")
            page.click('[data-view="fan"]')
            page.click("#confirmAffidavitBtn")
            page.wait_for_selector("#downloadZipBtn", timeout=5000)
            page.screenshot(path=str(CAP_DIR / "wide_04_ready.png"))

            # Verify real ZIP download works from browser link
            href = page.get_attribute("#downloadZipBtn", "href")
            zr = httpx.get(f"{BASE_URL}{href}")
            assert zr.status_code == 200 and zr.content[:2] == b"PK"

            # Verify recovery path ('Change affidavit decision' -> 'These are different people')
            page.click("#reopenReviewBtn")
            page.wait_for_selector("#differentPeopleBtn")
            page.click("#differentPeopleBtn")
            page.wait_for_selector("text=Affidavit withheld.")
            page.screenshot(path=str(CAP_DIR / "wide_05_different.png"))

            # 2. Narrow mobile 390x844 check
            mob = browser.new_page(viewport={"width": 390, "height": 844})
            mob.on("console", lambda m: console_errors.append(m.text) if m.type == "error" else None)
            mob.on("pageerror", lambda err: page_errors.append(str(err)))
            mob.goto(BASE_URL, wait_until="networkidle")
            mob.wait_for_selector("#confirmAffidavitBtn", timeout=10000)
            mob_overflow = mob.evaluate("document.documentElement.scrollWidth > window.innerWidth")
            assert not mob_overflow, "Mobile 390px layout has horizontal overflow"
            mob.screenshot(path=str(CAP_DIR / "narrow_01_review.png"))

            browser.close()

        assert not console_errors, f"Console errors: {console_errors}"
        assert not page_errors, f"Page errors: {page_errors}"
        print(f"UI E2E PASSED (desktop 1440x960 + mobile 390x844, 0 console errors). Captures in {CAP_DIR}")
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=4)
        except subprocess.TimeoutExpired:
            proc.kill()


if __name__ == "__main__":
    main()
