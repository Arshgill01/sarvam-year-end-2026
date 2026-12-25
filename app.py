"""FastAPI server for Packet Finisher."""
from __future__ import annotations

import os
from pathlib import Path
from typing import Any

from fastapi import FastAPI, File, Form, HTTPException, UploadFile
from fastapi.responses import FileResponse, JSONResponse, Response
from pydantic import BaseModel

import pipeline
from sarvam_client import SarvamAPIError

ROOT = Path(__file__).resolve().parent
SAMPLES_DIR = ROOT / "samples"
STATIC_DIR = ROOT / "static"

app = FastAPI(title="Packet Finisher", version="0.1.0")

# In-memory session store (bounded, single-user local/demo runtime)
SESSIONS: dict[str, pipeline.PacketSession] = {}
MAX_SESSIONS = 24


def _save_session(session: pipeline.PacketSession) -> pipeline.PacketSession:
    if len(SESSIONS) >= MAX_SESSIONS:
        oldest = next(iter(SESSIONS))
        del SESSIONS[oldest]
    SESSIONS[session.session_id] = session
    return session


def _get_session(session_id: str) -> pipeline.PacketSession:
    session = SESSIONS.get(session_id)
    if not session:
        raise HTTPException(status_code=404, detail="Session not found. Run a packet first.")
    return session


class DecisionRequest(BaseModel):
    decision: str  # "include" | "different_people" | "pending"
    statement: str | None = None


@app.get("/")
def index() -> FileResponse:
    return FileResponse(STATIC_DIR / "index.html")


@app.get("/api/health")
def health() -> dict[str, Any]:
    return {
        "status": "ok",
        "live_api_configured": bool(os.environ.get("SARVAM_API_KEY", "").strip()),
        "samples_present": (SAMPLES_DIR / "merged_cybercafe_scan.pdf").is_file(),
        "portals": list(pipeline.PORTAL_SCHEMAS.keys()),
    }


@app.post("/api/sample")
async def run_sample(live: bool = False, max_kb: int = 200) -> JSONResponse:
    """Load the realistic multi-script Education Loan sample bundle (live Sarvam or recorded trace)."""
    if not (SAMPLES_DIR / "merged_cybercafe_scan.pdf").is_file():
        raise HTTPException(status_code=500, detail="Sample fixtures missing in samples/.")
    api_key = os.environ.get("SARVAM_API_KEY", "").strip()
    if live:
        if not api_key:
            raise HTTPException(
                status_code=400,
                detail="SARVAM_API_KEY is not set. Export SARVAM_API_KEY to run live Sarvam calls.",
            )
        sample_files = [
            ("merged_cybercafe_scan.pdf", (SAMPLES_DIR / "merged_cybercafe_scan.pdf").read_bytes(), "application/pdf"),
            ("marathi_bill_sideways.jpg", (SAMPLES_DIR / "marathi_bill_sideways.jpg").read_bytes(), "image/jpeg"),
            ("tamil_bill_expired.jpg", (SAMPLES_DIR / "tamil_bill_expired.jpg").read_bytes(), "image/jpeg"),
        ]
        try:
            session = await pipeline.run_live_pipeline(sample_files, api_key=api_key, max_kb=max_kb)
        except SarvamAPIError as exc:
            raise HTTPException(status_code=502, detail=str(exc)) from exc
    else:
        session = pipeline.run_recorded_sample_pipeline(SAMPLES_DIR, max_kb=max_kb)
    _save_session(session)
    return JSONResponse(session.to_public_dict())


@app.post("/api/process")
async def process_upload(
    files: list[UploadFile] = File(...),
    portal_id: str = Form("education_loan_kyc"),
    max_kb: int = Form(200),
) -> JSONResponse:
    """Process real user-uploaded PDFs/images through Sarvam Document AI, Mayura, Prism, and 105B."""
    api_key = os.environ.get("SARVAM_API_KEY", "").strip()
    if not api_key:
        raise HTTPException(
            status_code=400,
            detail="SARVAM_API_KEY is required to process custom uploads. Set SARVAM_API_KEY in your shell and restart the server, or inspect the built-in sample bundle.",
        )
    if not files:
        raise HTTPException(status_code=400, detail="Upload at least one PDF, JPEG, or PNG file.")
    if len(files) > 10:
        raise HTTPException(status_code=400, detail="Upload up to 10 files at once.")

    payloads: list[tuple[str, bytes, str]] = []
    for uf in files:
        raw = await uf.read()
        if not raw:
            continue
        if len(raw) > 15 * 1024 * 1024:
            raise HTTPException(status_code=400, detail=f"{uf.filename} exceeds 15 MB limit.")
        fname = Path(uf.filename or "upload.bin").name
        ext = Path(fname).suffix.lower()
        if ext not in (".pdf", ".jpg", ".jpeg", ".png"):
            raise HTTPException(status_code=400, detail=f"Unsupported file type: {fname}. Use PDF, JPG, or PNG.")
        mime = uf.content_type or ("application/pdf" if ext == ".pdf" else "image/jpeg")
        payloads.append((fname, raw, mime))

    if not payloads:
        raise HTTPException(status_code=400, detail="All uploaded files were empty.")

    try:
        session = await pipeline.run_live_pipeline(
            payloads,
            api_key=api_key,
            portal_id=portal_id,
            max_kb=max(60, min(max_kb, 5000)),
        )
    except SarvamAPIError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc

    _save_session(session)
    return JSONResponse(session.to_public_dict())


@app.post("/api/sessions/{session_id}/decision")
def set_affidavit_decision(session_id: str, body: DecisionRequest) -> JSONResponse:
    session = _get_session(session_id)
    if body.decision not in ("include", "different_people", "pending"):
        raise HTTPException(status_code=400, detail="Invalid decision.")
    session.affidavit_decision = body.decision
    if body.statement is not None and body.statement.strip():
        session.affidavit_statement = body.statement.strip()
    pipeline.finalize_session_artifacts(session)
    return JSONResponse(session.to_public_dict())


@app.get("/api/sessions/{session_id}/zip")
def download_zip(session_id: str) -> Response:
    session = _get_session(session_id)
    return Response(
        content=session.zip_bytes,
        media_type="application/zip",
        headers={"Content-Disposition": f'attachment; filename="{session.zip_filename}"'},
    )


@app.get("/api/sessions/{session_id}/pdf/{filename}")
def view_pdf(session_id: str, filename: str) -> Response:
    session = _get_session(session_id)
    safe_name = Path(filename).name
    data = session.pdf_store.get(safe_name)
    if not data:
        raise HTTPException(status_code=404, detail="PDF not found in packet.")
    return Response(
        content=data,
        media_type="application/pdf",
        headers={"Content-Disposition": f'inline; filename="{safe_name}"'},
    )
