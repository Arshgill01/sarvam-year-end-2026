# Folio

Turn the forgotten PDFs scattered across your computer into tonight's finishable 15-minute chapter — and lock what you read into long-term memory.

Built for the **Sarvam Year-End Hackathon 2026** (*Track 1: Read More Books*).

![Folio Illustrated Shelf and Chapter Match](docs/shelf.png)

## Why Folio

Most people already own dozens of great PDF books buried inside `~/Downloads` and `~/Documents` alongside syllabi, seating plans, slide decks, arXiv preprints, duplicate downloads, and zero-text scans. Reading dies in three moments:

1. **Triage friction** — opening a cluttered folder kills the impulse to read.
2. **Re-entry friction** — picking up a book two weeks later without remembering the thread.
3. **Forgetting** — finishing a chapter passively and losing the mechanism by next week.

Folio keeps your files untouched (read-only), surfaces **one finishable chapter** matched to your mood and time budget, briefs you in the margin on what came before, and closes every chapter with a **60-second closed-book spoken or written recall** grounded directly onto the original PDF page with pixel-exact highlights.

![Folio Non-Punitive Recall Review with Exact PDF Highlighting](docs/recall.png)

## How It Uses Sarvam AI (4 Load-Bearing Products)

| Product | Endpoint | Exact Role in Folio |
|---|---|---|
| **Sarvam Prism** | `POST /v2/systemone` (`sarvam-prism`) | **(1) Batched library triage** (`10 PDFs × 3 decisions` per call, `0` output tokens): separates real books from seating plans, syllabi, slide decks, and preprints while calibrating cognitive density (`0–4`). **(2) Single-pass order-invariant `choice` chapter reranking** across up to 200 chapters (with extracted chapter snippets and natural time-budget parsing). **(3) Continuous recall depth (`0–4`) + misconception grading** driving spaced-review intervals. |
| **Document AI** | `POST /doc-ai/v1/job/parse` | **(1) On-demand front-matter OCR rescue** (8-page slice) for zero-text scanned PDFs so unreadable scans get real titles, chapters, and shelves. **(2) Clean Text reflow** inside the reader with preserved `### Page N` markers for per-page recall grounding. |
| **Sarvam 105B** | `POST /v1/chat/completions` (`sarvam-105b`) | **(1) Table-of-contents recovery** for bookmark-free PDFs (paired with front-matter TOC skipping and monotonic heading anchoring). **(2) Curiosity chapter hooks** and warm **Previously** margin recaps. **(3) Non-punitive recall reflection** returning verbatim quotes verified and highlighted on the source PDF via PyMuPDF bounding boxes. |
| **Sarvam Dictate** | `POST /v2/dictate` (fallback `saaras:v4`, `codemix`) | **60-second spoken closed-book recall** seeded with extracted chapter vocabulary (English, Hindi, Hinglish, and Indian accents via `ffmpeg` 16 kHz mono WAV). Notes save automatically as plain YAML-frontmatter Markdown in `~/ReadingMemory/<book>.md` for Obsidian and Neovim. |

## Quickstart

```bash
git clone https://github.com/Arshgill01/folio.git
cd folio
pip install -r requirements.txt
export SARVAM_API_KEY="your-sarvam-api-key"   # optional: deterministic offline fallback works without a key
uvicorn app:app --reload
```

Open `http://127.0.0.1:8000`.

- **Zero-setup demo library:** Folio boots immediately with a bundled copyright-clean 10-PDF folder (6 books across English and German including 1 zero-text scan, 3 non-book decoys, and 1 byte-level duplicate).
- **Your own Mac folders:** Click the folder icon in the top-right to scan `~/Downloads` & `~/Documents` read-only without moving or renaming any files (live classification sends filenames and brief front-matter excerpts to Sarvam APIs).
- **Voice dictation:** Install `ffmpeg` (`brew install ffmpeg`) to enable in-browser microphone conversion for Sarvam Dictate; typed recall works everywhere.

## Architecture

- [`app.py`](app.py) — FastAPI server, cover/page rasterization, SSE folder scanning, progress tracking, dictation, recall, and Markdown export endpoints.
- [`library.py`](library.py) — SQLite store preserving reading progress & review schedules across rescans, PyMuPDF probing/TOC-page skipping/monotonic chapter anchoring, deterministic quote-to-bbox grounding, and FSRS-inspired review spacing.
- [`sarvam.py`](sarvam.py) — Async client for Sarvam Prism, Document AI, Sarvam 105B, and Sarvam Dictate / Saaras v4.
- [`static/index.html`](static/index.html) — Zero-build single-file illustrated literary frontend (procedural canvas horizon, responsive shelf, margin-recap reader, ruled 60-second recall sheet, and synced PDF highlighter split).
- [`make_demo_library.py`](make_demo_library.py) — Generates the copyright-clean 10-PDF test library.

## Verification

```bash
python3 -m pytest -v
python3 tests/check_ui.py
```

Verified against both the bundled demo library (`5/5` pytest tests + desktop `1440×960` and mobile `390×844` Playwright E2E with `0` console errors) and a live read-only 40-PDF real-world scan across `~/Downloads` and `~/Documents` (`2.9s` batched Prism triage, `0` TOC-page traps across 29 books, `1.6s` cross-library 180-chapter matching, live off-topic recall rejection, and `3.0s` Document AI OCR rescue).
