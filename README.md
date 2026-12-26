# Packet Finisher

**Track:** Stop Procrastinating (*Sarvam Year-End Hackathon 2026*)

An Indian portal-packet compilation agent that compiles **any pasted portal checklist** into per-slot byte/format/recency constraints, splits merged scans, Vision-crops & deskews regional proofs across **5 Indian languages (`hi`, `mr`, `ta`, `kn`, `bn`) + English**, compresses every file under its exact portal KB cap (`80–200 KB`), and **closes the loop by re-verifying the compressed PDF bytes through Sarvam Document AI** so critical IDs, dates, and Indic names survive compression legibly.

## What makes this different from iLovePDF / Smallpdf

1. **Paste-any-portal rule compiler (`Sarvam 105B`):** Paste any bank, scholarship, or government upload checklist (or pick a built-in Indian preset with heterogeneous `80–250 KB` per-slot rules) to compile a live, editable contract instead of juggling 10 manual browser tabs.
2. **Closed-loop OCR-verified compression (`Document AI` + `PyMuPDF`):** Uses Document AI's `bbox_norm` + `rotation_cw` to crop dead desk margins and deskew before compressing, then **feeds the actual compressed output bytes back through Document AI Parse** to verify 100% critical-token survival — automatically escalating to high-contrast adaptive grayscale (`grayscale_adaptive`) if a digit or Indic glyph degrades under a tight `80–100 KB` cap.
3. **Non-redundant `Sarvam Prism` + `Mayura v1`:** Deterministic Python handles date arithmetic (`>90 days` exclusion), while `Sarvam Prism` (`/v2/systemone`, `0` output tokens) handles the two calibrated semantic decisions Python cannot compute: **dynamic document-to-slot routing** (pausing when uncertain) and **cross-script Indian name equivalence** (`R. K. KULKARNI` ↔ `राजेश कृ. कुलकर्णी` ↔ `ರಾಜೇಶ್ ಕೃ. ಕುಲಕರ್ಣಿ` ↔ `রাজেশ কৃষ্ণ কুলকার্নি`). `Mayura v1` (`formal`, `numerals_format="international"`) runs strictly on non-English proofs to attach *Self-Attestation / Notary-Ready* English draft sheets.

## Quick start

```bash
python3 -m pip install -r requirements.txt
export SARVAM_API_KEY="your_indus_key"   # required for live uploads & live Sarvam runs
uvicorn app:app --host 127.0.0.1 --port 8000
```

Open `http://127.0.0.1:8000`:
- Switch between **Education loan**, **State scholarship**, and **Govt exam (`<= 80–120 KB`)** presets, or click the portal title to **paste any custom checklist** and compile it live.
- Drop your own messy PDFs/photos (or toggle the **5-language sample** / **Run live sample**) and watch real-time SSE agent steps execute.
- Inspect every document's **Post-Compression OCR Proof** (before/after KB, survived tokens, Vision-cropped scan, Mayura formal English draft, inline slot/KB re-packer), confirm or withhold the **One-and-Same-Person Affidavit**, and download the verified `.zip`.

## Verification

```bash
python3 -m pytest -v
python3 tests/check_ui.py
```
