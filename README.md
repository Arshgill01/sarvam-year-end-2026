# Packet Finisher

**Track:** Stop Procrastinating (*Sarvam Year-End Hackathon 2026*)

Turn a chaotic folder of merged Indian cybercafe scans and sideways regional-language proofs (Hindi, Marathi, Tamil, Kannada, Bengali) into a **strictly named, portal-ready upload `.zip`** of deskewed **`<= 200 KB` PDFs**, formal English translation drafts, and a pre-filled **One-and-Same-Person affidavit** — while automatically holding out expired utility bills before they bounce your application.

## How Sarvam AI powers the workflow

1. **Document AI (`POST /doc-ai/v1/job/split` & `/parse`)** — Runs concurrently (`asyncio.gather`) to slice multi-document cybercafe PDFs into individual files, extract text/tables across Indian scripts, and detect `rotation_cw` (`90°`/`180°`/`270°`) for automatic upright deskewing.
2. **Mayura v1 (`POST /translate`, `mode="formal"`, `numerals_format="international"`)** — Generates clearly labeled *Self-Attestation / Notary-Ready* English draft translation sheets behind regional proofs and normalizes native Indic numerals (`१०/१२/२०२६` → `10/12/2026`, `₹२,३४०/-` → `₹2,340/-`).
3. **Sarvam Prism (`POST /v2/systemone`, `model="sarvam-prism"`, `0` output tokens)** — Calibrated ~150 ms decision gate evaluating cross-script name gaps (`R. K. KULKARNI` ↔ `राजेश कृष्ण कुलकर्णी` ↔ `राजेश कृ. कुलकर्णी`) and 90-day utility bill recency.
4. **Sarvam 105B (`POST /v2/chat/completions`)** — Extracts structured document fields and drafts the tailored One-and-Same-Person declaration citing observed names and IDs.
5. **Deterministic Python (`PyMuPDF` + `Pillow`)** — Splits pages, rotates scans upright, binary-search compresses every output PDF strictly under **`200 KB`**, attaches translation/affidavit/audit sheets, and builds the downloadable `.zip`.

## Quick start

```bash
python3 -m pip install -r requirements.txt
export SARVAM_API_KEY="your_indus_key"   # optional for inspecting the built-in sample replay; required for live uploads
uvicorn app:app --host 127.0.0.1 --port 8000
```

Open `http://127.0.0.1:8000`:
- The built-in Education Loan Co-Applicant KYC sample opens immediately (`samples/`: a 3-page merged scan, a 270°-sideways Marathi MSEDCL bill, and an expired Tamil TANGEDCO bill).
- Click **Run live sample** (when `SARVAM_API_KEY` is exported) or **Add files** to run the full live Sarvam pipeline on your own PDFs/JPEGs/PNGs.
- Review the highlighted names across all three documents, click **Yes, add affidavit draft to packet**, and download `education_loan_packet_ready.zip` (every PDF verified `<= 200 KB`).

## Verification

```bash
python3 -m pytest -v
python3 tests/check_ui.py
```

### Live Sarvam API benchmark (Dec 25, 2026)

Measured on `samples/` against `https://api.sarvam.ai`:
- **3× concurrent Document AI (`split` 3-page rasterized PDF + `parse` 270°-sideways Marathi bill + `parse` Tamil bill):** `5.81 s` total (`1.0` split/classification confidence; `rotation_cw: 270` detected automatically).
- **2× concurrent Mayura v1 formal translation:** `1.70 s`.
- **Batched Sarvam Prism cross-script & recency check:** `151 ms` (`0` output tokens; `0.924`/`0.732` initial-match vs `0.033` unrelated control; `0.880` recent vs `0.039` expired).
- **Deterministic `< 200 KB` PyMuPDF compression:** `141 ms`.
