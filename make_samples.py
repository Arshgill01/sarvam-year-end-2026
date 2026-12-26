"""Generate realistic synthetic Indian KYC documents across 5 Indian scripts (HI, MR, TA, KN, BN) + EN."""
from __future__ import annotations

import io
from pathlib import Path

from PIL import Image
from playwright.sync_api import sync_playwright

SAMPLES = Path(__file__).resolve().parent / "samples"
SAMPLES.mkdir(parents=True, exist_ok=True)


def _camera_sim(img: Image.Image, tilt: float = 0.0, side_90: bool = False) -> Image.Image:
    img = img.convert("RGB")
    if tilt:
        img = img.rotate(tilt, expand=True, fillcolor=(236, 232, 224))
    if side_90:
        img = img.rotate(-90, expand=True)
    return img


def generate_extra_language_samples() -> None:
    """Create realistic Kannada (BESCOM) and Bengali (WB Domicile/Income) synthetic fixtures."""
    kannada_html = """<!doctype html><html><head><meta charset="utf-8"></head>
    <body style="margin:0;padding:34px;background:#faf8f2;font-family:'Noto Sans Kannada','Kannada Sangam MN',sans-serif;color:#111;">
    <div style="width:760px;border:2px solid #1e40af;padding:28px 34px;background:#fff;">
      <div style="text-align:center;border-bottom:2px solid #1e40af;padding-bottom:10px;">
        <div style="font-size:20px;font-weight:700;color:#1e3a8a;">ಬೆಂಗಳೂರು ವಿದ್ಯುತ್ ಸರಬರಾಜು ಕಂಪನಿ ನಿಯಮಿತ (BESCOM)</div>
        <div style="font-size:13.5px;">ವಿದ್ಯುತ್ ಬಿಲ್ · ಕೃತಕ ಪರೀಕ್ಷಾ ಮಾದರಿ</div>
      </div>
      <table style="width:100%;border-collapse:collapse;margin-top:18px;font-size:16px;">
        <tr><td style="border:1px solid #555;padding:9px;">ಖಾತೆ ಸಂಖ್ಯೆ (Account ID)</td><td style="border:1px solid #555;padding:9px;"><strong>5541209871</strong></td></tr>
        <tr><td style="border:1px solid #555;padding:9px;">ಗ್ರಾಹಕರ ಹೆಸರು</td><td style="border:1px solid #555;padding:9px;"><strong>ರಾಜೇಶ್ ಕೃ. ಕುಲಕರ್ಣಿ</strong></td></tr>
        <tr><td style="border:1px solid #555;padding:9px;">ವಿಳಾಸ</td><td style="border:1px solid #555;padding:9px;">ಮನೆ ಸಂಖ್ಯೆ 28, ಇಂದಿರಾನಗರ, ಬೆಂಗಳೂರು 560038</td></tr>
        <tr><td style="border:1px solid #555;padding:9px;">ಬಿಲ್ ದಿನಾಂಕ (Bill Date)</td><td style="border:1px solid #555;padding:9px;"><strong>14/12/2026</strong></td></tr>
        <tr><td style="border:1px solid #555;padding:9px;">ಪಾವತಿಸಬೇಕಾದ ಮೊತ್ತ</td><td style="border:1px solid #555;padding:9px;"><strong>₹1,640/-</strong></td></tr>
      </table>
    </div></body></html>"""

    bengali_html = """<!doctype html><html><head><meta charset="utf-8"></head>
    <body style="margin:0;padding:34px;background:#fffdf7;font-family:'Kohinoor Bangla','Bangla Sangam MN',sans-serif;color:#111;">
    <div style="width:760px;border:2px double #222;padding:28px 34px;background:#fff;">
      <div style="text-align:center;border-bottom:2px solid #333;padding-bottom:10px;">
        <div style="font-size:15px;">পশ্চিমবঙ্গ সরকার · রাজস্ব বিভাগ (কৃত্রিম পরীক্ষা নমুনা)</div>
        <h1 style="margin:6px 0 4px;font-size:24px;">আয়ের শংসাপত্র (Income Certificate)</h1>
        <div style="font-size:13px;">সনদ নম্বর: WB-INC-2026-441209 &nbsp;|&nbsp; তারিখ: 20/11/2026</div>
      </div>
      <table style="width:100%;border-collapse:collapse;margin-top:18px;font-size:16px;">
        <tr><td style="border:1px solid #444;padding:9px;">আবেদনকারীর নাম</td><td style="border:1px solid #444;padding:9px;"><strong>রাজেশ কৃষ্ণ কুলকার্নি</strong></td></tr>
        <tr><td style="border:1px solid #444;padding:9px;">বার্ষিক আয়</td><td style="border:1px solid #444;padding:9px;"><strong>₹6,40,000/-</strong></td></tr>
        <tr><td style="border:1px solid #444;padding:9px;">ঠিকানা</td><td style="border:1px solid #444;padding:9px;">সল্টলেক সেক্টর ৩, কলকাতা ৭০০১০৬</td></tr>
        <tr><td style="border:1px solid #444;padding:9px;">জারি করার তারিখ</td><td style="border:1px solid #444;padding:9px;"><strong>20/11/2026</strong></td></tr>
      </table>
    </div></body></html>"""

    with sync_playwright() as p:
        browser = p.chromium.launch(channel="chrome")
        page = browser.new_page(viewport={"width": 860, "height": 640}, device_scale_factor=2)
        for fname, html, tilt in [
            ("kannada_bescom_bill.jpg", kannada_html, 1.5),
            ("bengali_income_cert.jpg", bengali_html, -1.2),
        ]:
            page.set_content(html, wait_until="load")
            im = Image.open(io.BytesIO(page.screenshot(full_page=True)))
            _camera_sim(im, tilt=tilt, side_90=False).save(SAMPLES / fname, format="JPEG", quality=92)
            print("Saved", SAMPLES / fname)
        browser.close()


if __name__ == "__main__":
    generate_extra_language_samples()
