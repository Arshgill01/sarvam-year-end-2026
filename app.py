"""FastAPI server for Packet Finisher (dynamic portal compiler, live SSE progress, real PDF/ZIP engine)."""
from __future__ import annotations

import asyncio
import json
import os
import uuid
from pathlib import Path
from typing import Any

from fastapi import FastAPI, File, Form, HTTPException, UploadFile
from fastapi.responses import FileResponse, JSONResponse, Response, StreamingResponse
from pydantic import BaseModel

import contracts
import pipeline
from sarvam_client import SarvamAPIError

ROOT = Path(__file__).resolve().parent
SAMPLES_DIR = ROOT / "samples"
STATIC_DIR = ROOT / "static"

app = FastAPI(title="Packet Finisher", version="0.2.0")

SESSIONS: dict[str, pipeline.PacketSession] = {}
JOBS: dict[str, dict[str, Any]] = {}
MAX_SESSIONS = 24


def _save_session(session: pipeline.PacketSession) -> pipeline.PacketSession:
    if len(SESSIONS) >= MAX_SESSIONS:
        del SESSIONS[next(iter(SESSIONS))]
    SESSIONS[session.session_id] = session
    return session


def _get_session(session_id: str) -> pipeline.PacketSession:
    session = SESSIONS.get(session_id)
    if not session:
        raise HTTPException(status_code=404, detail="Session not found. Run a packet first.")
    return session


class CompileContractRequest(BaseModel):
    requirements_text: str


class SampleRequest(BaseModel):
    contract_id: str = "sbi_education_loan"
    contract: dict[str, Any] | None = None
    live: bool = False
    bundle: str = "default"  # "default" | "five_lang"
    verify_ocr: bool = True


class DecisionRequest(BaseModel):
    decision: str  # "include" | "different_people" | "pending"
    statement: str | None = None


class ReassignRequest(BaseModel):
    doc_id: str
    slot_id: str
    max_kb: int | None = None


@app.get("/")
def index() -> FileResponse:
    return FileResponse(STATIC_DIR / "index.html")


@app.get("/api/health")
def health() -> dict[str, Any]:
    return {
        "status": "ok",
        "live_api_configured": bool(os.environ.get("SARVAM_API_KEY", "").strip()),
        "samples_present": (SAMPLES_DIR / "merged_cybercafe_scan.pdf").is_file(),
        "five_lang_samples_present": (
            (SAMPLES_DIR / "kannada_bescom_bill.jpg").is_file()
            and (SAMPLES_DIR / "bengali_income_cert.jpg").is_file()
        ),
        "contracts": list(contracts.BUILTIN_CONTRACTS.values()),
    }


@app.get("/api/contracts")
def list_contracts() -> JSONResponse:
    return JSONResponse({"contracts": list(contracts.BUILTIN_CONTRACTS.values())})


@app.post("/api/contract/compile")
async def compile_contract(body: CompileContractRequest) -> JSONResponse:
    """Compile arbitrary pasted Indian portal checklist instructions into a strict PortalContract."""
    text = body.requirements_text.strip()
    if len(text) < 8:
        raise HTTPException(status_code=400, detail="Paste at least one portal upload requirement.")
    api_key = os.environ.get("SARVAM_API_KEY", "").strip()
    if api_key:
        try:
            compiled, elapsed_ms = await contracts.compile_contract_live(text, api_key=api_key)
            return JSONResponse({"contract": compiled, "mode": "sarvam_105b", "elapsed_ms": elapsed_ms})
        except SarvamAPIError as exc:
            raise HTTPException(status_code=502, detail=str(exc)) from exc
    compiled = contracts.compile_contract_offline(text)
    return JSONResponse({"contract": compiled, "mode": "offline_parser", "elapsed_ms": 1})


def _sample_file_payloads(bundle: str) -> list[tuple[str, bytes, str]]:
    files = [
        ("merged_cybercafe_scan.pdf", (SAMPLES_DIR / "merged_cybercafe_scan.pdf").read_bytes(), "application/pdf"),
        ("marathi_bill_sideways.jpg", (SAMPLES_DIR / "marathi_bill_sideways.jpg").read_bytes(), "image/jpeg"),
        ("tamil_bill_expired.jpg", (SAMPLES_DIR / "tamil_bill_expired.jpg").read_bytes(), "image/jpeg"),
    ]
    if bundle == "five_lang":
        for fname in ("kannada_bescom_bill.jpg", "bengali_income_cert.jpg"):
            p = SAMPLES_DIR / fname
            if p.is_file():
                files.append((fname, p.read_bytes(), "image/jpeg"))
    return files


@app.post("/api/sample")
async def run_sample(body: SampleRequest | None = None, live: bool = False, contract_id: str = "sbi_education_loan", bundle: str = "default") -> JSONResponse:
    """Load the synthetic sample bundle against any built-in or custom compiled PortalContract."""
    req = body or SampleRequest(contract_id=contract_id, live=live, bundle=bundle)
    if not (SAMPLES_DIR / "merged_cybercafe_scan.pdf").is_file():
        raise HTTPException(status_code=500, detail="Sample fixtures missing in samples/.")
    active_contract = contracts.normalize_contract(req.contract) if req.contract else contracts.get_contract(req.contract_id)

    if req.live:
        api_key = os.environ.get("SARVAM_API_KEY", "").strip()
        if not api_key:
            raise HTTPException(status_code=400, detail="SARVAM_API_KEY is not set. Export it to run live Sarvam calls.")
        try:
            session = await pipeline.run_live_pipeline(
                _sample_file_payloads(req.bundle),
                api_key=api_key,
                contract=active_contract,
                verify_ocr=req.verify_ocr,
            )
        except SarvamAPIError as exc:
            raise HTTPException(status_code=502, detail=str(exc)) from exc
    else:
        session = pipeline.run_recorded_sample_pipeline(SAMPLES_DIR, contract=active_contract, bundle=req.bundle)

    _save_session(session)
    return JSONResponse(session.to_public_dict())


def _read_uploaded_payloads(files: list[UploadFile], raw_list: list[bytes]) -> list[tuple[str, bytes, str]]:
    payloads: list[tuple[str, bytes, str]] = []
    for uf, raw in zip(files, raw_list):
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
    return payloads


@app.post("/api/process")
async def process_upload(
    files: list[UploadFile] = File(...),
    contract_id: str = Form("sbi_education_loan"),
    contract_json: str = Form(""),
    verify_ocr: bool = Form(True),
) -> JSONResponse:
    """Synchronous live upload endpoint (convenient for curl/tests)."""
    api_key = os.environ.get("SARVAM_API_KEY", "").strip()
    if not api_key:
        raise HTTPException(
            status_code=400,
            detail="SARVAM_API_KEY is required for live uploads. Export SARVAM_API_KEY and restart, or inspect the built-in sample bundle.",
        )
    if not files or len(files) > 10:
        raise HTTPException(status_code=400, detail="Upload between 1 and 10 files.")

    raw_list = [await uf.read() for uf in files]
    payloads = _read_uploaded_payloads(files, raw_list)
    active_contract = (
        contracts.normalize_contract(json.loads(contract_json))
        if contract_json.strip()
        else contracts.get_contract(contract_id)
    )
    try:
        session = await pipeline.run_live_pipeline(
            payloads, api_key=api_key, contract=active_contract, verify_ocr=verify_ocr
        )
    except SarvamAPIError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc

    _save_session(session)
    return JSONResponse(session.to_public_dict())


@app.post("/api/jobs/start")
async def start_streamed_job(
    files: list[UploadFile] = File(default=[]),
    use_sample: bool = Form(False),
    bundle: str = Form("default"),
    contract_id: str = Form("sbi_education_loan"),
    contract_json: str = Form(""),
    verify_ocr: bool = Form(True),
) -> JSONResponse:
    """Start a live Sarvam run and return job_id for real-time SSE progress streaming."""
    api_key = os.environ.get("SARVAM_API_KEY", "").strip()
    if not api_key:
        raise HTTPException(
            status_code=400,
            detail="SARVAM_API_KEY is required for live Sarvam runs. Export SARVAM_API_KEY and restart, or use the sample replay.",
        )
    active_contract = (
        contracts.normalize_contract(json.loads(contract_json))
        if contract_json.strip()
        else contracts.get_contract(contract_id)
    )
    if use_sample:
        payloads = _sample_file_payloads(bundle)
    else:
        if not files or len(files) > 10:
            raise HTTPException(status_code=400, detail="Upload between 1 and 10 files.")
        raw_list = [await uf.read() for uf in files]
        payloads = _read_uploaded_payloads(files, raw_list)

    job_id = uuid.uuid4().hex[:12]
    queue: asyncio.Queue[dict[str, Any]] = asyncio.Queue()
    JOBS[job_id] = {"queue": queue, "done": False}

    async def runner() -> None:
        async def on_progress(step: str, detail: str) -> None:
            await queue.put({"event": "progress", "step": step, "detail": detail})

        try:
            session = await pipeline.run_live_pipeline(
                payloads,
                api_key=api_key,
                contract=active_contract,
                verify_ocr=verify_ocr,
                on_progress=on_progress,
            )
            _save_session(session)
            await queue.put({"event": "done", "session": session.to_public_dict()})
        except Exception as exc:
            await queue.put({"event": "error", "detail": str(exc)})
        finally:
            JOBS[job_id]["done"] = True

    asyncio.create_task(runner())
    return JSONResponse({"job_id": job_id})


@app.get("/api/jobs/{job_id}/events")
async def job_events(job_id: str) -> StreamingResponse:
    job = JOBS.get(job_id)
    if not job:
        raise HTTPException(status_code=404, detail="Job not found.")
    queue: asyncio.Queue[dict[str, Any]] = job["queue"]

    async def event_stream():
        try:
            while True:
                item = await asyncio.wait_for(queue.get(), timeout=90.0)
                ev = item["event"]
                yield f"event: {ev}\ndata: {json.dumps(item, ensure_ascii=False)}\n\n"
                if ev in ("done", "error"):
                    break
        except asyncio.TimeoutError:
            yield 'event: error\ndata: {"event":"error","detail":"Job stream timed out"}\n\n'
        finally:
            JOBS.pop(job_id, None)

    return StreamingResponse(event_stream(), media_type="text/event-stream")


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


@app.post("/api/sessions/{session_id}/reassign")
def reassign_slot(session_id: str, body: ReassignRequest) -> JSONResponse:
    session = _get_session(session_id)
    try:
        pipeline.reassign_document_slot(session, body.doc_id, body.slot_id, body.max_kb)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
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
        raise HTTPException(status_code=404, detail="File not found in packet.")
    media = "image/jpeg" if safe_name.lower().endswith(".jpg") else "application/pdf"
    return Response(
        content=data,
        media_type=media,
        headers={"Content-Disposition": f'inline; filename="{safe_name}"'},
    )
