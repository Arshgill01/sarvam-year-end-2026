"""Async client for Sarvam Prism, Document AI, Sarvam 105B, and Sarvam Dictate / Saaras."""
from __future__ import annotations

import asyncio
import html
import json
import re
import subprocess
import tempfile
import time
from pathlib import Path
from typing import Any

import httpx

SARVAM_BASE_URL = "https://api.sarvam.ai"

SHELF_CRITERIA: dict[str, str] = {
    "cs_ml": "Computer science, software engineering, AI/ML, algorithms, or systems book",
    "math_eng": "Mathematics, physics, or engineering textbook or reference",
    "languages": "Language learning textbook, grammar workbook, or graded story reader",
    "fiction_narrative": "Novel, light novel, short stories, biography, or narrative non-fiction",
    "philosophy_mind": "Philosophy, psychology, stoicism, decision-making, or craft/creativity book",
    "academic_paper": "Standalone academic research paper, thesis, or arXiv preprint",
    "nonbook_noise": "Seating plan, university syllabus, lecture slide deck, invoice, form, or admin document",
}

SHELF_LABELS: dict[str, str] = {
    "cs_ml": "CS & ML",
    "math_eng": "Math & Eng",
    "languages": "Languages",
    "fiction_narrative": "Narrative",
    "philosophy_mind": "Mind & Craft",
    "academic_paper": "Papers",
    "nonbook_noise": "Filtered Out",
}

LOAD_CRITERIA: list[str] = [
    "Light narrative, fiction, or casual easy reading",
    "Accessible non-fiction or beginner language reader",
    "Practical technical tutorial or intermediate workbook",
    "Dense university textbook or advanced study guide",
    "Heavy formal mathematical proofs or research monograph",
]


class SarvamAPIError(RuntimeError):
    def __init__(self, message: str, status_code: int | None = None):
        super().__init__(message)
        self.status_code = status_code


def _clean_docai_block(text: str) -> str:
    if "<" not in text:
        return text.strip()
    rows = re.findall(r"<tr[^>]*>(.*?)</tr>", text, flags=re.IGNORECASE | re.DOTALL)
    if rows:
        lines = []
        for row in rows:
            cells = re.findall(r"<t[dh][^>]*>(.*?)</t[dh]>", row, flags=re.IGNORECASE | re.DOTALL)
            cleaned = [" ".join(html.unescape(re.sub(r"<[^>]+>", " ", c)).split()) for c in cells]
            cleaned = [c for c in cleaned if c]
            if cleaned:
                lines.append(" | ".join(cleaned))
        if lines:
            return "\n".join(lines)
    plain = html.unescape(re.sub(r"<[^>]+>", " ", text))
    return "\n".join(" ".join(line.split()) for line in plain.splitlines() if line.strip())


def _extract_json_object(raw: str) -> dict[str, Any]:
    cleaned = re.sub(r"<think>.*?</think>", "", raw or "", flags=re.DOTALL).strip()
    fence = re.search(r"```(?:json)?\s*(\{.*?\})\s*```", cleaned, flags=re.DOTALL)
    if fence:
        cleaned = fence.group(1)
    else:
        brace = re.search(r"(\{.*\})", cleaned, flags=re.DOTALL)
        if brace:
            cleaned = brace.group(1)
    return json.loads(cleaned)


def convert_audio_to_wav_16k(audio_bytes: bytes, suffix: str = ".webm") -> bytes:
    """Convert browser MediaRecorder audio (webm/ogg/m4a) to 16kHz mono PCM WAV via ffmpeg."""
    if audio_bytes[:4] == b"RIFF" and audio_bytes[8:12] == b"WAVE":
        return audio_bytes
    with tempfile.TemporaryDirectory() as td:
        src = Path(td) / f"in{suffix}"
        dst = Path(td) / "out.wav"
        src.write_bytes(audio_bytes)
        proc = subprocess.run(
            ["ffmpeg", "-y", "-i", str(src), "-ac", "1", "-ar", "16000", "-f", "wav", str(dst)],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            timeout=20,
        )
        if proc.returncode != 0 or not dst.is_file():
            raise SarvamAPIError(f"Audio conversion failed: {proc.stderr.decode(errors='ignore')[:200]}")
        return dst.read_bytes()


class SarvamClient:
    def __init__(self, api_key: str, base_url: str = SARVAM_BASE_URL, timeout_s: float = 90.0):
        key = (api_key or "").strip()
        if not key:
            raise SarvamAPIError("SARVAM_API_KEY is missing.")
        self._key = key
        self._base = base_url.rstrip("/")
        self._timeout = timeout_s

    @property
    def _headers(self) -> dict[str, str]:
        return {"api-subscription-key": self._key}

    async def prism_evaluate(
        self,
        http: httpx.AsyncClient,
        state: dict[str, Any] | str,
        questions: dict[str, dict[str, Any]],
    ) -> dict[str, Any]:
        t0 = time.perf_counter()
        r = await http.post(
            f"{self._base}/v2/systemone",
            headers={**self._headers, "Content-Type": "application/json"},
            json={"model": "sarvam-prism", "state": state, "questions": questions},
        )
        if r.status_code >= 400:
            raise SarvamAPIError(f"Sarvam Prism failed ({r.status_code}): {r.text[:300]}", r.status_code)
        data = r.json()
        data["elapsed_ms"] = int((time.perf_counter() - t0) * 1000)
        return data

    async def triage_batch(self, http: httpx.AsyncClient, docs: list[dict[str, Any]]) -> dict[str, Any]:
        """Batch up to 10 PDFs x 3 decisions (is_book, shelf, cognitive_load) in ONE 0-output-token Prism call."""
        state_docs = [
            {
                "idx": i,
                "filename": d["filename"][:90],
                "pages": d["pages"],
                "avg_chars_per_page": d["avg_chars"],
                "meta_title": (d.get("meta_title") or "")[:80],
                "toc_sample": (d.get("toc_preview") or [])[:8],
                "front_text": (d.get("front_digest") or "")[:850],
            }
            for i, d in enumerate(docs)
        ]
        questions: dict[str, dict[str, Any]] = {}
        for i in range(len(docs)):
            questions[f"d{i}_is_book"] = {
                "type": "noul",
                "instructions": (
                    f"Is document idx {i} a readable book, textbook, novel, or study workbook "
                    "(NOT a seating plan, university syllabus, Keynote/PowerPoint slide deck, invoice, or standalone research paper)?"
                ),
            }
            questions[f"d{i}_shelf"] = {
                "type": "choice",
                "instructions": f"Assign document idx {i} to the single best shelf.",
                "criteria": SHELF_CRITERIA,
            }
            questions[f"d{i}_load"] = {
                "type": "score",
                "instructions": f"Rate cognitive reading density of document idx {i}.",
                "criteria": LOAD_CRITERIA,
            }
        res = await self.prism_evaluate(http, {"documents": state_docs}, questions)
        ans = res.get("answers") or {}
        out: list[dict[str, Any]] = []
        for i, d in enumerate(docs):
            p_book = float((ans.get(f"d{i}_is_book") or {}).get("noul", 0.0))
            shelf = str((ans.get(f"d{i}_shelf") or {}).get("choice") or "nonbook_noise")
            load = float((ans.get(f"d{i}_load") or {}).get("score", 2.0))
            # Deterministic guard for sparse slide decks (.key / .pptx exported to PDF)
            meta_low = (d.get("meta_title") or "").lower()
            is_slide_meta = meta_low.endswith((".key", ".ppt", ".pptx")) or "slides" in meta_low
            if is_slide_meta and d["avg_chars"] < 120:
                p_book = min(p_book, 0.15)
                shelf = "nonbook_noise"
            is_book = (p_book >= 0.45) and shelf not in ("nonbook_noise", "academic_paper")
            out.append(
                {
                    "is_book": is_book,
                    "is_book_prob": round(p_book, 3),
                    "shelf": shelf if is_book else ("academic_paper" if shelf == "academic_paper" else "nonbook_noise"),
                    "cognitive_load": round(load, 2),
                }
            )
        return {"items": out, "elapsed_ms": res["elapsed_ms"]}

    async def rank_chapters(
        self,
        http: httpx.AsyncClient,
        reader_intent: str,
        candidates: list[dict[str, Any]],
    ) -> dict[str, Any]:
        """Single-pass order-invariant Prism choice ranking across up to 200 chapters (~135ms)."""
        pool = candidates[:200]
        if len(pool) < 2:
            return {"ranked": [(c["id"], 1.0) for c in pool], "elapsed_ms": 0}
        criteria = {
            c["id"]: (
                f"{c['book_title'][:40]} ({SHELF_LABELS.get(c['shelf'], c['shelf'])}, load {c['cognitive_load']:.1f}/4) — "
                f"{c['title'][:54]} ({c['est_min']}m, pp.{c['start_page']}-{c['end_page']})"
                + (f": {c['snippet'][:125]}" if c.get("snippet") else "")
            )
            for c in pool
        }
        res = await self.prism_evaluate(
            http,
            {"reader_request": reader_intent},
            {
                "best_chapter": {
                    "type": "choice",
                    "instructions": (
                        "Pick the single best chapter from the reader's own books that fits their current mood, "
                        "curiosity, cognitive energy, and available time."
                    ),
                    "criteria": criteria,
                }
            },
        )
        probs = ((res.get("answers") or {}).get("best_chapter") or {}).get("probabilities") or {}
        ranked = sorted(((k, float(v)) for k, v in probs.items()), key=lambda kv: kv[1], reverse=True)
        return {"ranked": ranked, "elapsed_ms": res["elapsed_ms"]}

    async def grade_recall(
        self,
        http: httpx.AsyncClient,
        chapter_excerpt: str,
        reader_recall: str,
    ) -> dict[str, Any]:
        """Continuous Prism recall grading (0-4 expected depth + misconception probability)."""
        res = await self.prism_evaluate(
            http,
            {"chapter_excerpt": chapter_excerpt[:4800], "reader_recall": reader_recall[:1600]},
            {
                "recall_depth": {
                    "type": "score",
                    "instructions": "Grade factual accuracy and conceptual completeness of reader_recall against chapter_excerpt.",
                    "criteria": [
                        "Blank, off-topic, or completely wrong",
                        "Vague fragment with almost no concrete mechanism",
                        "Core idea partially right, important specifics missing",
                        "Strong accurate explanation missing 1-2 specific nuances",
                        "Complete, accurate, nuanced synthesis of the chapter",
                    ],
                },
                "has_misconception": {
                    "type": "noul",
                    "instructions": "Does reader_recall contain a clear factual contradiction of chapter_excerpt?",
                },
            },
        )
        ans = res.get("answers") or {}
        depth = float((ans.get("recall_depth") or {}).get("score", 2.0))
        miscon = float((ans.get("has_misconception") or {}).get("noul", 0.0))
        return {
            "depth_score": round(depth, 2),
            "has_misconception": miscon >= 0.45,
            "misconception_prob": round(miscon, 3),
            "elapsed_ms": res["elapsed_ms"],
        }

    async def parse_pdf_slice(
        self,
        http: httpx.AsyncClient,
        pdf_bytes: bytes,
        filename: str,
        language: str = "en-IN",
    ) -> dict[str, Any]:
        """Async Document AI Parse on a <=18-page PDF slice (front-matter OCR rescue or Clean Text Reflow)."""
        t0 = time.perf_counter()
        r = await http.post(
            f"{self._base}/doc-ai/v1/job/parse",
            headers=self._headers,
            files=[("file", (filename, pdf_bytes, "application/pdf"))],
            data={"language": language, "output_format": "md", "content_type": "printed"},
        )
        if r.status_code >= 400:
            raise SarvamAPIError(f"Document AI submit failed ({r.status_code}): {r.text[:300]}", r.status_code)
        job_id = (r.json() or {}).get("job_id") or (r.json() or {}).get("id")
        if not job_id:
            raise SarvamAPIError("Document AI returned no job_id.")

        while True:
            st = await http.get(f"{self._base}/doc-ai/v1/job/{job_id}/status", headers=self._headers)
            if st.status_code >= 400:
                raise SarvamAPIError(f"Document AI status failed ({st.status_code}): {st.text[:240]}", st.status_code)
            sdata = st.json()
            state = str(sdata.get("status") or sdata.get("job_state") or sdata.get("state") or "").lower()
            if state in ("completed", "succeeded", "done", "partial_success", "partially_completed"):
                rr = await http.get(f"{self._base}/doc-ai/v1/job/{job_id}/results", headers=self._headers)
                if rr.status_code >= 400:
                    raise SarvamAPIError(f"Document AI results failed ({rr.status_code}): {rr.text[:240]}", rr.status_code)
                res = rr.json()
                break
            if state in ("failed", "error", "cancelled"):
                raise SarvamAPIError(f"Document AI job {job_id} failed.")
            if time.perf_counter() - t0 > self._timeout:
                raise SarvamAPIError(f"Document AI job {job_id} timed out.")
            await asyncio.sleep(0.75)

        pages_md: list[str] = []
        for doc in res.get("documents") or []:
            for pg in doc.get("pages") or []:
                lines = [_clean_docai_block(b.get("text", "")) for b in (pg.get("blocks") or []) if b.get("text")]
                body = "\n\n".join(ln for ln in lines if ln).strip()
                if body:
                    pages_md.append(body)
        full_md = "\n\n---\n\n".join(pages_md)
        return {"markdown": full_md, "pages": pages_md, "elapsed_s": round(time.perf_counter() - t0, 2)}

    async def chat_json(
        self,
        http: httpx.AsyncClient,
        system_prompt: str,
        user_prompt: str,
        max_tokens: int = 900,
    ) -> dict[str, Any]:
        t0 = time.perf_counter()
        last_err: Exception | None = None
        for attempt in range(2):
            r = await http.post(
                f"{self._base}/v1/chat/completions",
                headers={**self._headers, "Content-Type": "application/json"},
                json={
                    "model": "sarvam-105b",
                    "temperature": 0.25 if attempt == 0 else 0.4,
                    "max_tokens": max_tokens,
                    "reasoning_effort": "low",
                    "response_format": {"type": "json_object"},
                    "messages": [
                        {"role": "system", "content": system_prompt},
                        {"role": "user", "content": user_prompt},
                    ],
                },
            )
            if r.status_code >= 400:
                last_err = SarvamAPIError(f"Sarvam 105B failed ({r.status_code}): {r.text[:300]}", r.status_code)
                continue
            raw = (((r.json().get("choices") or [{}])[0]).get("message") or {}).get("content") or ""
            try:
                parsed = _extract_json_object(raw)
                if parsed:
                    parsed["_elapsed_ms"] = int((time.perf_counter() - t0) * 1000)
                    return parsed
                last_err = SarvamAPIError("Sarvam 105B returned empty JSON object.")
            except Exception as exc:
                last_err = SarvamAPIError(f"Sarvam 105B returned non-JSON: {raw[:200]}")
        raise last_err or SarvamAPIError("Sarvam 105B request failed.")

    async def extract_toc(self, http: httpx.AsyncClient, front_pages_text: str) -> dict[str, Any]:
        return await self.chat_json(
            http,
            (
                "Identify this book's clean title, author (if visible), and table of contents chapters from the front pages. "
                "Return strict JSON: {\"title\": str, \"author\": str, \"chapters\": [{\"title\": str, \"printed_page\": int}]}. "
                "Exclude cover/copyright/preface/index. If no TOC is visible, return chapters as []."
            ),
            front_pages_text[:6500],
            max_tokens=900,
        )

    async def chapter_hook(
        self,
        http: httpx.AsyncClient,
        book_title: str,
        chapter_title: str,
        snippet: str,
    ) -> str:
        """Generate one short intriguing reading question (<=14 words) that tempts the reader to open the chapter."""
        res = await self.chat_json(
            http,
            (
                "Write ONE intriguing, plain-English question (8 to 14 words) that makes a curious reader want to open "
                "this chapter right now. Return strict JSON: {\"hook\": str}. No clickbait, no quotes, no markdown."
            ),
            f"BOOK: {book_title}\nCHAPTER: {chapter_title}\nOPENING:\n{snippet[:700]}",
            max_tokens=160,
        )
        return str(res.get("hook") or "").strip().strip('"“”')

    async def previously_on(
        self,
        http: httpx.AsyncClient,
        book_title: str,
        chapter_title: str,
        prior_text: str,
        past_notes: list[str],
    ) -> dict[str, Any]:
        notes_block = "\n".join(f"- {n}" for n in past_notes[-4:]) if past_notes else "None yet."
        return await self.chat_json(
            http,
            (
                "You write a warm, human two-paragraph margin recap for a reader returning to a book. "
                "Return strict JSON with two arrays: `beats` and `key_terms`. "
                "`beats`: ALWAYS 2 short, natural literary sentences (each 12 to 22 words) summarizing ONLY the key idea "
                "from PRIOR EXCERPT, each as {\"lead\": \"optional 1-2 word key term to bold at start or empty string\", \"body\": \"natural readable sentence\"}. "
                "Avoid robotic keyword labels — write like a thoughtful book editor. "
                "`key_terms`: 6 to 8 specific technical terms or proper nouns from the excerpts for speech dictation "
                "(exclude generic headers like CHAPTER). Plain English only — never LaTeX, markdown, or placeholders."
            ),
            f"BOOK: {book_title}\nNEXT CHAPTER: {chapter_title}\n\nPRIOR EXCERPT:\n{prior_text[:4800]}\n\nPAST NOTES:\n{notes_block}",
            max_tokens=1200,
        )

    async def recall_delta(
        self,
        http: httpx.AsyncClient,
        book_title: str,
        chapter_title: str,
        tagged_pages: str,
        reader_recall: str,
    ) -> dict[str, Any]:
        return await self.chat_json(
            http,
            (
                "You are a warm, incisive book editor responding to a reader's 60-second closed-book recall against tagged chapter pages ([Page N] ...). "
                "Return strict JSON with keys: "
                "`headline` (STRICTLY 5 to 9 words max, non-punitive and truthful: if the reader recalled ANY real mechanism or idea from the chapter—even partially—name what they REMEMBERED in second person, e.g. 'You remembered the role of the KL penalty.'; ONLY say 'This note missed the chapter’s core topic.' if the recall is completely unrelated or factually opposite to the chapter), "
                "`nailed` (0 to 3 ultra-short 2 to 5 word phrases naming concepts actually recalled accurately — return [] only if completely off-topic or wrong, NEVER invent praise), "
                "`missed` (1 to 2 objects for specific details worth revisiting from the text: "
                "{\"lead\": \"2 to 5 word intriguing title like 'Higher scores, worse answers' or 'What DPO leaves out'\", "
                "\"point\": \"one clear, natural sentence under 18 words explaining the nuance\", "
                "\"quote\": \"exact verbatim sentence copied word-for-word with punctuation from that [Page N]\", \"page\": int}), "
                "`one_line_takeaway` (one concise plain-English sentence). "
                "Never invent page numbers not present in [Page N]. Plain English prose only — no LaTeX, underscores, or markdown."
            ),
            f"BOOK: {book_title} — {chapter_title}\n\nSOURCE PAGES:\n{tagged_pages[:4800]}\n\nREADER RECALL:\n{reader_recall[:1600]}",
            max_tokens=1200,
        )

    async def dictate_audio(
        self,
        http: httpx.AsyncClient,
        audio_bytes: bytes,
        filename: str = "recall.webm",
        vocab_hints: list[str] | None = None,
    ) -> dict[str, Any]:
        """Transcribe spoken Feynman recall via Sarvam Dictate (/v2/dictate), with Saaras v4 fallback."""
        suffix = Path(filename).suffix or ".webm"
        wav_bytes = convert_audio_to_wav_16k(audio_bytes, suffix=suffix)
        t0 = time.perf_counter()
        data: dict[str, str] = {}
        if vocab_hints:
            # Seed key technical terms/proper nouns from the chapter
            data["prompt"] = ", ".join(vocab_hints[:15])
        r = await http.post(
            f"{self._base}/v2/dictate",
            headers=self._headers,
            files=[("file", ("recall.wav", wav_bytes, "audio/wav"))],
            data=data,
        )
        if r.status_code == 200:
            body = r.json()
            return {
                "text": (body.get("text") or "").strip(),
                "model": body.get("model") or "dictate",
                "elapsed_ms": int((time.perf_counter() - t0) * 1000),
            }
        # Retry Dictate cleanly without optional prompt field if rejected by strict validator
        if r.status_code == 422 and data:
            r2 = await http.post(
                f"{self._base}/v2/dictate",
                headers=self._headers,
                files=[("file", ("recall.wav", wav_bytes, "audio/wav"))],
            )
            if r2.status_code == 200:
                body = r2.json()
                return {
                    "text": (body.get("text") or "").strip(),
                    "model": body.get("model") or "dictate",
                    "elapsed_ms": int((time.perf_counter() - t0) * 1000),
                }
        # Fallback to Saaras v4
        t1 = time.perf_counter()
        rs = await http.post(
            f"{self._base}/speech-to-text",
            headers=self._headers,
            files=[("file", ("recall.wav", wav_bytes, "audio/wav"))],
            data={"model": "saaras:v4", "mode": "codemix"},
        )
        if rs.status_code >= 400:
            raise SarvamAPIError(f"Dictate/Saaras failed ({rs.status_code}): {rs.text[:260]}", rs.status_code)
        body = rs.json()
        return {
            "text": (body.get("transcript") or "").strip(),
            "model": "saaras:v4",
            "elapsed_ms": int((time.perf_counter() - t1) * 1000),
        }
