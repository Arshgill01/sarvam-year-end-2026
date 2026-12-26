"""FastAPI server for Folio — turn forgotten local PDFs into finishable chapters and remembered ideas."""
from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

import httpx
from fastapi import FastAPI, File, Form, HTTPException, Query, UploadFile
from fastapi.responses import FileResponse, Response
from pydantic import BaseModel

import library as lib_mod
import make_demo_library
import sarvam as sv

ROOT = Path(__file__).resolve().parent
STATIC_DIR = ROOT / "static"

app = FastAPI(title="Folio", version="1.0.0")

_store: lib_mod.LibraryStore | None = None


def get_store() -> lib_mod.LibraryStore:
    global _store
    if _store is None:
        _store = lib_mod.LibraryStore()
    return _store


def get_sarvam() -> sv.SarvamClient | None:
    key = os.environ.get("SARVAM_API_KEY", "").strip()
    return sv.SarvamClient(key) if key else None


def _default_mac_folders() -> list[str]:
    home = Path.home()
    out = []
    for name in ("Downloads", "Documents"):
        p = home / name
        if p.is_dir():
            out.append(str(p))
    return out


class ScanRequest(BaseModel):
    preset: str = "demo"  # "demo" | "mac_default" | "custom"
    folders: list[str] = []
    clear_existing: bool = True
    max_files: int = 45
    min_pages: int = 12


class RecommendRequest(BaseModel):
    intent: str
    max_minutes: int | None = None


class OverrideRequest(BaseModel):
    override: str | None = None  # "book" | "hide" | None


class RecallRequest(BaseModel):
    chapter_id: str
    transcript: str
    input_mode: str = "text"


@app.get("/")
async def index() -> FileResponse:
    return FileResponse(STATIC_DIR / "index.html")


@app.get("/api/health")
async def health() -> dict[str, Any]:
    store = get_store()
    demo_dir = make_demo_library.ensure_demo_library()
    return {
        "status": "ok",
        "live_api_configured": bool(os.environ.get("SARVAM_API_KEY", "").strip()),
        "book_count": store.count_books(),
        "demo_dir": str(demo_dir),
        "memory_dir": str(store.memory_dir),
        "default_mac_folders": _default_mac_folders(),
    }


@app.get("/api/library")
async def get_library() -> dict[str, Any]:
    store = get_store()
    if store.count_books() == 0:
        demo_dir = make_demo_library.ensure_demo_library()
        await store.scan_folders([demo_dir], sarvam=get_sarvam(), min_pages=4, max_files=30, clear_existing=False)
    state = store.get_library_state()
    state["live_api_configured"] = bool(os.environ.get("SARVAM_API_KEY", "").strip())
    return state


@app.post("/api/scan")
async def scan_folders(req: ScanRequest) -> dict[str, Any]:
    store = get_store()
    if req.preset == "demo":
        folders = [make_demo_library.ensure_demo_library()]
        min_pages = 4
    elif req.preset == "mac_default":
        folders = [Path(p) for p in _default_mac_folders()]
        min_pages = max(8, req.min_pages)
    else:
        folders = [Path(p).expanduser() for p in req.folders if p.strip()]
        min_pages = max(4, req.min_pages)

    valid = [f for f in folders if f.exists() and f.is_dir()]
    if not valid:
        raise HTTPException(status_code=400, detail="No valid readable folder found for the supplied path(s).")

    stats = await store.scan_folders(
        valid,
        sarvam=get_sarvam(),
        min_pages=min_pages,
        max_files=min(150, max(5, req.max_files)),
        clear_existing=req.clear_existing,
    )
    state = store.get_library_state()
    state["scan_stats"] = stats
    state["live_api_configured"] = bool(os.environ.get("SARVAM_API_KEY", "").strip())
    return state


@app.get("/api/books/{book_id}")
async def get_book(book_id: str) -> dict[str, Any]:
    book = get_store().get_book(book_id)
    if not book:
        raise HTTPException(status_code=404, detail="Book not found.")
    return book


@app.post("/api/books/{book_id}/override")
async def override_book(book_id: str, req: OverrideRequest) -> dict[str, Any]:
    if req.override not in (None, "book", "hide"):
        raise HTTPException(status_code=400, detail="override must be 'book', 'hide', or null.")
    return get_store().set_user_override(book_id, req.override)


@app.post("/api/books/{book_id}/rescue")
async def rescue_book(book_id: str) -> dict[str, Any]:
    sarvam = get_sarvam()
    if not sarvam:
        raise HTTPException(status_code=400, detail="Set SARVAM_API_KEY to rescue scanned PDFs via Document AI.")
    try:
        res = await get_store().rescue_scanned_book(book_id, sarvam)
        res["library"] = get_store().get_library_state()
        return res
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except sv.SarvamAPIError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc


@app.get("/api/books/{book_id}/cover")
async def get_cover(book_id: str) -> FileResponse:
    p = get_store().get_cover_path(book_id)
    if not p:
        raise HTTPException(status_code=404, detail="Cover not found.")
    return FileResponse(p, media_type="image/jpeg", headers={"Cache-Control": "public, max-age=3600"})


@app.get("/api/books/{book_id}/page/{page_num}")
async def get_page_image(book_id: str, page_num: int, dpi: int = Query(default=165, ge=90, le=240)) -> Response:
    try:
        png = get_store().render_page_png(book_id, page_num, dpi=dpi)
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    return Response(content=png, media_type="image/png", headers={"Cache-Control": "public, max-age=300"})


@app.post("/api/recommend")
async def recommend(req: RecommendRequest) -> dict[str, Any]:
    intent = req.intent.strip()
    if len(intent) < 2:
        raise HTTPException(status_code=400, detail="Enter a mood, topic, or time budget.")
    try:
        return await get_store().recommend_chapters(intent, sarvam=get_sarvam(), max_minutes=req.max_minutes)
    except sv.SarvamAPIError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc


class ProgressRequest(BaseModel):
    page: int


@app.post("/api/chapters/{chapter_id}/progress")
async def save_progress(chapter_id: str, req: ProgressRequest) -> dict[str, Any]:
    try:
        return get_store().save_chapter_progress(chapter_id, req.page)
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@app.post("/api/chapters/{chapter_id}/reflow")
async def chapter_reflow(chapter_id: str) -> dict[str, Any]:
    try:
        return await get_store().get_chapter_reflow(chapter_id, sarvam=get_sarvam())
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except sv.SarvamAPIError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc


@app.post("/api/chapters/{chapter_id}/recap")
async def chapter_recap(chapter_id: str) -> dict[str, Any]:
    try:
        return await get_store().get_previously_on(chapter_id, sarvam=get_sarvam())
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except sv.SarvamAPIError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc


@app.post("/api/dictate")
async def dictate(
    file: UploadFile = File(...),
    vocab_json: str = Form(default="[]"),
) -> dict[str, Any]:
    sarvam = get_sarvam()
    if not sarvam:
        raise HTTPException(status_code=400, detail="Set SARVAM_API_KEY to transcribe spoken recall via Sarvam Dictate.")
    raw = await file.read()
    if len(raw) < 256:
        raise HTTPException(status_code=400, detail="Audio recording was too short.")
    try:
        vocab = json.loads(vocab_json)
        if not isinstance(vocab, list):
            vocab = []
    except json.JSONDecodeError:
        vocab = []
    try:
        async with httpx.AsyncClient(timeout=45.0) as http:
            return await sarvam.dictate_audio(http, raw, filename=file.filename or "recall.webm", vocab_hints=[str(v) for v in vocab])
    except sv.SarvamAPIError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc


@app.post("/api/recall")
async def submit_recall(req: RecallRequest) -> dict[str, Any]:
    try:
        result = await get_store().evaluate_recall(
            req.chapter_id,
            req.transcript,
            input_mode=req.input_mode,
            sarvam=get_sarvam(),
        )
        result["library"] = get_store().get_library_state()
        return result
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except sv.SarvamAPIError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc
