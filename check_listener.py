"""Optional Chrome smoke check. Temporary silent WAVs test behavior only."""

import tempfile
import wave
from pathlib import Path
from playwright.sync_api import sync_playwright, expect

root = Path(__file__).resolve().parent
with tempfile.TemporaryDirectory() as d, sync_playwright() as pw:
    files = []
    for i in (13, 30):
        path = Path(d) / f"private-{i}.wav"
        with wave.open(str(path), "wb") as f:
            f.setparams((1, 2, 8000, 0, "NONE", ""))
            f.writeframes(bytes(10000 + i * 2))
        files.append(str(path))
    b = pw.chromium.launch(channel="chrome", headless=True)
    for w, h in [(360, 720), (1366, 820)]:
        p = b.new_page(viewport={"width": w, "height": h})
        errors, net = [], []
        p.on("pageerror", lambda e: errors.append(str(e)))
        p.on(
            "request",
            lambda req: (
                net.append(req.url) if req.url.startswith(("http:", "https:")) else None
            ),
        )
        p.goto((root / "index.html").as_uri())
        q = p.locator

        def check_width():
            assert p.evaluate("document.documentElement.scrollWidth <= innerWidth")

        check_width()
        for k in ("#a", "#b"):
            q(k).set_input_files(files[0])
        q("form button").click()
        expect(q("#feedback")).to_contain_text("different recording")
        q("#b").set_input_files(files[1])
        q("form button").click()
        expect(q("#answers")).to_be_hidden()
        assert "private-" not in q("body").inner_text()
        expect(q("#play")).to_be_focused()
        check_width()
        p.keyboard.press("Enter")
        p.keyboard.press("Enter")
        expect(q("#play")).to_contain_text("Continue")
        expect(q("#answers")).to_be_hidden()
        p.keyboard.press("Enter")
        expect(q("#answers")).to_be_visible()
        check_width()
        q("#play").click()
        expect(q("#answers")).to_be_visible()
        p.keyboard.press("Tab")
        expect(q("#tickets button").first).to_be_focused()
        p.keyboard.press("Enter")
        expect(q("#result")).to_contain_text("after 2 plays")
        check_width()
        q("#again").click()
        expect(q("#result")).to_be_hidden()
        q("#play").click()
        q("#unsure").click()
        expect(q("#result")).to_contain_text("weren’t sure after 1 play")
        q("#reset").click()
        for k in ("#a", "#b"):
            q(k).set_input_files(
                {"name": k + ".wav", "mimeType": "audio/wav", "buffer": b"wrong"}
            )
        q("form button").click()
        expect(q("#setup")).to_be_visible()
        expect(q("#feedback")).to_contain_text("clip")
        assert not errors and not net, (errors, net)
        print(w, "pass")
        p.close()
    b.close()
