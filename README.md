# Folio

Turn the forgotten PDFs scattered across your computer into tonight's finishable 15–20 minute chapter — and lock what you read into memory.

Built for the **Sarvam Year-End Hackathon 2026** (*Track 1: Read More Books*).

## How It Uses Sarvam AI (4 Load-Bearing Products)

| Product | Endpoint | Exact Job |
|---|---|---|
| **Sarvam Prism** | `POST /v2/systemone` (`sarvam-prism`) | (1) Batched library triage (`10 PDFs × 3 decisions` per call, `0` output tokens): separates real books from seating plans, syllabi, and slide decks while calibrating cognitive reading density (`0–4`); (2) Single-pass order-invariant `choice` reranker across up to 200 chapters (`~135 ms`) matching mood, curiosity, and time budget; (3) Continuous closed-book recall depth grading (`0–4`) + misconception flag for spaced-review scheduling. |
| **Document AI** | `POST /doc-ai/v1/job/parse` | (1) On-demand 8-page front-matter OCR rescue for zero-text scanned PDFs; (2) 1-click **Clean Text** Markdown reflow for scanned or dense chapters inside the reader. |
| **Sarvam 105B** | `POST /v1/chat/completions` (`sarvam-105b`) | (1) Table-of-contents recovery for PDFs lacking embedded bookmarks (paired with deterministic heading anchoring); (2) *"Previously On…"* 3–4 bullet re-entry brief + key-term extraction; (3) Page-cited nailed/missed recall feedback jumping straight back to exact PDF pages. |
| **Sarvam Dictate** | `POST /v2/dictate` (fallback `saaras:v4`) | 60-second spoken closed-book Feynman recall seeded with extracted chapter terminology, saved automatically as plain YAML-frontmatter Markdown in `~/ReadingMemory/<book>.md` for Obsidian and Neovim. |

## Run Locally

```bash
pip install -r requirements.txt
export SARVAM_API_KEY="your-key"   # optional: offline fallback works for browsing
uvicorn app:app --reload
```

Open `http://127.0.0.1:8000`. Folio boots immediately with a bundled copyright-clean 10-PDF messy demo folder (6 books including 1 zero-text scan, 3 non-book decoys, and 1 duplicate). Click **Scan folder → Scan ~/Downloads & ~/Documents** to index your own Mac PDFs read-only without moving or renaming any files.

## Tests

```bash
python3 -m pytest -v
python3 tests/check_ui.py
```
