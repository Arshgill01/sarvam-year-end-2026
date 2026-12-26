"""Non-destructive local PDF library index (SQLite), cover/page renderer, chapter unitizer, and Markdown memory export."""
from __future__ import annotations

import asyncio
import datetime as dt
import hashlib
import io
import json
import os
import re
import sqlite3
import time
from collections import OrderedDict
from pathlib import Path
from typing import Any, Awaitable, Callable

import httpx
import pymupdf as fitz
from PIL import Image

import sarvam as sv

SKIP_DIRS = {".git", "node_modules", ".venv", "venv", "__pycache__", ".Trash", "Library", ".folio", ".cache"}
SKIP_TOC_RE = re.compile(
    r"^(cover|title\s*page|copyright|contents|table of contents|preface|foreword|index|"
    r"bibliography|references|acknowledg|about the|glossary|dedication|appendix|colophon|list of )",
    re.I,
)

# Simple in-memory LRU cache for rendered PDF page PNGs (sub-5ms repeat page turns)
_PAGE_CACHE: OrderedDict[tuple[str, int, int], bytes] = OrderedDict()
_PAGE_CACHE_MAX = 48


def _slugify(text: str) -> str:
    s = re.sub(r"[^a-zA-Z0-9]+", "-", (text or "book").strip().lower()).strip("-")
    return s[:64] or "book"


def _short_id(path: Path) -> str:
    return hashlib.sha1(str(path.resolve()).encode("utf-8")).hexdigest()[:12]


def _sha256_head(path: Path) -> str:
    h = hashlib.sha256()
    st = path.stat()
    h.update(str(st.st_size).encode("utf-8"))
    with path.open("rb") as f:
        h.update(f.read(256 * 1024))
    return h.hexdigest()[:20]


def _clean_filename_title(filename: str) -> str:
    stem = Path(filename).stem
    # Strip Anna's archive / z-lib hashes & noise suffixes
    stem = re.sub(r"\s*--\s*[0-9a-f]{16,}.*$", "", stem, flags=re.I)
    stem = re.sub(r"\s*\(z-lib\.io\)|\s*pdfcoffee\.com_", "", stem, flags=re.I)
    stem = stem.replace("_", " ").strip(" -.")
    return " ".join(stem.split())[:100] or filename


def _extract_cover_title_from_page(page: fitz.Page) -> str:
    """Extract the largest prominent title lines from page 1 when PDF metadata is blank or cryptic."""
    try:
        blocks = (page.get_text("dict") or {}).get("blocks") or []
    except Exception:
        return ""
    spans: list[tuple[float, float, str]] = []
    for b in blocks:
        for line in b.get("lines") or []:
            line_text = " ".join((s.get("text") or "").strip() for s in (line.get("spans") or [])).strip()
            if len(line_text) < 2:
                continue
            max_sz = max((float(s.get("size") or 0) for s in (line.get("spans") or [])), default=0.0)
            y0 = float((line.get("bbox") or [0, 0, 0, 0])[1])
            if max_sz >= 14.0 and not re.fullmatch(r"[\d\W]+", line_text):
                spans.append((max_sz, y0, line_text))
    if not spans:
        return ""
    top_sz = max(s[0] for s in spans)
    title_lines = [s for s in spans if s[0] >= top_sz * 0.82]
    title_lines.sort(key=lambda s: s[1])
    seen_lines: set[str] = set()
    uniq_lines: list[str] = []
    for _, _, txt in title_lines:
        norm = " ".join(txt.lower().split())
        if norm not in seen_lines:
            seen_lines.add(norm)
            uniq_lines.append(txt)
    joined = " ".join(uniq_lines[:4])
    joined = " ".join(joined.split())[:100]
    # Collapse accidental drop-shadow consecutive repeated words/phrases
    joined = re.sub(r"\b(\w+(?:\s+\w+){0,3})\s+\1\b", r"\1", joined, flags=re.I)
    if len(joined) > 12 and joined.upper() == joined:
        joined = joined.title()
    return joined if len(joined) >= 4 else ""


def _is_meaningful_meta_title(meta_title: str) -> bool:
    t = (meta_title or "").strip()
    if len(t) < 4:
        return False
    low = t.lower()
    bad = (
        "camscanner",
        "microsoft word",
        "untitled",
        "acknowledgments",
        "http://",
        "https://",
        ".key",
        ".ppt",
        ".docx",
        "slide",
    )
    if any(b in low for b in bad):
        return False
    if re.fullmatch(r"(unit|chapter|module|section|part|lecture|week)\s*[\d.\-ivx]+", low):
        return False
    return True


def _offline_triage(probe: dict[str, Any]) -> dict[str, Any]:
    """Deterministic fallback ONLY when SARVAM_API_KEY is absent."""
    hay = f"{probe['filename']} {probe['meta_title']} {probe['front_digest'][:600]}".lower()
    meta_low = (probe.get("meta_title") or "").lower()
    if any(k in hay for k in ("seating plan", "syllabus", "credit structure", "invigilator", "workshop slides", "even_sem")) or meta_low.endswith((".key", ".ppt", ".pptx")):
        return {"is_book": False, "is_book_prob": 0.08, "shelf": "nonbook_noise", "cognitive_load": 1.2}
    if any(k in hay for k in ("arxiv", "gravity waves", "abstract:", "proceedings of")):
        return {"is_book": False, "is_book_prob": 0.28, "shelf": "academic_paper", "cognitive_load": 3.8}
    if any(k in hay for k in ("german", "deutsch", "grammatik", "geschichten", "menschen", "studienkolleg", "kurze")):
        return {"is_book": True, "is_book_prob": 0.92, "shelf": "languages", "cognitive_load": 1.1}
    if any(k in hay for k in ("reinforcement", "deep learning", "python", "systems", "parallel", "queue", "latency", "algorithm", "rlhf")):
        return {"is_book": True, "is_book_prob": 0.95, "shelf": "cs_ml", "cognitive_load": 2.3}
    if any(k in hay for k in ("meditations", "stoic", "seneca", "thinking", "focus", "shipping", "craft", "procrastin")):
        return {"is_book": True, "is_book_prob": 0.91, "shelf": "philosophy_mind", "cognitive_load": 1.3}
    return {"is_book": True, "is_book_prob": 0.78, "shelf": "fiction_narrative", "cognitive_load": 1.0}


def _offline_rank_chapters(query: str, candidates: list[dict[str, Any]]) -> list[tuple[str, float]]:
    q_words = set(re.findall(r"[a-zA-Z0-9]{3,}", query.lower()))
    wants_light = any(w in query.lower() for w in ("tired", "fried", "unwind", "light", "story", "easy", "short", "relax", "burnt"))
    wants_short = any(w in query.lower() for w in ("10", "15", "quick", "brief", "short"))
    scored = []
    for c in candidates:
        hay = f"{c['book_title']} {c['title']} {c.get('snippet', '')} {c['shelf']}".lower()
        overlap = sum(1.0 for w in q_words if w in hay)
        bonus = 0.0
        if wants_light and c["cognitive_load"] <= 1.8:
            bonus += 1.5
        if wants_short and c["est_min"] <= 18:
            bonus += 0.9
        scored.append((c["id"], overlap + bonus + 0.1))
    scored.sort(key=lambda kv: kv[1], reverse=True)
    total = sum(v for _, v in scored[:12]) or 1.0
    return [(cid, round(val / total, 3)) for cid, val in scored]


def compute_next_interval_days(depth_score: float, has_misconception: bool, prev_days: int = 0) -> int:
    if has_misconception or depth_score < 1.5:
        return 1
    if depth_score < 2.5:
        return max(2, int(round(max(1, prev_days) * 1.4)))
    if depth_score < 3.4:
        return max(4, int(round(max(2, prev_days) * 2.1)))
    return max(7, int(round(max(3, prev_days) * 2.7)))


class LibraryStore:
    """SQLite-backed local PDF library with real cover/page rendering and Obsidian/Neovim Markdown memory."""

    def __init__(self, data_dir: Path | None = None, memory_dir: Path | None = None):
        self.data_dir = (data_dir or Path(os.environ.get("FOLIO_DATA_DIR", Path.home() / ".folio"))).expanduser().resolve()
        self.covers_dir = self.data_dir / "covers"
        self.data_dir.mkdir(parents=True, exist_ok=True)
        self.covers_dir.mkdir(parents=True, exist_ok=True)
        self.memory_dir = (memory_dir or Path(os.environ.get("FOLIO_MEMORY_DIR", Path.home() / "ReadingMemory"))).expanduser().resolve()
        self.db_path = self.data_dir / "library.db"
        self._init_db()

    def _conn(self) -> sqlite3.Connection:
        con = sqlite3.connect(str(self.db_path), timeout=15.0)
        con.row_factory = sqlite3.Row
        return con

    def _init_db(self) -> None:
        with self._conn() as con:
            con.executescript(
                """
                CREATE TABLE IF NOT EXISTS books (
                    id TEXT PRIMARY KEY,
                    path TEXT UNIQUE NOT NULL,
                    filename TEXT NOT NULL,
                    sha256_head TEXT NOT NULL,
                    title TEXT NOT NULL,
                    author TEXT DEFAULT '',
                    pages INTEGER NOT NULL,
                    size_mb REAL NOT NULL,
                    avg_chars INTEGER NOT NULL,
                    needs_ocr INTEGER DEFAULT 0,
                    ocr_done INTEGER DEFAULT 0,
                    is_book INTEGER DEFAULT 1,
                    is_book_prob REAL DEFAULT 0.9,
                    user_override TEXT DEFAULT NULL,
                    shelf TEXT DEFAULT 'fiction_narrative',
                    cognitive_load REAL DEFAULT 1.5,
                    duplicate_of TEXT DEFAULT NULL,
                    front_digest TEXT DEFAULT '',
                    toc_json TEXT DEFAULT '[]',
                    source_root TEXT DEFAULT '',
                    last_opened_at TEXT DEFAULT NULL,
                    created_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS chapters (
                    id TEXT PRIMARY KEY,
                    book_id TEXT NOT NULL,
                    idx INTEGER NOT NULL,
                    title TEXT NOT NULL,
                    start_page INTEGER NOT NULL,
                    end_page INTEGER NOT NULL,
                    est_min INTEGER NOT NULL,
                    source TEXT DEFAULT 'toc',
                    snippet TEXT DEFAULT '',
                    reflow_md TEXT DEFAULT '',
                    last_read_page INTEGER DEFAULT 0,
                    completed_at TEXT DEFAULT NULL,
                    next_review_at TEXT DEFAULT NULL,
                    review_interval_days INTEGER DEFAULT 0,
                    last_recall_score REAL DEFAULT NULL,
                    FOREIGN KEY (book_id) REFERENCES books(id) ON DELETE CASCADE
                );
                CREATE TABLE IF NOT EXISTS recalls (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    book_id TEXT NOT NULL,
                    chapter_id TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    transcript TEXT NOT NULL,
                    input_mode TEXT NOT NULL,
                    depth_score REAL NOT NULL,
                    has_misconception INTEGER NOT NULL,
                    nailed_json TEXT NOT NULL,
                    missed_json TEXT NOT NULL,
                    takeaway TEXT DEFAULT '',
                    next_review_at TEXT NOT NULL,
                    md_path TEXT DEFAULT ''
                );
                """
            )

    def count_books(self) -> int:
        with self._conn() as con:
            return int(con.execute("SELECT COUNT(*) FROM books").fetchone()[0])

    def _probe_pdf(self, path: Path, source_root: str) -> dict[str, Any] | None:
        try:
            st = path.stat()
            size_mb = round(st.st_size / (1024 * 1024), 2)
            with fitz.open(path) as doc:
                if doc.is_encrypted:
                    return None
                pages = len(doc)
                if pages < 4:
                    return None
                toc = doc.get_toc()
                meta = doc.metadata or {}
                meta_title = (meta.get("title") or "").strip()
                meta_author = (meta.get("author") or "").strip()
                probe_n = min(10, pages)
                chunks: list[str] = []
                total_chars = 0
                for i in range(probe_n):
                    txt = " ".join(doc[i].get_text("text").split())
                    total_chars += len(txt)
                    if txt:
                        chunks.append(f"[p.{i + 1}] {txt[:420]}")
                avg_chars = total_chars // max(1, probe_n)
                # Render crisp page-1 cover thumbnail immediately (fast ~18ms)
                bid = _short_id(path)
                cover_path = self.covers_dir / f"{bid}.jpg"
                if not cover_path.is_file():
                    pix = doc[0].get_pixmap(dpi=95, alpha=False)
                    im = Image.frombytes("RGB", [pix.width, pix.height], pix.samples)
                    if im.width > 360:
                        im = im.resize((360, int(im.height * 360 / im.width)), Image.Resampling.LANCZOS)
                    im.save(cover_path, format="JPEG", quality=84, optimize=True)
                fn_title = _clean_filename_title(path.name)
                if _is_meaningful_meta_title(meta_title) and (
                    " " in meta_title or len(fn_title.split()) < 2 or not _is_meaningful_meta_title(fn_title)
                ):
                    title = meta_title
                else:
                    cover_t = _extract_cover_title_from_page(doc[0])
                    title = cover_t if _is_meaningful_meta_title(cover_t) else fn_title
                return {
                    "id": bid,
                    "path": str(path.resolve()),
                    "filename": path.name,
                    "sha256_head": _sha256_head(path),
                    "title": title,
                    "author": meta_author[:80],
                    "pages": pages,
                    "size_mb": size_mb,
                    "avg_chars": avg_chars,
                    "needs_ocr": avg_chars < 65,
                    "meta_title": meta_title,
                    "toc_raw": toc,
                    "toc_preview": [f"L{lvl} p.{pg}: {t}" for lvl, t, pg in toc[:16]],
                    "front_digest": "\n".join(chunks)[:1800],
                    "source_root": source_root,
                }
        except Exception:
            return None

    def _clean_snippet(self, raw_page_text: str, chapter_title: str) -> str:
        """Extract clean opening body prose, skipping running headers and repeated chapter title."""
        lines = [ln.strip() for ln in raw_page_text.splitlines() if ln.strip()]
        ct_norm = re.sub(r"[^a-z0-9]+", " ", chapter_title.lower()).strip()
        kept: list[str] = []
        for idx, ln in enumerate(lines):
            # Drop short top running headers (mostly ALL CAPS) and page numbers
            if idx < 3 and (ln.isdigit() or (len(ln) <= 90 and ln.upper() == ln and sum(c.isalpha() for c in ln) >= 4)):
                continue
            ln_norm = re.sub(r"[^a-z0-9]+", " ", ln.lower()).strip()
            if idx < 4 and ct_norm and (ln_norm == ct_norm or (len(ct_norm) >= 8 and ln_norm.startswith(ct_norm))):
                continue
            kept.append(ln)
        joined = " ".join(kept or lines)
        joined = re.sub(r"\s+", " ", joined).strip()
        if len(joined) <= 220:
            return joined
        cut = joined[:220].rsplit(" ", 1)[0].rstrip(" ,;:-")
        return cut + "…"

    def _estimate_reading_minutes(self, doc: fitz.Document, start_p: int, end_p: int) -> int:
        """Estimate reading time from actual word density (220 wpm) with sensible page fallback for scans."""
        span = max(1, end_p - start_p + 1)
        sample_end = min(end_p, start_p + 11, len(doc))
        words = 0
        sampled = max(1, sample_end - start_p + 1)
        for p in range(start_p, sample_end + 1):
            words += len(doc[p - 1].get_text("text").split())
        if words >= sampled * 25:
            est_total_words = int((words / sampled) * span)
            return max(2, min(45, round(est_total_words / 220.0)))
        return max(3, min(45, int(span * 1.5)))

    def _detect_toc_pages(self, doc: fitz.Document) -> set[int]:
        """Identify front-matter Contents pages so heading anchor search never traps on the TOC page itself."""
        toc_pages: set[int] = set()
        for p in range(1, min(14, len(doc)) + 1):
            txt = doc[p - 1].get_text("text")
            low = txt.lower()
            dotted = len(re.findall(r"\.{3,}\s*p?\.?\s*\d+", low))
            lines_with_p = len(re.findall(r"\bp\.\s*\d+\b", low))
            if "contents" in low[:260] or dotted >= 2 or lines_with_p >= 3:
                toc_pages.add(p)
        return toc_pages

    def _build_chapters_for_doc(
        self,
        book_id: str,
        path: Path,
        toc_raw: list[Any],
        extracted_chapters: list[dict[str, Any]] | None = None,
    ) -> list[dict[str, Any]]:
        """Extract finishable chapters from embedded TOC, 105B TOC + heading anchor, or deterministic 15-page chunks."""
        with fitz.open(path) as doc:
            n_pages = len(doc)
            chapters: list[dict[str, Any]] = []

            # 1. Embedded PDF TOC
            if toc_raw:
                l1 = [(t, p) for lvl, t, p in toc_raw if lvl == 1 and 1 <= p <= n_pages]
                l2 = [(t, p) for lvl, t, p in toc_raw if lvl == 2 and 1 <= p <= n_pages]
                entries = l1 if len(l1) >= 2 else (l2 if len(l2) >= 2 else [(t, p) for _, t, p in toc_raw if 1 <= p <= n_pages])
                filtered = []
                for title, p in entries:
                    ct = " ".join(str(title).split())
                    if len(ct) >= 2 and not SKIP_TOC_RE.match(ct):
                        filtered.append((ct[:96], int(p)))
                for i, (ct, sp) in enumerate(filtered):
                    ep = filtered[i + 1][1] - 1 if i + 1 < len(filtered) else n_pages
                    ep = max(sp, min(n_pages, ep))
                    span = ep - sp + 1
                    # Split overly long chapters (>45p) into finishable halves
                    if span > 45:
                        mid = sp + span // 2
                        for sub_i, (a, b) in enumerate([(sp, mid - 1), (mid, ep)], start=1):
                            snip = self._clean_snippet(doc[a - 1].get_text("text"), ct)
                            chapters.append(
                                {
                                    "title": f"{ct} (Part {sub_i})",
                                    "start_page": a,
                                    "end_page": b,
                                    "est_min": self._estimate_reading_minutes(doc, a, b),
                                    "source": "toc",
                                    "snippet": snip,
                                }
                            )
                    elif span >= 1:
                        snip = self._clean_snippet(doc[sp - 1].get_text("text"), ct)
                        chapters.append(
                            {
                                "title": ct,
                                "start_page": sp,
                                "end_page": ep,
                                "est_min": self._estimate_reading_minutes(doc, sp, ep),
                                "source": "toc",
                                "snippet": snip,
                            }
                        )

            # 2. 105B-extracted TOC verified via heading search (skips Contents pages & enforces monotonic start pages!)
            if not chapters and extracted_chapters:
                toc_pages = self._detect_toc_pages(doc)
                min_body_page = (max(toc_pages) + 1) if toc_pages else 2
                anchored: list[tuple[str, int]] = []
                prev_found = min_body_page - 1
                for ch in extracted_chapters[:24]:
                    ct = " ".join(str(ch.get("title") or "").split())[:96]
                    pp = int(ch.get("printed_page") or 0)
                    if not ct or pp <= 0:
                        continue
                    stripped = re.sub(r"^(chapter\s+\d+\s*[:.\-–]?\s*|book\s+[ivx]+\s*[:.\-–·]?\s*|\d+[.\s]+)", "", ct, flags=re.I).strip()
                    needle = re.sub(r"\s+", " ", stripped or ct).lower()[:20]
                    found = None
                    lo = max(min_body_page, prev_found + 1, pp - 4)
                    hi = min(n_pages, max(lo, pp + 30))
                    for cand in range(lo, hi + 1):
                        if cand in toc_pages:
                            continue
                        ptxt = re.sub(r"\s+", " ", doc[cand - 1].get_text("text")).lower()
                        if needle and needle in ptxt:
                            found = cand
                            break
                    if found is None and min_body_page <= pp <= n_pages and pp > prev_found:
                        found = pp
                    if found is not None:
                        anchored.append((ct, found))
                        prev_found = found
                anchored.sort(key=lambda x: x[1])
                for i, (ct, sp) in enumerate(anchored):
                    ep = anchored[i + 1][1] - 1 if i + 1 < len(anchored) else n_pages
                    ep = max(sp, min(n_pages, ep))
                    snip = self._clean_snippet(doc[sp - 1].get_text("text"), ct)
                    chapters.append(
                        {
                            "title": ct,
                            "start_page": sp,
                            "end_page": ep,
                            "est_min": self._estimate_reading_minutes(doc, sp, ep),
                            "source": "105b",
                            "snippet": snip,
                        }
                    )

            # 3. Deterministic reading-chunk fallback (skips cover + TOC pages!)
            if not chapters:
                toc_pages = self._detect_toc_pages(doc)
                start = (max(toc_pages) + 1) if toc_pages else (2 if n_pages > 4 else 1)
                start = min(start, n_pages)
                chunk_size = 12 if n_pages > 36 else max(2, (n_pages - start + 1) // 2)
                part_no = 1
                p = start
                while p <= n_pages:
                    ep = min(n_pages, p + chunk_size - 1)
                    raw_lines = [ln.strip() for ln in doc[p - 1].get_text("text").splitlines() if len(ln.strip()) >= 5]
                    heading = raw_lines[0][:68] if raw_lines else f"Section {part_no} (pp. {p}–{ep})"
                    snip = self._clean_snippet(doc[p - 1].get_text("text"), heading)
                    chapters.append(
                        {
                            "title": heading,
                            "start_page": p,
                            "end_page": ep,
                            "est_min": self._estimate_reading_minutes(doc, p, ep),
                            "source": "chunk",
                            "snippet": snip,
                        }
                    )
                    p = ep + 1
                    part_no += 1

        out = []
        for idx, ch in enumerate(chapters[:40]):
            out.append({"id": f"{book_id}_c{idx + 1:02d}", "book_id": book_id, "idx": idx + 1, **ch})
        return out

    async def scan_folders(
        self,
        folders: list[Path],
        *,
        sarvam: sv.SarvamClient | None = None,
        min_pages: int = 12,
        max_files: int = 60,
        clear_existing: bool = False,
        on_progress: Callable[[str], Awaitable[None]] | None = None,
    ) -> dict[str, Any]:
        """Non-destructively probe PDFs across folders, batch-triage via Sarvam Prism, and index chapters."""
        t0 = time.perf_counter()

        async def emit(msg: str) -> None:
            if on_progress:
                await on_progress(msg)

        # 1. Discover PDFs (read-only)
        await emit("Discovering PDFs across selected folders…")
        candidates: list[tuple[int, float, Path, str]] = []
        for folder in folders:
            root = folder.expanduser().resolve()
            if not root.exists():
                continue
            for dirpath, dirnames, filenames in os.walk(root):
                dirnames[:] = [d for d in dirnames if d not in SKIP_DIRS and not d.startswith(".")]
                for fn in filenames:
                    if not fn.lower().endswith(".pdf") or fn.startswith("."):
                        continue
                    fp = Path(dirpath) / fn
                    try:
                        st = fp.stat()
                        if st.st_size < 2_000:
                            continue
                        candidates.append((st.st_size, st.st_mtime, fp, str(root)))
                    except OSError:
                        continue

        # Prioritize typical digital books (0.15 MB - 80 MB) & recent additions before oversized raw scans
        def _cand_priority(item: tuple[int, float, Path, str]) -> tuple[int, float, int]:
            sz, mtime, _, _ = item
            sweet_spot = 1 if (150_000 <= sz <= 85_000_000) else 0
            return (sweet_spot, mtime, sz)

        probed: list[dict[str, Any]] = []
        for _, _, fp, root_s in sorted(candidates, key=_cand_priority, reverse=True):
            if len(probed) >= max_files:
                break
            pr = self._probe_pdf(fp, root_s)
            if not pr:
                continue
            if pr["pages"] < min_pages and len(candidates) > 15:
                continue
            probed.append(pr)

        # Preserve progress & scheduled reviews on any book that still exists in the newly scanned folder set
        if clear_existing:
            keep_ids = {pr["id"] for pr in probed}
            with self._conn() as con:
                if keep_ids:
                    placeholders = ",".join("?" for _ in keep_ids)
                    con.execute(f"DELETE FROM chapters WHERE book_id NOT IN ({placeholders})", tuple(keep_ids))
                    con.execute(f"DELETE FROM books WHERE id NOT IN ({placeholders})", tuple(keep_ids))
                else:
                    con.execute("DELETE FROM chapters")
                    con.execute("DELETE FROM books")

        await emit(f"Probed {len(probed)} PDFs locally in {time.perf_counter() - t0:.2f}s (zero files moved).")

        # 2. Exact duplicate detection via sha256_head
        seen_hashes: dict[str, str] = {}
        for pr in probed:
            h = pr["sha256_head"]
            if h in seen_hashes:
                pr["duplicate_of"] = seen_hashes[h]
            else:
                seen_hashes[h] = pr["id"]
                pr["duplicate_of"] = None

        # 3. Batched Sarvam Prism triage (10 PDFs x 3 decisions per call, 0 output tokens!)
        prism_ms = 0
        mode = "live" if sarvam else "offline"
        non_dupes = [pr for pr in probed if not pr["duplicate_of"]]
        if sarvam and non_dupes:
            await emit(f"Classifying {len(non_dupes)} PDFs via Sarvam Prism (batched, 0 output tokens)…")
            async with httpx.AsyncClient(timeout=90.0) as http:
                for i in range(0, len(non_dupes), 10):
                    batch = non_dupes[i : i + 10]
                    try:
                        res = await sarvam.triage_batch(http, batch)
                        prism_ms += res["elapsed_ms"]
                        for pr, tri in zip(batch, res["items"]):
                            pr.update(tri)
                    except Exception:
                        for pr in batch:
                            pr.update(_offline_triage(pr))
                            mode = "offline"

                # Never hide zero-text scanned PDFs as nonbook_noise before Document AI has read them
                for pr in non_dupes:
                    if pr["needs_ocr"] and not pr.get("is_book"):
                        pr["is_book"] = True
                        pr["is_book_prob"] = max(float(pr.get("is_book_prob") or 0.0), 0.65)
                        if pr.get("shelf") in ("nonbook_noise", "academic_paper"):
                            pr["shelf"] = "philosophy_mind" if "focus" in pr["filename"].lower() else "fiction_narrative"

                # Recover titles/chapters via Sarvam 105B for up to 8 digital books missing embedded TOC
                no_toc_books = [pr for pr in non_dupes if pr.get("is_book") and not pr["toc_raw"] and not pr["needs_ocr"]][:8]
                if no_toc_books:
                    await emit(f"Extracting chapters via Sarvam 105B for {len(no_toc_books)} book(s) without embedded TOC…")
                    for pr in no_toc_books:
                        try:
                            toc_res = await sarvam.extract_toc(http, pr["front_digest"])
                            if not _is_meaningful_meta_title(pr["meta_title"]) and _is_meaningful_meta_title(toc_res.get("title") or ""):
                                pr["title"] = toc_res["title"].strip()[:100]
                            if toc_res.get("author"):
                                pr["author"] = str(toc_res["author"]).strip()[:80]
                            pr["extracted_chapters"] = toc_res.get("chapters") or []
                        except Exception:
                            pr["extracted_chapters"] = []
        else:
            for pr in non_dupes:
                pr.update(_offline_triage(pr))

        # Copy classification to duplicate entries so they show cleanly in Duplicates
        by_id = {pr["id"]: pr for pr in non_dupes}
        for pr in probed:
            if pr["duplicate_of"] and pr["duplicate_of"] in by_id:
                orig = by_id[pr["duplicate_of"]]
                pr["is_book"] = orig["is_book"]
                pr["is_book_prob"] = orig["is_book_prob"]
                pr["shelf"] = orig["shelf"]
                pr["cognitive_load"] = orig["cognitive_load"]

        # 4. Persist books & chapters in SQLite
        now_iso = dt.datetime.now(dt.timezone.utc).isoformat()
        with self._conn() as con:
            for pr in probed:
                existing = con.execute("SELECT user_override, ocr_done, front_digest, title FROM books WHERE id = ?", (pr["id"],)).fetchone()
                user_override = existing["user_override"] if existing else None
                ocr_done = int(existing["ocr_done"]) if existing else 0
                front_digest = existing["front_digest"] if (existing and ocr_done and existing["front_digest"]) else pr["front_digest"]
                title = existing["title"] if (existing and ocr_done and existing["title"]) else pr["title"]
                con.execute(
                    """
                    INSERT INTO books (
                        id, path, filename, sha256_head, title, author, pages, size_mb, avg_chars,
                        needs_ocr, ocr_done, is_book, is_book_prob, user_override, shelf, cognitive_load,
                        duplicate_of, front_digest, toc_json, source_root, created_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(id) DO UPDATE SET
                        title=excluded.title, author=excluded.author, pages=excluded.pages,
                        size_mb=excluded.size_mb, avg_chars=excluded.avg_chars, needs_ocr=excluded.needs_ocr,
                        is_book=excluded.is_book, is_book_prob=excluded.is_book_prob,
                        shelf=excluded.shelf, cognitive_load=excluded.cognitive_load,
                        duplicate_of=excluded.duplicate_of, front_digest=excluded.front_digest,
                        toc_json=excluded.toc_json, source_root=excluded.source_root
                    """,
                    (
                        pr["id"],
                        pr["path"],
                        pr["filename"],
                        pr["sha256_head"],
                        title,
                        pr["author"],
                        pr["pages"],
                        pr["size_mb"],
                        pr["avg_chars"],
                        1 if pr["needs_ocr"] else 0,
                        ocr_done,
                        1 if pr["is_book"] else 0,
                        pr["is_book_prob"],
                        user_override,
                        pr["shelf"],
                        pr["cognitive_load"],
                        pr["duplicate_of"],
                        front_digest,
                        json.dumps(pr["toc_preview"]),
                        pr["source_root"],
                        now_iso,
                    ),
                )
                # Preserve reading progress on chapters if already indexed
                has_ch = con.execute("SELECT COUNT(*) FROM chapters WHERE book_id = ?", (pr["id"],)).fetchone()[0]
                if not has_ch and not pr["duplicate_of"]:
                    chs = self._build_chapters_for_doc(
                        pr["id"],
                        Path(pr["path"]),
                        pr["toc_raw"],
                        pr.get("extracted_chapters"),
                    )
                    for ch in chs:
                        con.execute(
                            """
                            INSERT OR REPLACE INTO chapters (
                                id, book_id, idx, title, start_page, end_page, est_min, source, snippet
                            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                            """,
                            (
                                ch["id"],
                                ch["book_id"],
                                ch["idx"],
                                ch["title"],
                                ch["start_page"],
                                ch["end_page"],
                                ch["est_min"],
                                ch["source"],
                                ch["snippet"],
                            ),
                        )

        books_found = sum(1 for pr in non_dupes if pr["is_book"])
        filtered_out = sum(1 for pr in non_dupes if not pr["is_book"])
        dupes = sum(1 for pr in probed if pr["duplicate_of"])
        scanned_waiting = sum(1 for pr in non_dupes if pr["needs_ocr"])
        await emit(
            f"Indexed {books_found} books, filtered {filtered_out} non-books, flagged {dupes} duplicate(s) "
            f"({scanned_waiting} scanned PDF(s) ready for Document AI OCR)."
        )
        return {
            "mode": mode,
            "scanned_total": len(probed),
            "books_found": books_found,
            "filtered_out": filtered_out,
            "duplicates": dupes,
            "scanned_needs_ocr": scanned_waiting,
            "prism_ms": prism_ms,
            "elapsed_s": round(time.perf_counter() - t0, 2),
        }

    async def rescue_scanned_book(self, book_id: str, sarvam: sv.SarvamClient) -> dict[str, Any]:
        """Slice pages 1..8 of a scanned 0-text book and rescue title/TOC/triage via Document AI + Prism + 105B."""
        book = self.get_book(book_id)
        if not book:
            raise ValueError("Book not found.")
        path = Path(book["path"])
        with fitz.open(path) as src:
            out = fitz.open()
            out.insert_pdf(src, from_page=0, to_page=min(7, len(src) - 1))
            sliced = out.tobytes(deflate=True)
            out.close()

        async with httpx.AsyncClient(timeout=90.0) as http:
            parsed = await sarvam.parse_pdf_slice(http, sliced, f"rescue_{path.name[:30]}.pdf")
            md = parsed["markdown"]
            toc_res = await sarvam.extract_toc(http, md)
            new_title = toc_res.get("title") or book["title"]
            if not _is_meaningful_meta_title(new_title):
                new_title = book["title"]
            new_author = str(toc_res.get("author") or book["author"] or "")[:80]
            tri = await sarvam.triage_batch(
                http,
                [
                    {
                        "filename": book["filename"],
                        "pages": book["pages"],
                        "avg_chars": max(300, len(md) // 8),
                        "meta_title": new_title,
                        "toc_preview": [c.get("title", "") for c in (toc_res.get("chapters") or [])[:8]],
                        "front_digest": md[:1200],
                    }
                ],
            )
            t_item = tri["items"][0]

        with self._conn() as con:
            con.execute(
                """
                UPDATE books
                SET title = ?, author = ?, front_digest = ?, ocr_done = 1,
                    is_book = ?, is_book_prob = ?, shelf = ?, cognitive_load = ?
                WHERE id = ?
                """,
                (
                    new_title[:100],
                    new_author,
                    md[:2500],
                    1 if t_item["is_book"] else 0,
                    t_item["is_book_prob"],
                    t_item["shelf"],
                    t_item["cognitive_load"],
                    book_id,
                ),
            )
            extracted = toc_res.get("chapters") or []
            if extracted:
                con.execute("DELETE FROM chapters WHERE book_id = ?", (book_id,))
                chs = self._build_chapters_for_doc(book_id, path, [], extracted)
                for ch in chs:
                    con.execute(
                        """
                        INSERT OR REPLACE INTO chapters (
                            id, book_id, idx, title, start_page, end_page, est_min, source, snippet
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                        """,
                        (ch["id"], ch["book_id"], ch["idx"], ch["title"], ch["start_page"], ch["end_page"], ch["est_min"], ch["source"], ch["snippet"]),
                    )
        return {
            "book": self.get_book(book_id),
            "docai_s": parsed["elapsed_s"],
            "chars_recovered": len(md),
        }

    def get_library_state(self) -> dict[str, Any]:
        now_iso = dt.datetime.now(dt.timezone.utc).isoformat()
        with self._conn() as con:
            rows = [dict(r) for r in con.execute("SELECT * FROM books ORDER BY is_book DESC, cognitive_load ASC, title ASC").fetchall()]
            ch_counts = {
                r["book_id"]: dict(r)
                for r in con.execute(
                    """
                    SELECT book_id, COUNT(*) AS chapter_count,
                           MIN(est_min) AS min_est, MAX(est_min) AS max_est,
                           SUM(CASE WHEN completed_at IS NOT NULL THEN 1 ELSE 0 END) AS completed_chapters
                    FROM chapters GROUP BY book_id
                    """
                ).fetchall()
            }
            due_rows = [
                dict(r)
                for r in con.execute(
                    """
                    SELECT c.id AS chapter_id, c.book_id, c.title AS chapter_title, c.start_page, c.end_page,
                           c.est_min, c.next_review_at, c.last_recall_score, b.title AS book_title, b.shelf
                    FROM chapters c JOIN books b ON b.id = c.book_id
                    WHERE c.next_review_at IS NOT NULL AND c.next_review_at <= ?
                    ORDER BY c.next_review_at ASC
                    """,
                    (now_iso,),
                ).fetchall()
            ]
            recent_recalls = [
                dict(r)
                for r in con.execute(
                    """
                    SELECT r.*, b.title AS book_title, c.title AS chapter_title, c.start_page, c.end_page
                    FROM recalls r
                    JOIN books b ON b.id = r.book_id
                    JOIN chapters c ON c.id = r.chapter_id
                    ORDER BY r.id DESC LIMIT 20
                    """
                ).fetchall()
            ]

        books: list[dict[str, Any]] = []
        filtered: list[dict[str, Any]] = []
        duplicates: list[dict[str, Any]] = []
        shelves: dict[str, int] = {}

        for r in rows:
            cc = ch_counts.get(r["id"]) or {}
            r["chapter_count"] = int(cc.get("chapter_count") or 0)
            r["completed_chapters"] = int(cc.get("completed_chapters") or 0)
            r["min_est"] = int(cc.get("min_est") or 10)
            r["max_est"] = int(cc.get("max_est") or 20)
            r["cover_url"] = f"/api/books/{r['id']}/cover"
            r["shelf_label"] = sv.SHELF_LABELS.get(r["shelf"], r["shelf"])
            eff_is_book = (r["user_override"] == "book") or (r["user_override"] is None and bool(r["is_book"]))
            r["effective_is_book"] = eff_is_book

            if r["duplicate_of"]:
                duplicates.append(r)
            elif eff_is_book:
                books.append(r)
                shelves[r["shelf"]] = shelves.get(r["shelf"], 0) + 1
            else:
                filtered.append(r)

        for rec in recent_recalls:
            rec["nailed"] = json.loads(rec.pop("nailed_json", "[]"))
            rec["missed"] = json.loads(rec.pop("missed_json", "[]"))

        # Keep unrescued scans at the end of the shelf so identified books lead desktop & mobile
        books.sort(
            key=lambda b: (
                1 if (b.get("needs_ocr") and not b.get("ocr_done")) else 0,
                0 if b.get("last_opened_at") else 1,
                (b.get("title") or "").lower(),
            )
        )

        # Pick a smart featured chapter ("tomorrow" loop: due review -> in-progress chapter -> best digital opener)
        featured: dict[str, Any] | None = None
        if due_rows:
            d0 = due_rows[0]
            b_match = next((b for b in books if b["id"] == d0["book_id"]), None)
            if b_match:
                featured = {
                    "mode": "due",
                    "pick": {
                        "id": d0["chapter_id"],
                        "book_id": d0["book_id"],
                        "idx": 1,
                        "title": d0["chapter_title"],
                        "start_page": d0["start_page"],
                        "end_page": d0["end_page"],
                        "est_min": 3,
                        "book_title": d0["book_title"],
                        "author": b_match.get("author") or "",
                        "cover_url": b_match["cover_url"],
                        "shelf_label": b_match["shelf_label"],
                        "last_read_page": d0["start_page"],
                    },
                    "alts": [],
                    "chapter_count": b_match.get("chapter_count") or 1,
                }
        if not featured and books:
            cand_books = sorted(
                books,
                key=lambda b: (
                    1 if not (b.get("needs_ocr") and not b.get("ocr_done")) else 0,
                    1 if b.get("last_opened_at") else 0,
                    b.get("last_opened_at") or "",
                    int(b.get("chapter_count") or 0),
                ),
                reverse=True,
            )
            with self._conn() as con:
                for fb in cand_books[:4]:
                    f_chs = [
                        dict(c)
                        for c in con.execute(
                            "SELECT * FROM chapters WHERE book_id = ? ORDER BY idx ASC",
                            (fb["id"],),
                        ).fetchall()
                    ]
                    if f_chs:
                        in_prog = next(
                            (c for c in f_chs if int(c.get("last_read_page") or 0) > 0 and not c.get("completed_at")),
                            None,
                        )
                        next_unread = next((c for c in f_chs if not c.get("completed_at")), None)
                        pick = dict(in_prog or next_unread or f_chs[0])
                        pick["book_title"] = fb["title"]
                        pick["author"] = fb["author"]
                        pick["cover_url"] = fb["cover_url"]
                        pick["shelf_label"] = fb["shelf_label"]
                        alts = []
                        for a in [c for c in f_chs if c["id"] != pick["id"]][:2]:
                            a_copy = dict(a)
                            a_copy["book_title"] = fb["title"]
                            a_copy["cover_url"] = fb["cover_url"]
                            alts.append(a_copy)
                        featured = {
                            "mode": "continue" if in_prog else "pick",
                            "pick": pick,
                            "alts": alts,
                            "chapter_count": len(f_chs),
                        }
                        break

        return {
            "books": books,
            "filtered": filtered,
            "duplicates": duplicates,
            "due": due_rows,
            "recalls": recent_recalls,
            "featured": featured,
            "shelves": [
                {"id": k, "label": sv.SHELF_LABELS.get(k, k), "count": v}
                for k, v in sorted(shelves.items(), key=lambda kv: kv[1], reverse=True)
            ],
            "memory_dir": str(self.memory_dir),
        }

    def get_book(self, book_id: str) -> dict[str, Any] | None:
        with self._conn() as con:
            row = con.execute("SELECT * FROM books WHERE id = ?", (book_id,)).fetchone()
            if not row:
                return None
            book = dict(row)
            book["cover_url"] = f"/api/books/{book['id']}/cover"
            book["shelf_label"] = sv.SHELF_LABELS.get(book["shelf"], book["shelf"])
            chs = [
                dict(c)
                for c in con.execute("SELECT * FROM chapters WHERE book_id = ? ORDER BY idx ASC", (book_id,)).fetchall()
            ]
            book["chapters"] = chs
            return book

    def set_user_override(self, book_id: str, override: str | None) -> dict[str, Any]:
        with self._conn() as con:
            if override == "book":
                con.execute(
                    "UPDATE books SET user_override = 'book', shelf = CASE WHEN shelf IN ('nonbook_noise','academic_paper') THEN 'fiction_narrative' ELSE shelf END WHERE id = ?",
                    (book_id,),
                )
            elif override == "hide":
                con.execute("UPDATE books SET user_override = 'hide' WHERE id = ?", (book_id,))
            else:
                con.execute("UPDATE books SET user_override = NULL WHERE id = ?", (book_id,))
        return self.get_library_state()

    def save_chapter_progress(self, chapter_id: str, page: int) -> dict[str, Any]:
        ch = self.get_chapter(chapter_id)
        if not ch:
            raise ValueError("Chapter not found.")
        clamped = max(int(ch["start_page"]), min(int(ch["end_page"]), int(page)))
        now_iso = dt.datetime.now(dt.timezone.utc).isoformat()
        with self._conn() as con:
            con.execute("UPDATE chapters SET last_read_page = ? WHERE id = ?", (clamped, chapter_id))
            con.execute("UPDATE books SET last_opened_at = ? WHERE id = ?", (now_iso, ch["book_id"]))
        return {"chapter_id": chapter_id, "last_read_page": clamped}

    def get_chapter_vocab(self, chapter: dict[str, Any]) -> list[str]:
        """Extract fast deterministic technical/proper-noun vocabulary hints for Sarvam Dictate without requiring recap first."""
        src = (chapter.get("title") or "") + " " + (chapter.get("snippet") or "")
        try:
            with fitz.open(chapter["book_path"]) as doc:
                end = min(chapter["end_page"], chapter["start_page"] + 3, len(doc))
                for p in range(chapter["start_page"], end + 1):
                    src += " " + doc[p - 1].get_text("text")[:1200]
        except Exception:
            pass
        stop = {"CHAPTER", "SECTION", "PAGE", "PART", "FROM", "WITH", "THAT", "THIS", "THEIR", "WHEN", "WHAT"}
        terms = [
            t
            for t in dict.fromkeys(re.findall(r"\b[A-Z]{2,7}\b|\b[A-Z][a-z]{4,}(?:-[A-Z][a-z]+)?\b", src))
            if t.upper() not in stop
        ]
        return terms[:12]

    def get_chapter(self, chapter_id: str) -> dict[str, Any] | None:
        with self._conn() as con:
            row = con.execute(
                """
                SELECT c.*, b.title AS book_title, b.author AS book_author, b.path AS book_path,
                       b.pages AS book_pages, b.shelf, b.cognitive_load, b.needs_ocr
                FROM chapters c JOIN books b ON b.id = c.book_id
                WHERE c.id = ?
                """,
                (chapter_id,),
            ).fetchone()
            if not row:
                return None
            out = dict(row)
            out["vocab_hints"] = self.get_chapter_vocab(out)
            return out

    def get_cover_path(self, book_id: str) -> Path | None:
        p = self.covers_dir / f"{book_id}.jpg"
        return p if p.is_file() else None

    def render_page_png(self, book_id: str, page_1based: int, dpi: int = 165) -> bytes:
        book = self.get_book(book_id)
        if not book:
            raise FileNotFoundError("Book not found.")
        key = (book_id, page_1based, dpi)
        if key in _PAGE_CACHE:
            _PAGE_CACHE.move_to_end(key)
            return _PAGE_CACHE[key]
        with fitz.open(book["path"]) as doc:
            idx = max(0, min(len(doc) - 1, page_1based - 1))
            pix = doc[idx].get_pixmap(dpi=dpi, alpha=False)
            data = pix.tobytes("png")
        _PAGE_CACHE[key] = data
        if len(_PAGE_CACHE) > _PAGE_CACHE_MAX:
            _PAGE_CACHE.popitem(last=False)
        return data

    def _ground_quote_and_page(
        self,
        chapter: dict[str, Any],
        raw_quote: str,
        claimed_page: int,
    ) -> tuple[str, int, list[dict[str, float]], float]:
        """Verify quote against actual PDF pages and return (verbatim_quote, page, highlight_rects_pct, focus_y_pct)."""
        start_p = int(chapter["start_page"])
        end_p = int(chapter["end_page"])
        safe_page = max(start_p, min(end_p, int(claimed_page or start_p)))
        clean_q = " ".join((raw_quote or "").split()).strip('"“”')
        if not clean_q:
            return "", safe_page, [], 15.0
        q_words = set(re.findall(r"[a-z0-9]{3,}", clean_q.lower()))
        if not q_words:
            return clean_q, safe_page, [], 15.0

        best_score = 0.0
        best_sent = clean_q
        best_page = safe_page
        rects_out: list[dict[str, float]] = []
        focus_y = 15.0
        try:
            with fitz.open(chapter["book_path"]) as doc:
                last = min(end_p, start_p + 11, len(doc))
                for p in range(start_p, last + 1):
                    full = " ".join(doc[p - 1].get_text("text").split())
                    sents = [s.strip() for s in re.split(r"(?<=[.!?])\s+", full) if len(s.strip()) >= 28]
                    for s in sents:
                        s_clean = re.sub(r"^[A-Z0-9\s\-]{12,80}\s+(?=[A-Z][a-z])", "", s).strip()
                        s_words = set(re.findall(r"[a-z0-9]{3,}", s_clean.lower()))
                        if not s_words:
                            continue
                        overlap = len(q_words & s_words) / max(1, min(len(q_words), len(s_words)))
                        if overlap > best_score:
                            best_score = overlap
                            best_sent = s_clean
                            best_page = p

                if best_score >= 0.45:
                    best_sent = re.sub(r"\s+\d{1,4}$", "", best_sent).strip()
                else:
                    # Suppress unverifiable or hallucinated quotes instead of displaying fake source text
                    return "", safe_page, [], 15.0

                # Extract exact normalized line-by-line bounding boxes on best_page
                if 1 <= best_page <= len(doc):
                    pg = doc[best_page - 1]
                    pw, ph = float(pg.rect.width or 1.0), float(pg.rect.height or 1.0)
                    words = best_sent.split()
                    found_rects: list[fitz.Rect] = []
                    for i in range(0, len(words), 4):
                        chunk = " ".join(words[i : i + 5]).strip(".,;:()\"'")
                        if len(chunk) >= 8:
                            found_rects.extend(pg.search_for(chunk))
                    if not found_rects and len(best_sent) >= 12:
                        found_rects.extend(pg.search_for(best_sent[:36]))
                    by_line: dict[int, fitz.Rect] = {}
                    for r in found_rects:
                        ky = round(r.y0 / 6.0) * 6
                        by_line[ky] = fitz.Rect(r) if ky not in by_line else (by_line[ky] | r)
                    rects_out = [
                        {
                            "x": round(r.x0 / pw * 100.0, 2),
                            "y": round(r.y0 / ph * 100.0, 2),
                            "w": round((r.x1 - r.x0) / pw * 100.0, 2),
                            "h": round((r.y1 - r.y0) / ph * 100.0, 2),
                        }
                        for _, r in sorted(by_line.items())
                    ]
                    if rects_out:
                        focus_y = float(rects_out[0]["y"])
        except Exception:
            return clean_q, safe_page, [], 15.0

        return best_sent, best_page, rects_out, round(focus_y, 2)

    def extract_chapter_text_tagged(self, chapter: dict[str, Any], max_pages: int = 12) -> str:
        """Extract [Page N] tagged text across a chapter (preserves per-page Document AI headings for scanned chapters)."""
        if chapter.get("reflow_md"):
            md = chapter["reflow_md"]
            chunks = re.split(r"(?m)^###\s+Page\s+(\d+)\s*$", md)
            if len(chunks) >= 3:
                parts = []
                for i in range(1, len(chunks) - 1, 2):
                    pno = chunks[i]
                    body = " ".join(chunks[i + 1].split())
                    if body:
                        parts.append(f"[Page {pno}] {body[:1400]}")
                if parts:
                    return "\n\n".join(parts)
            return f"[Page {chapter['start_page']}]\n{md}"
        with fitz.open(chapter["book_path"]) as doc:
            parts = []
            end = min(chapter["end_page"], chapter["start_page"] + max_pages - 1, len(doc))
            for p in range(chapter["start_page"], end + 1):
                txt = " ".join(doc[p - 1].get_text("text").split())
                if txt:
                    parts.append(f"[Page {p}] {txt[:1400]}")
            return "\n\n".join(parts)

    async def recommend_chapters(
        self,
        intent: str,
        sarvam: sv.SarvamClient | None = None,
        max_minutes: int | None = None,
    ) -> dict[str, Any]:
        """Rank chapters across all active books in ONE single-pass Sarvam Prism choice call."""
        if max_minutes is None:
            m_time = re.search(r"\b(\d{1,2})\s*(?:min(?:ute)?s?|m)\b", intent, flags=re.I)
            if m_time:
                parsed_m = int(m_time.group(1))
                if 3 <= parsed_m <= 60:
                    max_minutes = parsed_m
        with self._conn() as con:
            rows = [
                dict(r)
                for r in con.execute(
                    """
                    SELECT c.id, c.book_id, c.idx, c.title, c.start_page, c.end_page, c.est_min,
                           c.snippet, c.completed_at, c.next_review_at,
                           b.title AS book_title, b.author, b.shelf, b.cognitive_load
                    FROM chapters c
                    JOIN books b ON b.id = c.book_id
                    WHERE b.duplicate_of IS NULL
                      AND ((b.user_override = 'book') OR (b.user_override IS NULL AND b.is_book = 1))
                    ORDER BY b.title ASC, c.idx ASC
                    """
                ).fetchall()
            ]
        if max_minutes:
            narrowed = [r for r in rows if r["est_min"] <= max_minutes + 8]
            if len(narrowed) >= 2:
                rows = narrowed
        # Ensure broad book diversity within the 200-option Prism cap
        by_book: dict[str, list[dict[str, Any]]] = {}
        for r in rows:
            by_book.setdefault(r["book_id"], []).append(r)
        pool: list[dict[str, Any]] = []
        round_idx = 0
        while len(pool) < 180:
            added = False
            for bid in sorted(by_book.keys()):
                lst = by_book[bid]
                if round_idx < len(lst):
                    pool.append(lst[round_idx])
                    added = True
                    if len(pool) >= 180:
                        break
            if not added:
                break
            round_idx += 1

        if not pool:
            return {"picks": [], "pool_size": 0, "elapsed_ms": 0, "mode": "empty"}

        if sarvam and len(pool) >= 2:
            async with httpx.AsyncClient(timeout=45.0) as http:
                res = await sarvam.rank_chapters(http, intent, pool)
                ranked = res["ranked"]
                elapsed_ms = res["elapsed_ms"]
                mode = "live"
                # Generate one short intriguing curiosity hook for the winning chapter
                top_hook = ""
                if ranked and ranked[0][0] in {c["id"] for c in pool}:
                    top_cand = next(c for c in pool if c["id"] == ranked[0][0])
                    try:
                        top_hook = await sarvam.chapter_hook(
                            http, top_cand["book_title"], top_cand["title"], top_cand.get("snippet") or ""
                        )
                    except Exception:
                        top_hook = ""
        else:
            ranked = _offline_rank_chapters(intent, pool)
            elapsed_ms = 2
            mode = "offline"
            top_hook = ""

        by_cid = {c["id"]: c for c in pool}
        picks = []
        for idx_p, (cid, prob) in enumerate(ranked[:4]):
            if cid not in by_cid:
                continue
            ch = dict(by_cid[cid])
            ch["match_prob"] = round(prob, 3)
            ch["cover_url"] = f"/api/books/{ch['book_id']}/cover"
            ch["shelf_label"] = sv.SHELF_LABELS.get(ch["shelf"], ch["shelf"])
            if idx_p == 0 and top_hook:
                ch["hook"] = top_hook
            picks.append(ch)
        return {
            "picks": picks,
            "pool_size": len(pool),
            "book_count": len(by_book),
            "elapsed_ms": elapsed_ms,
            "mode": mode,
        }

    async def get_chapter_reflow(self, chapter_id: str, sarvam: sv.SarvamClient | None = None) -> dict[str, Any]:
        """Return Clean Text Markdown for a chapter (Document AI Parse for scanned pages, fast PyMuPDF clean reflow for digital)."""
        ch = self.get_chapter(chapter_id)
        if not ch:
            raise ValueError("Chapter not found.")
        if ch.get("reflow_md"):
            return {"markdown": ch["reflow_md"], "source": "cached", "elapsed_s": 0.0}

        with fitz.open(ch["book_path"]) as doc:
            end_p = min(ch["end_page"], ch["start_page"] + 15, len(doc))
            raw_pages = [doc[p - 1].get_text("text").strip() for p in range(ch["start_page"], end_p + 1)]
            avg_c = sum(len(t) for t in raw_pages) // max(1, len(raw_pages))

            if avg_c < 90 and sarvam:
                out = fitz.open()
                out.insert_pdf(doc, from_page=ch["start_page"] - 1, to_page=end_p - 1)
                sliced = out.tobytes(deflate=True)
                out.close()
                async with httpx.AsyncClient(timeout=90.0) as http:
                    res = await sarvam.parse_pdf_slice(http, sliced, f"reflow_{chapter_id}.pdf")
                pages_md = res.get("pages") or []
                if pages_md:
                    md = "\n\n".join(
                        f"### Page {ch['start_page'] + i}\n\n{pg_txt}"
                        for i, pg_txt in enumerate(pages_md)
                        if pg_txt.strip()
                    )
                else:
                    md = res["markdown"]
                src_label = "document_ai"
                elapsed_s = res["elapsed_s"]
            else:
                blocks = [f"### Page {ch['start_page'] + i}\n\n{t}" for i, t in enumerate(raw_pages) if t]
                md = "\n\n".join(blocks) or "_Scanned page — configure SARVAM_API_KEY to reflow via Document AI._"
                src_label = "local_text"
                elapsed_s = 0.02

        with self._conn() as con:
            con.execute("UPDATE chapters SET reflow_md = ? WHERE id = ?", (md, chapter_id))
        return {"markdown": md, "source": src_label, "elapsed_s": elapsed_s}

    async def get_previously_on(self, chapter_id: str, sarvam: sv.SarvamClient | None = None) -> dict[str, Any]:
        ch = self.get_chapter(chapter_id)
        if not ch:
            raise ValueError("Chapter not found.")
        with self._conn() as con:
            past_notes = [
                r["takeaway"] or r["transcript"][:160]
                for r in con.execute(
                    "SELECT takeaway, transcript FROM recalls WHERE book_id = ? ORDER BY id DESC LIMIT 4",
                    (ch["book_id"],),
                ).fetchall()
            ]
        # Gather brief excerpt from prior body pages + start of current chapter for key_terms vocab
        with fitz.open(ch["book_path"]) as doc:
            prior_end = max(1, ch["start_page"] - 1)
            prior_start = max(3 if len(doc) >= 4 else 1, prior_end - 4)
            prior_text = "\n".join(
                f"[p.{p}] {' '.join(doc[p - 1].get_text('text').split())[:900]}"
                for p in range(prior_start, prior_end + 1)
                if p <= len(doc)
            )
            cur_text = " ".join(doc[ch["start_page"] - 1].get_text("text").split())[:1200]

        if sarvam:
            async with httpx.AsyncClient(timeout=45.0) as http:
                res = await sarvam.previously_on(
                    http, ch["book_title"], ch["title"], f"{prior_text}\n\nCURRENT OPENING:\n{cur_text}", past_notes
                )
            raw_beats = res.get("beats") or []
            beats: list[dict[str, str]] = []
            for item in raw_beats:
                if isinstance(item, dict):
                    lead = str(item.get("lead") or "").strip().strip("—-:")
                    body = str(item.get("body") or "").strip()
                    if len(body) >= 12 and lead != "..." and body != "...":
                        beats.append({"lead": lead, "body": body})
            if not beats:
                for b in res.get("bullets") or []:
                    s = str(b).strip()
                    if len(s) >= 14 and s != "...":
                        parts = s.split("—", 1) if "—" in s else s.split(":", 1)
                        if len(parts) == 2 and 2 <= len(parts[0].strip()) <= 44:
                            beats.append({"lead": parts[0].strip(), "body": parts[1].strip()})
                        else:
                            beats.append({"lead": "", "body": s})
            beats = beats[:3]
            terms = [str(t).strip() for t in (res.get("key_terms") or []) if len(str(t).strip()) >= 2 and str(t).strip() != "..."][:10]
            if beats:
                return {
                    "beats": beats,
                    "bullets": [f"{b['lead']} — {b['body']}" if b["lead"] else b["body"] for b in beats],
                    "key_terms": terms,
                    "elapsed_ms": res.get("_elapsed_ms", 0),
                    "mode": "live",
                }
        # Clean deterministic offline fallback (structured beats, strip running headers & [p.N] tags)
        clean_src = self._clean_snippet(re.sub(r"\[p\.\d+\]\s*", "", prior_text or cur_text), ch["title"])
        sents = [s.strip() for s in re.split(r"(?<=[.!?])\s+", clean_src) if len(s.strip()) > 32 and not s.strip().isupper()]
        beats = []
        for s in sents[:3]:
            words = s.split()
            lead = " ".join(words[:3]).rstrip(",;:")
            body = s if len(s) <= 135 else s[:135].rsplit(" ", 1)[0].rstrip(" ,;:-") + "…"
            beats.append({"lead": lead, "body": body})
        if not beats:
            beats = [{"lead": "Opening section", "body": f"Starting {ch['title']} (pp. {ch['start_page']}–{ch['end_page']})."}]
        stop = {"CHAPTER", "SECTION", "PAGE", "PART", "FROM", "WITH", "THAT", "THIS", "THEIR"}
        terms = [
            t
            for t in dict.fromkeys(re.findall(r"\b[A-Z]{2,6}\b|\b[A-Z][a-z]{4,}\b", cur_text))
            if t.upper() not in stop
        ][:8]
        return {
            "beats": beats,
            "bullets": [f"{b['lead']} — {b['body']}" if b["lead"] else b["body"] for b in beats],
            "key_terms": terms,
            "elapsed_ms": 1,
            "mode": "offline",
        }

    def _export_recall_markdown(
        self,
        ch: dict[str, Any],
        transcript: str,
        depth_score: float,
        nailed: list[str],
        missed: list[dict[str, Any]],
        takeaway: str,
        next_review_date: str,
    ) -> Path:
        self.memory_dir.mkdir(parents=True, exist_ok=True)
        slug = _slugify(ch["book_title"])
        md_path = self.memory_dir / f"{slug}.md"
        today = dt.date.today().isoformat()
        if not md_path.is_file():
            header = (
                "---\n"
                f"title: \"{ch['book_title'].replace(chr(34), '')}\"\n"
                f"source_pdf: \"{ch['book_path']}\"\n"
                f"shelf: {ch['shelf']}\n"
                f"updated: {today}\n"
                "---\n\n"
                f"# {ch['book_title']}\n"
            )
            md_path.write_text(header, encoding="utf-8")

        nailed_md = "\n".join(f"- {item}" for item in nailed) or "- Core theme recalled"
        missed_md = "\n".join(f"- {m.get('point', '')} *(p. {m.get('page', ch['start_page'])})*" for m in missed) or "- None flagged"
        block = (
            f"\n## {ch['title']} (pp. {ch['start_page']}–{ch['end_page']}) — {today}\n"
            f"- **Recall depth:** {depth_score:.2f} / 4.0 · **Next review:** {next_review_date}\n"
            + (f"- **Takeaway:** {takeaway}\n" if takeaway else "")
            + f"\n**Your explanation**\n> {transcript.strip()}\n"
            + f"\n**Nailed**\n{nailed_md}\n"
            + f"\n**Missed nuances**\n{missed_md}\n"
        )
        with md_path.open("a", encoding="utf-8") as f:
            f.write(block)
        return md_path

    async def evaluate_recall(
        self,
        chapter_id: str,
        transcript: str,
        input_mode: str = "text",
        sarvam: sv.SarvamClient | None = None,
    ) -> dict[str, Any]:
        ch = self.get_chapter(chapter_id)
        if not ch:
            raise ValueError("Chapter not found.")
        cleaned = transcript.strip()
        if len(cleaned) < 8:
            raise ValueError("Explain the chapter in at least one sentence before grading.")

        tagged = self.extract_chapter_text_tagged(ch, max_pages=10)
        if len(tagged) < 80 and sarvam:
            # Scanned chapter — auto-reflow via Document AI so grading stays source-grounded!
            ref = await self.get_chapter_reflow(chapter_id, sarvam=sarvam)
            tagged = f"[Page {ch['start_page']}]\n{ref['markdown']}"

        if sarvam:
            async with httpx.AsyncClient(timeout=60.0) as http:
                grade, delta = await asyncio.gather(
                    sarvam.grade_recall(http, tagged, cleaned),
                    sarvam.recall_delta(http, ch["book_title"], ch["title"], tagged, cleaned),
                )
            depth = grade["depth_score"]
            miscon = grade["has_misconception"]
            headline = str(delta.get("headline") or "").strip()
            nailed = [] if depth < 1.1 else [str(x).strip() for x in (delta.get("nailed") or []) if str(x).strip()][:3]
            if depth < 1.1 and headline.lower().startswith("you remembered"):
                headline = "That note missed this chapter’s main thread."
            elif depth >= 1.6 and not miscon and any(
                k in headline.lower() for k in ("missed this chapter", "missed the chapter", "off-topic", "unrelated")
            ):
                headline = f"You remembered {nailed[0].rstrip('.').lower()}." if nailed else "You held onto the chapter’s core idea."
            raw_missed = (delta.get("missed") or [])[:2]
            missed = []
            for m in raw_missed:
                if not isinstance(m, dict):
                    continue
                raw_pg = int(m.get("page") or ch["start_page"])
                grounded_quote, grounded_pg, rects, focus_y = self._ground_quote_and_page(
                    ch, str(m.get("quote") or ""), raw_pg
                )
                missed.append(
                    {
                        "lead": str(m.get("lead") or "").strip(),
                        "point": str(m.get("point") or "").strip(),
                        "quote": grounded_quote,
                        "page": grounded_pg,
                        "rects": rects,
                        "focus_y": focus_y,
                    }
                )
            takeaway = str(delta.get("one_line_takeaway") or "").strip()
            if not headline:
                headline = (
                    "You held onto the chapter’s core idea."
                    if depth >= 2.2 and not miscon
                    else "A good start — two passages worth revisiting."
                )
            timings = {"prism_ms": grade["elapsed_ms"], "llm_ms": delta.get("_elapsed_ms", 0)}
            mode = "live"
        else:
            stop = {"that", "this", "with", "from", "have", "they", "their", "about", "what", "when", "into", "more"}
            words = set(re.findall(r"[a-zA-Z]{4,}", cleaned.lower())) - stop
            src_words = set(re.findall(r"[a-zA-Z]{4,}", tagged.lower())) - stop
            overlap = len(words & src_words)
            if overlap == 0:
                depth = 0.25
                miscon = True
                headline = "That note missed this chapter’s main thread."
                nailed = []
            else:
                depth = round(min(3.8, max(0.8, 1.1 + overlap * 0.24)), 2)
                miscon = False
                headline = "You held onto the chapter’s core idea."
                nailed = [f"Core premise of {ch['title']}"]
            gq, gp, grects, gfy = self._ground_quote_and_page(ch, (ch.get("snippet") or "")[:140], ch["start_page"])
            missed = [
                {
                    "lead": "Opening mechanism",
                    "point": "Revisit the concrete example and trade-off introduced on the first page.",
                    "quote": gq,
                    "page": gp,
                    "rects": grects,
                    "focus_y": gfy,
                }
            ]
            takeaway = cleaned[:140]
            timings = {"prism_ms": 1, "llm_ms": 1}
            mode = "offline"

        prev_days = int(ch.get("review_interval_days") or 0)
        next_days = compute_next_interval_days(depth, miscon, prev_days)
        now = dt.datetime.now(dt.timezone.utc)
        next_dt = now + dt.timedelta(days=next_days)
        next_date_str = next_dt.date().isoformat()
        md_path = self._export_recall_markdown(ch, cleaned, depth, nailed, missed, takeaway, next_date_str)

        with self._conn() as con:
            con.execute(
                """
                UPDATE chapters
                SET completed_at = ?, next_review_at = ?, review_interval_days = ?, last_recall_score = ?
                WHERE id = ?
                """,
                (now.isoformat(), next_dt.isoformat(), next_days, depth, chapter_id),
            )
            con.execute("UPDATE books SET last_opened_at = ? WHERE id = ?", (now.isoformat(), ch["book_id"]))
            con.execute(
                """
                INSERT INTO recalls (
                    book_id, chapter_id, created_at, transcript, input_mode,
                    depth_score, has_misconception, nailed_json, missed_json, takeaway, next_review_at, md_path
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    ch["book_id"],
                    chapter_id,
                    now.isoformat(),
                    cleaned,
                    input_mode,
                    depth,
                    1 if miscon else 0,
                    json.dumps(nailed),
                    json.dumps(missed),
                    takeaway,
                    next_dt.isoformat(),
                    str(md_path),
                ),
            )

        return {
            "chapter_id": chapter_id,
            "book_id": ch["book_id"],
            "depth_score": depth,
            "has_misconception": miscon,
            "headline": headline,
            "nailed": nailed,
            "missed": missed,
            "takeaway": takeaway,
            "next_review_days": next_days,
            "next_review_date": next_date_str,
            "md_path": str(md_path),
            "timings": timings,
            "mode": mode,
        }
