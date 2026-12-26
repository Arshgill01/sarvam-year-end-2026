"""Async REST client for Sarvam Document AI, Mayura v1, Prism, and Sarvam 105B."""
from __future__ import annotations

import asyncio
import html
import json
import re
import time
from typing import Any

import httpx

SARVAM_BASE_URL = "https://api.sarvam.ai"


class SarvamAPIError(RuntimeError):
    """Raised when a Sarvam API call fails or returns an invalid payload."""

    def __init__(self, message: str, status_code: int | None = None):
        super().__init__(message)
        self.status_code = status_code


def _strip_html_table_to_lines(text: str) -> str:
    """Convert Document AI HTML table blocks into clean plain-text lines for Mayura."""
    if "<" not in text:
        return text.strip()
    # Turn table rows into 'Key: Value' lines so Mayura never drops markup-adjacent tokens
    rows = re.findall(r"<tr[^>]*>(.*?)</tr>", text, flags=re.IGNORECASE | re.DOTALL)
    if rows:
        lines = []
        for row in rows:
            cells = re.findall(r"<t[dh][^>]*>(.*?)</t[dh]>", row, flags=re.IGNORECASE | re.DOTALL)
            cleaned = [
                " ".join(html.unescape(re.sub(r"<[^>]+>", " ", c)).split())
                for c in cells
            ]
            cleaned = [c for c in cleaned if c]
            if len(cleaned) >= 2:
                lines.append(f"{cleaned[0]}: {' | '.join(cleaned[1:])}")
            elif cleaned:
                lines.append(cleaned[0])
        if lines:
            return "\n".join(lines)
    plain = html.unescape(re.sub(r"<[^>]+>", " ", text))
    return "\n".join(" ".join(line.split()) for line in plain.splitlines() if line.strip())


def detect_indic_language(text: str) -> tuple[str, str]:
    """Deterministically detect dominant Indian script via Unicode blocks."""
    counts = {
        "devanagari": sum(1 for c in text if "\u0900" <= c <= "\u097F"),
        "tamil": sum(1 for c in text if "\u0B80" <= c <= "\u0BFF"),
        "kannada": sum(1 for c in text if "\u0C80" <= c <= "\u0CFF"),
        "bengali": sum(1 for c in text if "\u0980" <= c <= "\u09FF"),
        "telugu": sum(1 for c in text if "\u0C00" <= c <= "\u0C7F"),
        "gujarati": sum(1 for c in text if "\u0A80" <= c <= "\u0AFF"),
        "malayalam": sum(1 for c in text if "\u0D00" <= c <= "\u0D7F"),
        "gurmukhi": sum(1 for c in text if "\u0A00" <= c <= "\u0A7F"),
    }
    best_script, best_count = max(counts.items(), key=lambda kv: kv[1])
    if best_count < 8:
        return ("en-IN", "English")
    if best_script == "devanagari":
        # Distinguish Marathi-specific markers from Hindi (avoid shared words like 'दिनांक')
        marathi_markers = ("महाराष्ट्र", "महावितरण", "ग्राहकाचे", "ग्राहक नाव", "देयक", "पत्ता", "फ्लॅट", "पुणे", "रक्कम", "ळ")
        if any(m in text for m in marathi_markers):
            return ("mr-IN", "Marathi")
        return ("hi-IN", "Hindi")
    mapping = {
        "tamil": ("ta-IN", "Tamil"),
        "kannada": ("kn-IN", "Kannada"),
        "bengali": ("bn-IN", "Bengali"),
        "telugu": ("te-IN", "Telugu"),
        "gujarati": ("gu-IN", "Gujarati"),
        "malayalam": ("ml-IN", "Malayalam"),
        "gurmukhi": ("pa-IN", "Punjabi"),
    }
    return mapping[best_script]


class SarvamClient:
    """Thin async client wrapping Sarvam's public REST APIs."""

    def __init__(self, api_key: str, base_url: str = SARVAM_BASE_URL, timeout_s: float = 60.0):
        key = api_key.strip()
        if not key:
            raise SarvamAPIError("SARVAM_API_KEY is empty.")
        self._key = key
        self._base = base_url.rstrip("/")
        self._timeout = timeout_s

    @property
    def _auth_headers(self) -> dict[str, str]:
        return {"api-subscription-key": self._key}

    async def _poll_doc_ai(self, client: httpx.AsyncClient, job_id: str, poll_interval_s: float = 0.7) -> dict[str, Any]:
        t0 = time.perf_counter()
        while True:
            r = await client.get(f"{self._base}/doc-ai/v1/job/{job_id}/status", headers=self._auth_headers)
            if r.status_code >= 400:
                raise SarvamAPIError(f"Document AI status failed ({r.status_code}): {r.text[:300]}", r.status_code)
            data = r.json()
            state = str(data.get("status") or data.get("job_state") or data.get("state") or "").lower()
            if state in ("completed", "succeeded", "done", "partial_success", "partially_completed"):
                rr = await client.get(f"{self._base}/doc-ai/v1/job/{job_id}/results", headers=self._auth_headers)
                if rr.status_code >= 400:
                    raise SarvamAPIError(f"Document AI results failed ({rr.status_code}): {rr.text[:300]}", rr.status_code)
                return rr.json()
            if state in ("failed", "error", "cancelled"):
                raise SarvamAPIError(f"Document AI job {job_id} failed: {json.dumps(data)[:300]}")
            if time.perf_counter() - t0 > self._timeout:
                raise SarvamAPIError(f"Document AI job {job_id} timed out after {self._timeout:.0f}s.")
            await asyncio.sleep(poll_interval_s)

    async def split_pdf(
        self,
        client: httpx.AsyncClient,
        pdf_bytes: bytes,
        filename: str,
        categories: list[dict[str, str]],
    ) -> dict[str, Any]:
        t0 = time.perf_counter()
        cfg = {"config": {"classify_segments": True, "categories": categories}}
        files = [
            ("file", (filename, pdf_bytes, "application/pdf")),
            ("request", (None, json.dumps(cfg), "application/json")),
        ]
        r = await client.post(f"{self._base}/doc-ai/v1/job/split", headers=self._auth_headers, files=files)
        if r.status_code >= 400:
            raise SarvamAPIError(f"Document AI split submit failed ({r.status_code}): {r.text[:300]}", r.status_code)
        body = r.json()
        job_id = body.get("job_id") or body.get("id")
        if not job_id:
            raise SarvamAPIError("Document AI split returned no job_id.")
        res = await self._poll_doc_ai(client, job_id)
        segments = (res.get("result") or {}).get("segments") or []
        return {
            "job_id": job_id,
            "elapsed_s": round(time.perf_counter() - t0, 2),
            "segments": segments,
            "raw": res,
        }

    async def parse_file(
        self,
        client: httpx.AsyncClient,
        file_bytes: bytes,
        filename: str,
        mime_type: str,
        language: str = "indic",
        content_type: str = "printed",
    ) -> dict[str, Any]:
        t0 = time.perf_counter()
        files = [("file", (filename, file_bytes, mime_type))]
        data = {"language": language, "output_format": "md", "content_type": content_type}
        r = await client.post(f"{self._base}/doc-ai/v1/job/parse", headers=self._auth_headers, files=files, data=data)
        if r.status_code >= 400:
            raise SarvamAPIError(f"Document AI parse submit failed ({r.status_code}): {r.text[:300]}", r.status_code)
        body = r.json()
        job_id = body.get("job_id") or body.get("id")
        if not job_id:
            raise SarvamAPIError("Document AI parse returned no job_id.")
        res = await self._poll_doc_ai(client, job_id)
        pages_out = []
        for doc in res.get("documents") or []:
            for pg in doc.get("pages") or []:
                blocks = pg.get("blocks") or []
                clean_blocks = []
                clean_lines = []
                for b in blocks:
                    raw_t = b.get("text", "")
                    if not raw_t:
                        continue
                    plain_t = _strip_html_table_to_lines(raw_t)
                    if plain_t:
                        clean_lines.append(plain_t)
                    bbox = b.get("bbox_norm")
                    if isinstance(bbox, list) and len(bbox) == 4:
                        clean_blocks.append(
                            {
                                "block_id": b.get("block_id", ""),
                                "layout_tag": b.get("layout_tag", ""),
                                "text": plain_t,
                                "bbox_norm": [float(v) for v in bbox],
                            }
                        )
                pages_out.append(
                    {
                        "page_num": pg.get("page_num", 1),
                        "rotation_cw": int(pg.get("rotation_cw") or 0),
                        "width": int(pg.get("image_width") or 0),
                        "height": int(pg.get("image_height") or 0),
                        "plain_text": "\n".join(clean_lines).strip(),
                        "blocks": clean_blocks,
                    }
                )
        full_text = "\n\n".join(p["plain_text"] for p in pages_out if p["plain_text"]).strip()
        primary_rotation = pages_out[0]["rotation_cw"] if pages_out else 0
        primary_blocks = pages_out[0]["blocks"] if pages_out else []
        return {
            "job_id": job_id,
            "elapsed_s": round(time.perf_counter() - t0, 2),
            "rotation_cw": primary_rotation,
            "pages": pages_out,
            "blocks": primary_blocks,
            "plain_text": full_text,
        }

    async def translate_formal(
        self,
        client: httpx.AsyncClient,
        text: str,
        source_language_code: str,
        target_language_code: str = "en-IN",
    ) -> dict[str, Any]:
        t0 = time.perf_counter()
        headers = {**self._auth_headers, "Content-Type": "application/json"}
        # Chunk cleanly under 900 chars on line boundaries to avoid Mayura length limits
        chunks: list[str] = []
        buf: list[str] = []
        buf_len = 0
        for line in text.splitlines():
            line = line.strip()
            if not line:
                continue
            if buf_len + len(line) + 1 > 850 and buf:
                chunks.append("\n".join(buf))
                buf = [line]
                buf_len = len(line)
            else:
                buf.append(line)
                buf_len += len(line) + 1
        if buf:
            chunks.append("\n".join(buf))
        if not chunks:
            return {"translated_text": "", "elapsed_ms": 0}

        translated_parts = []
        for chunk in chunks:
            payload = {
                "input": chunk,
                "source_language_code": source_language_code,
                "target_language_code": target_language_code,
                "model": "mayura:v1",
                "mode": "formal",
                "numerals_format": "international",
            }
            r = await client.post(f"{self._base}/translate", headers=headers, json=payload)
            if r.status_code >= 400:
                raise SarvamAPIError(f"Mayura translate failed ({r.status_code}): {r.text[:300]}", r.status_code)
            translated_parts.append(r.json().get("translated_text", "").strip())

        return {
            "translated_text": "\n".join(p for p in translated_parts if p),
            "elapsed_ms": int((time.perf_counter() - t0) * 1000),
        }

    async def prism_evaluate(
        self,
        client: httpx.AsyncClient,
        state: dict[str, Any] | str,
        questions: dict[str, dict[str, Any]],
    ) -> dict[str, Any]:
        t0 = time.perf_counter()
        headers = {**self._auth_headers, "Content-Type": "application/json"}
        payload = {"model": "sarvam-prism", "state": state, "questions": questions}
        r = await client.post(f"{self._base}/v2/systemone", headers=headers, json=payload)
        if r.status_code >= 400:
            raise SarvamAPIError(f"Sarvam Prism failed ({r.status_code}): {r.text[:300]}", r.status_code)
        data = r.json()
        data["elapsed_ms"] = int((time.perf_counter() - t0) * 1000)
        return data

    async def chat_json(
        self,
        client: httpx.AsyncClient,
        system_prompt: str,
        user_prompt: str,
        model: str = "sarvam-105b",
    ) -> dict[str, Any]:
        t0 = time.perf_counter()
        headers = {**self._auth_headers, "Content-Type": "application/json"}
        payload = {
            "model": model,
            "temperature": 0.0,
            "max_tokens": 900,
            "reasoning_effort": "low",
            "response_format": {"type": "json_object"},
            "messages": [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_prompt},
            ],
        }
        r = await client.post(f"{self._base}/v1/chat/completions", headers=headers, json=payload)
        if r.status_code >= 400:
            raise SarvamAPIError(f"Sarvam 105B failed ({r.status_code}): {r.text[:300]}", r.status_code)
        data = r.json()
        raw = (((data.get("choices") or [{}])[0]).get("message") or {}).get("content") or "{}"
        # Strip optional reasoning tags or code fences
        cleaned = re.sub(r"<think>.*?</think>", "", raw, flags=re.DOTALL).strip()
        fence = re.search(r"```(?:json)?\s*(\{.*?\})\s*```", cleaned, flags=re.DOTALL)
        if fence:
            cleaned = fence.group(1)
        else:
            brace = re.search(r"(\{.*\})", cleaned, flags=re.DOTALL)
            if brace:
                cleaned = brace.group(1)
        try:
            parsed = json.loads(cleaned)
        except json.JSONDecodeError as exc:
            raise SarvamAPIError(f"Sarvam 105B returned non-JSON output: {cleaned[:200]}") from exc
        parsed["_elapsed_ms"] = int((time.perf_counter() - t0) * 1000)
        return parsed
