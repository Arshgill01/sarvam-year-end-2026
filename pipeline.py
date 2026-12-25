"""End-to-end Packet Finisher pipeline (live Sarvam API + recorded live-run sample replay)."""
from __future__ import annotations

import asyncio
import base64
import datetime as dt
import json
import re
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import httpx

import pdf_engine
from sarvam_client import SarvamClient, detect_indic_language

PORTAL_SCHEMAS: dict[str, dict[str, Any]] = {
    "education_loan_kyc": {
        "id": "education_loan_kyc",
        "name": "Education loan / Co-applicant KYC",
        "short_name": "Education loan",
        "subtitle": "Co-applicant KYC",
        "max_kb": 200,
        "max_address_age_days": 90,
        "split_categories": [
            {"type": "PAN Identity Card", "description": "Indian PAN card with 10-character alphanumeric ID"},
            {"type": "Income Certificate", "description": "Government-issued annual income certificate in Hindi or regional language"},
            {"type": "College Fee Demand Letter", "description": "University admission and education loan fee demand letter"},
            {"type": "Utility Address Proof", "description": "Electricity, water, or gas bill showing residential address"},
        ],
    }
}

DEVANAGARI_DIGITS = str.maketrans("०१२३४५६७८९", "0123456789")


def _normalize_digits(text: str) -> str:
    return text.translate(DEVANAGARI_DIGITS)


def parse_indian_date(text: str) -> dt.date | None:
    """Parse DD/MM/YYYY or DD-MM-YYYY date strings (including Devanagari digits)."""
    norm = _normalize_digits(text)
    m = re.search(r"\b(\d{1,2})[/-](\d{1,2})[/-](20\d{2})\b", norm)
    if not m:
        return None
    day, month, year = int(m.group(1)), int(m.group(2)), int(m.group(3))
    try:
        return dt.date(year, month, day)
    except ValueError:
        return None


def _b64_jpeg(raw: bytes) -> str:
    return "data:image/jpeg;base64," + base64.b64encode(raw).decode("ascii")


def _slugify(value: str) -> str:
    s = re.sub(r"[^A-Za-z0-9]+", "_", value).strip("_")
    return s[:40] or "Document"


@dataclass
class PacketSession:
    session_id: str
    portal_id: str
    portal_name: str
    max_kb: int
    today_str: str
    mode: str  # "live" or "offline_sample_trace"
    affidavit_decision: str  # "pending" | "include" | "different_people"
    affidavit_statement: str
    canonical_name: str
    reference_id: str
    name_variants: list[dict[str, Any]]
    prism_summary: dict[str, Any]
    timings: dict[str, Any]
    documents: list[dict[str, Any]]
    excluded: list[dict[str, Any]]
    pdf_store: dict[str, bytes] = field(default_factory=dict)
    zip_bytes: bytes = b""
    zip_filename: str = "education_loan_packet_ready.zip"

    def to_public_dict(self) -> dict[str, Any]:
        return {
            "session_id": self.session_id,
            "portal_id": self.portal_id,
            "portal_name": self.portal_name,
            "max_kb": self.max_kb,
            "today_str": self.today_str,
            "mode": self.mode,
            "affidavit_decision": self.affidavit_decision,
            "affidavit_statement": self.affidavit_statement,
            "canonical_name": self.canonical_name,
            "reference_id": self.reference_id,
            "name_variants": self.name_variants,
            "prism_summary": self.prism_summary,
            "timings": self.timings,
            "documents": self.documents,
            "excluded": self.excluded,
            "zip_filename": self.zip_filename,
            "zip_kb": round(len(self.zip_bytes) / 1024, 1),
            "affidavit_kb": (
                round(len(self.pdf_store["05_One_and_Same_Person_Affidavit_Draft.pdf"]) / 1024, 1)
                if "05_One_and_Same_Person_Affidavit_Draft.pdf" in self.pdf_store
                else None
            ),
            "included_pdf_count": len([k for k in self.pdf_store if k.endswith(".pdf")]),
        }


def finalize_session_artifacts(session: PacketSession) -> PacketSession:
    """Deterministically compile affidavit (if confirmed), audit report, and downloadable ZIP."""
    pdf_store: dict[str, bytes] = {}
    included_summary: list[dict[str, Any]] = []

    for doc in session.documents:
        fname = doc["output_filename"]
        pdf_store[fname] = session.pdf_store[fname]
        included_summary.append(
            {
                "output_filename": fname,
                "slot_label": doc["slot_label"],
                "language_label": doc["language_label"],
                "size_kb": doc["size_kb"],
                "status_note": doc["status_note"],
            }
        )

    aff_fname = "05_One_and_Same_Person_Affidavit_Draft.pdf"
    if session.affidavit_decision == "include" and session.name_variants:
        aff_pdf = pdf_engine.build_affidavit_pdf(
            canonical_name=session.canonical_name,
            name_variants=session.name_variants,
            pan_or_id=session.reference_id,
            portal_name=session.portal_name,
            statement_text=session.affidavit_statement,
            today_str=session.today_str,
        )
        pdf_store[aff_fname] = aff_pdf
        included_summary.append(
            {
                "output_filename": aff_fname,
                "slot_label": "Identity Declaration",
                "language_label": "English draft",
                "size_kb": round(len(aff_pdf) / 1024, 1),
                "status_note": "Confirmed by applicant; print & sign",
            }
        )

    audit_pdf = pdf_engine.build_audit_report_pdf(
        {
            "portal_name": session.portal_name,
            "today_str": session.today_str,
            "max_kb": session.max_kb,
            "mode": session.mode,
            "included_files": included_summary,
            "excluded_files": session.excluded,
        }
    )
    audit_fname = "00_Packet_Audit_Report.pdf"
    pdf_store[audit_fname] = audit_pdf

    # Preserve clean deterministic ZIP order (00 audit first, then 01..05)
    ordered_entries = [(audit_fname, audit_pdf)] + [
        (k, pdf_store[k]) for k in sorted(pdf_store) if k != audit_fname
    ]
    session.pdf_store = pdf_store
    session.zip_bytes = pdf_engine.build_packet_zip(ordered_entries, max_kb=session.max_kb)
    return session


async def _extract_fields_with_105b(
    client: SarvamClient,
    http: httpx.AsyncClient,
    doc_type: str,
    raw_text: str,
    en_text: str,
    lang_code: str,
) -> dict[str, Any]:
    system_prompt = (
        "Extract factual fields from an Indian Education Loan Co-Applicant KYC document into strict JSON. "
        "Never invent values. Strip honorific prefixes like Shri/Smt/Mr/Mrs/श्री from names. "
        "If a college admission/fee letter lists both a Student and a Co-Applicant/Parent, extract the Co-Applicant/Parent as holder_name_original and holder_name_english. "
        "Return ONLY a JSON object with keys: "
        "holder_name_original, holder_name_english, id_number, document_date_ddmmyyyy, "
        "amount_inr, issuing_authority, address, is_utility_address_proof (boolean), "
        "table_rows (array of [label, value] pairs in English with international numerals)."
    )
    user_prompt = (
        f"Document type: {doc_type}\nLanguage: {lang_code}\n"
        f"Raw OCR text:\n{raw_text[:1500]}\n\n"
        f"Formal English translation (if regional):\n{en_text[:1500]}"
    )
    try:
        return await client.chat_json(http, system_prompt, user_prompt)
    except Exception:
        # Graceful deterministic fallback if 105B JSON fails on an edge case
        parsed_date = parse_indian_date(en_text or raw_text)
        return {
            "holder_name_original": "",
            "holder_name_english": "",
            "id_number": "",
            "document_date_ddmmyyyy": parsed_date.strftime("%d/%m/%Y") if parsed_date else "",
            "amount_inr": "",
            "issuing_authority": doc_type,
            "address": "",
            "is_utility_address_proof": "bill" in doc_type.lower() or "electricity" in (en_text + raw_text).lower(),
            "table_rows": [],
        }


async def run_live_pipeline(
    uploaded_files: list[tuple[str, bytes, str]],
    api_key: str,
    portal_id: str = "education_loan_kyc",
    max_kb: int = 200,
    today_override: dt.date | None = None,
) -> PacketSession:
    """Execute the full live Sarvam Document AI + Mayura + Prism + 105B + PyMuPDF pipeline."""
    t_all = time.perf_counter()
    schema = PORTAL_SCHEMAS.get(portal_id, PORTAL_SCHEMAS["education_loan_kyc"])
    today = today_override or dt.date.today()
    today_str = today.strftime("%d/%m/%Y")
    max_age_days = int(schema["max_address_age_days"])
    sarvam = SarvamClient(api_key=api_key)

    async with httpx.AsyncClient(timeout=httpx.Timeout(60.0)) as http:
        # Step 1: Split multi-page PDFs concurrently with parsing standalone uploads
        t_docai = time.perf_counter()
        split_tasks = []
        split_inputs = []
        standalone_items: list[dict[str, Any]] = []

        for filename, data, mime in uploaded_files:
            is_pdf = filename.lower().endswith(".pdf") or mime == "application/pdf"
            if is_pdf and pdf_engine.pdf_page_count(data) > 1:
                split_inputs.append((filename, data))
                split_tasks.append(sarvam.split_pdf(http, data, filename, schema["split_categories"]))
            else:
                standalone_items.append(
                    {
                        "source_filename": filename,
                        "bytes": data,
                        "is_pdf": is_pdf,
                        "mime": "application/pdf" if is_pdf else (mime or "image/jpeg"),
                        "hint_type": _infer_hint_from_filename(filename),
                        "split_from": None,
                        "segment_confidence": None,
                    }
                )

        # Launch split jobs AND standalone parses concurrently
        standalone_parse_tasks = [
            sarvam.parse_file(http, item["bytes"], item["source_filename"], item["mime"], language="indic")
            for item in standalone_items
        ]
        combined_results = await asyncio.gather(*split_tasks, *standalone_parse_tasks)
        split_results = combined_results[: len(split_tasks)]
        standalone_parses = combined_results[len(split_tasks) :]

        # Slice multi-page PDFs into child documents and parse them concurrently
        child_items: list[dict[str, Any]] = []
        for (src_name, src_bytes), sres in zip(split_inputs, split_results):
            for seg in sres["segments"]:
                pages = seg.get("pages") or []
                if not pages:
                    continue
                child_pdf = pdf_engine.split_pdf_pages(src_bytes, pages)
                seg_type = seg.get("type") or "Document"
                child_items.append(
                    {
                        "source_filename": f"{Path(src_name).stem}_p{'-'.join(map(str, pages))}.pdf",
                        "bytes": child_pdf,
                        "is_pdf": True,
                        "mime": "application/pdf",
                        "hint_type": seg_type,
                        "split_from": f"{src_name} (p.{','.join(map(str, pages))})",
                        "segment_confidence": seg.get("segment_confidence", 1.0),
                    }
                )

        child_parses = (
            await asyncio.gather(
                *[
                    sarvam.parse_file(http, item["bytes"], item["source_filename"], item["mime"], language="indic")
                    for item in child_items
                ]
            )
            if child_items
            else []
        )
        docai_elapsed_s = round(time.perf_counter() - t_docai, 2)

        all_records: list[dict[str, Any]] = []
        for item, parsed in list(zip(child_items, child_parses)) + list(zip(standalone_items, standalone_parses)):
            lang_code, lang_label = detect_indic_language(parsed["plain_text"])
            all_records.append(
                {
                    **item,
                    "parse": parsed,
                    "lang_code": lang_code,
                    "lang_label": lang_label,
                }
            )

        # Step 2: Concurrent Mayura v1 formal translation for all regional-script documents
        t_mayura = time.perf_counter()
        tr_indices = [i for i, rec in enumerate(all_records) if rec["lang_code"] != "en-IN"]
        tr_results = (
            await asyncio.gather(
                *[
                    sarvam.translate_formal(http, all_records[i]["parse"]["plain_text"], all_records[i]["lang_code"])
                    for i in tr_indices
                ]
            )
            if tr_indices
            else []
        )
        for i, tres in zip(tr_indices, tr_results):
            all_records[i]["translation_en"] = tres["translated_text"]
        for rec in all_records:
            rec.setdefault("translation_en", "")
        mayura_ms = int((time.perf_counter() - t_mayura) * 1000)

        # Step 3: Concurrent Sarvam 105B structured field extraction
        t_105b = time.perf_counter()
        extracted_list = await asyncio.gather(
            *[
                _extract_fields_with_105b(
                    sarvam,
                    http,
                    rec["hint_type"],
                    rec["parse"]["plain_text"],
                    rec["translation_en"],
                    rec["lang_code"],
                )
                for rec in all_records
            ]
        )
        for rec, fields in zip(all_records, extracted_list):
            rec["fields"] = fields
        llm_ms = int((time.perf_counter() - t_105b) * 1000)

        # Step 4: Single batched Sarvam Prism call for cross-script name match & 90-day recency
        prism_state: dict[str, Any] = {
            "today_date": today_str,
            "portal_rule_max_address_age_days": max_age_days,
            "documents": [],
        }
        prism_questions: dict[str, dict[str, Any]] = {}
        name_candidates: list[dict[str, str]] = []

        for idx, rec in enumerate(all_records):
            f = rec["fields"]
            name_orig = (f.get("holder_name_original") or f.get("holder_name_english") or "").strip()
            name_en = (f.get("holder_name_english") or name_orig).strip()
            date_str = (f.get("document_date_ddmmyyyy") or "").strip()
            prism_state["documents"].append(
                {
                    "index": idx,
                    "doc_type": rec["hint_type"],
                    "language": rec["lang_label"],
                    "holder_name_original": name_orig,
                    "holder_name_english": name_en,
                    "date": date_str,
                    "excerpt": (rec["translation_en"] or rec["parse"]["plain_text"])[:450],
                }
            )
            if name_orig:
                name_candidates.append(
                    {
                        "index": str(idx),
                        "doc_label": rec["hint_type"],
                        "language": rec["lang_label"],
                        "name": name_orig,
                        "name_roman_or_en": name_en,
                    }
                )
            if f.get("is_utility_address_proof") or "bill" in rec["hint_type"].lower() or "utility" in rec["hint_type"].lower():
                prism_questions[f"doc_{idx}_within_90_days"] = {
                    "type": "noul",
                    "instructions": (
                        f"Given today_date is {today_str}, is the bill/issue date for document index {idx} "
                        f"({rec['hint_type']}) strictly within {max_age_days} days old?"
                    ),
                }

        if len(name_candidates) >= 2:
            prism_questions["all_names_same_person"] = {
                "type": "choice",
                "instructions": (
                    "Compare all holder names across the documents in state. Are they exact identical spellings, "
                    "likely the same person across scripts/abbreviated initials requiring a One-and-Same-Person affidavit, "
                    "or clearly different people?"
                ),
                "criteria": {
                    "exact_match": "Identical full spelling across every document",
                    "abbreviated_initial_match": "Likely the same person across scripts or initials, requiring a One-and-Same-Person affidavit",
                    "different_person": "Clearly different individuals",
                },
            }

        prism_raw = (
            await sarvam.prism_evaluate(http, prism_state, prism_questions)
            if prism_questions
            else {"answers": {}, "elapsed_ms": 0}
        )

        # Step 5: Assemble deterministic <200 KB PDFs, exclusions, and affidavit text
        answers = prism_raw.get("answers") or {}
        included_docs: list[dict[str, Any]] = []
        excluded_docs: list[dict[str, Any]] = []
        pdf_store: dict[str, bytes] = {}
        active_variants: list[dict[str, str]] = []
        reference_id = ""
        canonical_name = ""

        slot_num = 1
        for idx, rec in enumerate(all_records):
            f = rec["fields"]
            parsed = rec["parse"]
            rotation_cw = int(parsed.get("rotation_cw") or 0)
            date_str = f.get("document_date_ddmmyyyy") or ""
            parsed_date = parse_indian_date(date_str) or parse_indian_date(rec["translation_en"] or parsed["plain_text"])
            age_days = (today - parsed_date).days if parsed_date else None
            is_utility = bool(
                f.get("is_utility_address_proof")
                or "bill" in rec["hint_type"].lower()
                or "utility" in rec["hint_type"].lower()
            )
            prism_recency = answers.get(f"doc_{idx}_within_90_days", {}).get("noul")

            # Exclude expired utility bills (>90d verified deterministically and/or by Prism)
            is_expired = is_utility and (
                (age_days is not None and age_days > max_age_days)
                or (age_days is None and prism_recency is not None and prism_recency < 0.30)
            )
            deskew_preview = pdf_engine.render_preview_jpeg(rec["bytes"], rec["is_pdf"], rotation_cw=rotation_cw)
            raw_preview = (
                pdf_engine.render_preview_jpeg(rec["bytes"], rec["is_pdf"], rotation_cw=0, max_width=420)
                if rotation_cw % 360
                else None
            )

            if is_expired:
                excluded_docs.append(
                    {
                        "id": f"exc_{idx}",
                        "source_filename": rec["source_filename"],
                        "slot_label": rec["hint_type"],
                        "language_code": rec["lang_code"],
                        "language_label": rec["lang_label"],
                        "bill_date": parsed_date.strftime("%d/%m/%Y") if parsed_date else date_str,
                        "age_days": age_days,
                        "prism_recency": round(float(prism_recency), 3) if prism_recency is not None else None,
                        "reason": (
                            f"Over {max_age_days} days old ({parsed_date.strftime('%d/%m/%Y')}, {age_days} days old)"
                            if parsed_date
                            else f"Exceeds {max_age_days}-day portal recency limit"
                        ),
                        "preview_data_url": _b64_jpeg(deskew_preview),
                        "translation_en": rec["translation_en"],
                    }
                )
                continue

            # Build formal English translation annexure PDF for regional documents
            annexure_pdf = None
            if rec["lang_code"] != "en-IN" and rec["translation_en"]:
                kv_rows = [(str(r[0]), str(r[1])) for r in (f.get("table_rows") or []) if isinstance(r, list) and len(r) >= 2]
                if not kv_rows:
                    kv_rows = [
                        ("Holder Name", f.get("holder_name_english") or f.get("holder_name_original") or ""),
                        ("Date", parsed_date.strftime("%d/%m/%Y") if parsed_date else date_str),
                        ("Amount", f.get("amount_inr") or ""),
                        ("Address", f.get("address") or ""),
                    ]
                annexure_pdf = pdf_engine.build_translation_annexure_pdf(
                    doc_title=rec["hint_type"],
                    source_lang_label=rec["lang_label"],
                    issuing_authority=f.get("issuing_authority") or rec["hint_type"],
                    fields=kv_rows,
                    translated_text=rec["translation_en"],
                )

            out_pdf, comp_meta = pdf_engine.compress_to_under_kb(
                rec["bytes"],
                is_pdf=rec["is_pdf"],
                max_kb=max_kb,
                rotation_cw=rotation_cw,
                append_pdf_bytes=annexure_pdf,
            )
            suffix = "_plus_EN_Draft" if annexure_pdf else ""
            out_name = f"{slot_num:02d}_{_slugify(rec['hint_type'])}{suffix}.pdf"
            pdf_store[out_name] = out_pdf

            if f.get("id_number") and ("pan" in rec["hint_type"].lower() or not reference_id):
                reference_id = str(f["id_number"]).strip()
            name_orig = re.sub(r"^(?:श्री|श्रीमती|Shri\.?|Smt\.?|Mr\.?|Mrs\.?)\s+", "", (f.get("holder_name_original") or f.get("holder_name_english") or "").strip(), flags=re.IGNORECASE).strip()
            name_en = re.sub(r"^(?:Shri\.?|Smt\.?|Mr\.?|Mrs\.?)\s+", "", (f.get("holder_name_english") or name_orig).strip(), flags=re.IGNORECASE).strip()
            if name_en:
                # Prefer full spelled-out name (no dots/initials, more characters) as canonical declarant name
                def _name_rank(n: str) -> tuple[int, int]:
                    return (0 if "." in n else 1, len(n))
                if not canonical_name or _name_rank(name_en) > _name_rank(canonical_name):
                    canonical_name = name_en
            if name_orig and "fee" not in rec["hint_type"].lower():
                active_variants.append(
                    {
                        "doc_label": rec["hint_type"],
                        "language": rec["lang_label"],
                        "name": name_orig,
                        "name_roman_or_en": name_en,
                    }
                )

            notes = []
            if rec["split_from"]:
                notes.append(f"Split from {rec['split_from']}")
            if rotation_cw % 360:
                notes.append(f"Auto-rotated {rotation_cw}°")
            if annexure_pdf:
                notes.append("Formal EN draft attached")
            if age_days is not None and is_utility:
                notes.append(f"{age_days}d old (<={max_age_days}d)")

            included_docs.append(
                {
                    "id": f"doc_{slot_num}",
                    "slot_num": slot_num,
                    "slot_label": rec["hint_type"],
                    "source_filename": rec["source_filename"],
                    "output_filename": out_name,
                    "language_code": rec["lang_code"],
                    "language_label": rec["lang_label"],
                    "holder_name": name_orig,
                    "holder_name_en": name_en,
                    "id_number": f.get("id_number") or "",
                    "doc_date": parsed_date.strftime("%d/%m/%Y") if parsed_date else date_str,
                    "amount": f.get("amount_inr") or "",
                    "issuing_authority": f.get("issuing_authority") or rec["hint_type"],
                    "rotation_cw": rotation_cw,
                    "size_kb": comp_meta["kb"],
                    "compression": comp_meta,
                    "has_en_draft": bool(annexure_pdf),
                    "translation_en": rec["translation_en"],
                    "table_rows": f.get("table_rows") or [],
                    "status_note": " · ".join(notes) or "Verified",
                    "preview_data_url": _b64_jpeg(deskew_preview),
                    "raw_preview_data_url": _b64_jpeg(raw_preview) if raw_preview else None,
                }
            )
            slot_num += 1

        # Decide whether human affidavit review is required
        name_ans = answers.get("all_names_same_person") or {}
        name_choice = name_ans.get("choice") or "abbreviated_initial_match"
        name_probs = name_ans.get("probabilities") or {}
        needs_review = len(active_variants) >= 2 and name_choice != "exact_match"

        canonical_name = canonical_name or (active_variants[0]["name_roman_or_en"] if active_variants else "Applicant")
        affidavit_statement = (
            f"I, {canonical_name}, declare that the names shown on my "
            + ", ".join(v["doc_label"].lower() for v in active_variants[:3])
            + " all refer to me."
        )
        if needs_review:
            try:
                draft = await sarvam.chat_json(
                    http,
                    "Write a crisp, formal 1-sentence Indian One-and-Same-Person declaration statement in JSON: {\"statement\": \"...\"}. Use ONLY the provided names and documents.",
                    json.dumps(
                        {
                            "canonical_name": canonical_name,
                            "reference_id": reference_id,
                            "variants": active_variants,
                        },
                        ensure_ascii=False,
                    ),
                )
                if isinstance(draft.get("statement"), str) and len(draft["statement"].strip()) > 20:
                    affidavit_statement = draft["statement"].strip().strip('"“”')
            except Exception:
                pass

        session = PacketSession(
            session_id=uuid.uuid4().hex[:12],
            portal_id=schema["id"],
            portal_name=schema["name"],
            max_kb=max_kb,
            today_str=today_str,
            mode="live",
            affidavit_decision="pending" if needs_review else "not_needed",
            affidavit_statement=affidavit_statement,
            canonical_name=canonical_name,
            reference_id=reference_id,
            name_variants=active_variants,
            prism_summary={
                "choice": name_choice,
                "probabilities": name_probs,
                "elapsed_ms": prism_raw.get("elapsed_ms", 0),
                "output_tokens": (prism_raw.get("usage") or {}).get("output_tokens", 0),
            },
            timings={
                "doc_ai_s": docai_elapsed_s,
                "mayura_ms": mayura_ms,
                "llm_105b_ms": llm_ms,
                "prism_ms": prism_raw.get("elapsed_ms", 0),
                "total_s": round(time.perf_counter() - t_all, 2),
            },
            documents=included_docs,
            excluded=excluded_docs,
            pdf_store=pdf_store,
        )
        return finalize_session_artifacts(session)


def _infer_hint_from_filename(filename: str) -> str:
    low = filename.lower()
    if "pan" in low:
        return "PAN Identity Card"
    if "income" in low:
        return "Income Certificate"
    if "fee" in low or "college" in low:
        return "College Fee Demand Letter"
    if "marathi" in low or "msedcl" in low:
        return "Marathi Electricity Bill"
    if "tamil" in low or "tangedco" in low:
        return "Tamil Electricity Bill"
    if "bill" in low or "eb" in low or "electric" in low:
        return "Utility Address Proof"
    return Path(filename).stem.replace("_", " ").replace("-", " ").title()


def run_recorded_sample_pipeline(samples_dir: Path, max_kb: int = 200) -> PacketSession:
    """Replay the real Dec 25 recorded Sarvam API outputs on samples/ with live PyMuPDF compilation."""
    t0 = time.perf_counter()
    merged_bytes = (samples_dir / "merged_cybercafe_scan.pdf").read_bytes()
    marathi_bytes = (samples_dir / "marathi_bill_sideways.jpg").read_bytes()
    tamil_bytes = (samples_dir / "tamil_bill_expired.jpg").read_bytes()

    pan_pdf_raw = pdf_engine.split_pdf_pages(merged_bytes, [1])
    hindi_pdf_raw = pdf_engine.split_pdf_pages(merged_bytes, [2])
    fee_pdf_raw = pdf_engine.split_pdf_pages(merged_bytes, [3])

    hindi_en_draft = pdf_engine.build_translation_annexure_pdf(
        doc_title="Income Certificate (Hindi)",
        source_lang_label="Hindi",
        issuing_authority="Revenue Department, Government of Uttar Pradesh (Tehsildar, Lucknow)",
        fields=[
            ("Certificate No.", "UP-INC-2026-884120"),
            ("Applicant Name", "Rajesh Krishna Kulkarni (राजेश कृष्ण कुलकर्णी)"),
            ("Father's Name", "Suresh Kulkarni"),
            ("Annual Income", "₹6,40,000/-"),
            ("Issue Date", "12/11/2026"),
        ],
        translated_text=(
            "This is to certify that Shri Rajesh Krishna Kulkarni, son of Shri Suresh Kulkarni, "
            "resident of House No. 42, Gomti Nagar, Lucknow, Uttar Pradesh, has an annual income "
            "from all sources of ₹6,40,000 (Rupees Six Lakh Forty Thousand only). Issued on 12/11/2026."
        ),
    )

    marathi_en_draft = pdf_engine.build_translation_annexure_pdf(
        doc_title="Electricity Bill (Marathi · MSEDCL)",
        source_lang_label="Marathi",
        issuing_authority="Maharashtra State Electricity Distribution Co. Ltd. (MSEDCL)",
        fields=[
            ("Consumer Number", "170029485612 (from १७००२९४८५६१२)"),
            ("Consumer Name", "Rajesh K. Kulkarni (राजेश कृ. कुलकर्णी)"),
            ("Service Address", "Flat 304, Sahyadri Apartment, Kothrud, Pune 411038"),
            ("Bill Date", "10/12/2026 (from १०/१२/२०२६)"),
            ("Amount Payable", "₹2,340/- (from ₹२,३४०/-)"),
            ("Due Date", "28/12/2026 (from २८/१२/२०२६)"),
        ],
        translated_text=(
            "Maharashtra State Electricity Distribution Company Limited (MSEDCL)\n"
            "Consumer No.: 170029485612\nConsumer Name: Rajesh K. Kulkarni\n"
            "Address: Flat 304, Sahyadri Apartment, Kothrud, Pune 411038\n"
            "Bill Date: 10/12/2026\nAmount Due: ₹2,340/-\nDue Date: 28/12/2026"
        ),
    )

    pan_pdf, pan_meta = pdf_engine.compress_to_under_kb(pan_pdf_raw, is_pdf=True, max_kb=max_kb)
    hindi_pdf, hindi_meta = pdf_engine.compress_to_under_kb(
        hindi_pdf_raw, is_pdf=True, max_kb=max_kb, append_pdf_bytes=hindi_en_draft
    )
    fee_pdf, fee_meta = pdf_engine.compress_to_under_kb(fee_pdf_raw, is_pdf=True, max_kb=max_kb)
    marathi_pdf, marathi_meta = pdf_engine.compress_to_under_kb(
        marathi_bytes, is_pdf=False, max_kb=max_kb, rotation_cw=270, append_pdf_bytes=marathi_en_draft
    )

    pdf_store = {
        "01_PAN_Identity_Card.pdf": pan_pdf,
        "02_Income_Certificate_HI_plus_EN_Draft.pdf": hindi_pdf,
        "03_College_Fee_Demand_Letter.pdf": fee_pdf,
        "04_Marathi_Electricity_Bill_plus_EN_Draft.pdf": marathi_pdf,
    }

    docs = [
        {
            "id": "doc_1",
            "slot_num": 1,
            "slot_label": "PAN Identity Card",
            "source_filename": "merged_cybercafe_scan.pdf (p.1)",
            "output_filename": "01_PAN_Identity_Card.pdf",
            "language_code": "en-IN",
            "language_label": "English",
            "holder_name": "R. K. KULKARNI",
            "holder_name_en": "R. K. KULKARNI",
            "id_number": "ABCDE1234F",
            "doc_date": "14/08/1971",
            "amount": "",
            "issuing_authority": "Income Tax Department, Govt. of India",
            "rotation_cw": 0,
            "size_kb": pan_meta["kb"],
            "compression": pan_meta,
            "has_en_draft": False,
            "translation_en": "",
            "table_rows": [["PAN", "ABCDE1234F"], ["Name", "R. K. KULKARNI"], ["DOB", "14/08/1971"]],
            "status_note": "Split p.1 of 3 (conf 1.0)",
            "preview_data_url": _b64_jpeg(pdf_engine.render_preview_jpeg(pan_pdf_raw, is_pdf=True)),
            "raw_preview_data_url": None,
        },
        {
            "id": "doc_2",
            "slot_num": 2,
            "slot_label": "Income Certificate",
            "source_filename": "merged_cybercafe_scan.pdf (p.2)",
            "output_filename": "02_Income_Certificate_HI_plus_EN_Draft.pdf",
            "language_code": "hi-IN",
            "language_label": "Hindi",
            "holder_name": "राजेश कृष्ण कुलकर्णी",
            "holder_name_en": "Rajesh Krishna Kulkarni",
            "id_number": "UP-INC-2026-884120",
            "doc_date": "12/11/2026",
            "amount": "₹6,40,000",
            "issuing_authority": "Revenue Department, Uttar Pradesh",
            "rotation_cw": 0,
            "size_kb": hindi_meta["kb"],
            "compression": hindi_meta,
            "has_en_draft": True,
            "translation_en": (
                "Income Certificate (UP-INC-2026-884120, dated 12/11/2026)\n"
                "Applicant: Rajesh Krishna Kulkarni, s/o Suresh Kulkarni\n"
                "Annual Income: ₹6,40,000 (Six Lakh Forty Thousand Rupees)"
            ),
            "table_rows": [
                ["Applicant Name", "Rajesh Krishna Kulkarni"],
                ["Annual Income", "₹6,40,000"],
                ["Issue Date", "12/11/2026"],
            ],
            "status_note": "Split p.2 of 3 · Formal EN draft attached",
            "preview_data_url": _b64_jpeg(pdf_engine.render_preview_jpeg(hindi_pdf_raw, is_pdf=True)),
            "raw_preview_data_url": None,
        },
        {
            "id": "doc_3",
            "slot_num": 3,
            "slot_label": "College Fee Demand Letter",
            "source_filename": "merged_cybercafe_scan.pdf (p.3)",
            "output_filename": "03_College_Fee_Demand_Letter.pdf",
            "language_code": "en-IN",
            "language_label": "English",
            "holder_name": "Rajesh Krishna Kulkarni",
            "holder_name_en": "Rajesh Krishna Kulkarni",
            "id_number": "NIET/ADM/2026/4019",
            "doc_date": "18/12/2026",
            "amount": "₹2,85,000",
            "issuing_authority": "National Institute of Engineering & Technology",
            "rotation_cw": 0,
            "size_kb": fee_meta["kb"],
            "compression": fee_meta,
            "has_en_draft": False,
            "translation_en": "",
            "table_rows": [["Student", "Aarav Rajesh Kulkarni"], ["Co-Applicant", "Rajesh Krishna Kulkarni"], ["Total Demand", "₹2,85,000"]],
            "status_note": "Split p.3 of 3 (conf 1.0)",
            "preview_data_url": _b64_jpeg(pdf_engine.render_preview_jpeg(fee_pdf_raw, is_pdf=True)),
            "raw_preview_data_url": None,
        },
        {
            "id": "doc_4",
            "slot_num": 4,
            "slot_label": "Marathi Electricity Bill",
            "source_filename": "marathi_bill_sideways.jpg",
            "output_filename": "04_Marathi_Electricity_Bill_plus_EN_Draft.pdf",
            "language_code": "mr-IN",
            "language_label": "Marathi",
            "holder_name": "राजेश कृ. कुलकर्णी",
            "holder_name_en": "Rajesh K. Kulkarni",
            "id_number": "170029485612",
            "doc_date": "10/12/2026",
            "amount": "₹2,340/-",
            "issuing_authority": "MSEDCL (Maharashtra)",
            "rotation_cw": 270,
            "size_kb": marathi_meta["kb"],
            "compression": marathi_meta,
            "has_en_draft": True,
            "translation_en": (
                "Maharashtra State Electricity Distribution Co. Ltd. (MSEDCL)\n"
                "Consumer No.: 170029485612 (from १७००२९४८५६१२)\n"
                "Consumer Name: Rajesh K. Kulkarni\n"
                "Address: Flat 304, Sahyadri Apartment, Kothrud, Pune 411038\n"
                "Bill Date: 10/12/2026 (from १०/१२/२०२६) · Amount Due: ₹2,340/-"
            ),
            "table_rows": [
                ["Consumer No.", "170029485612"],
                ["Consumer Name", "Rajesh K. Kulkarni"],
                ["Bill Date", "10/12/2026"],
                ["Amount Due", "₹2,340/-"],
                ["Due Date", "28/12/2026"],
            ],
            "status_note": "Auto-rotated 270° · 15d old (<=90d) · Formal EN draft attached",
            "preview_data_url": _b64_jpeg(pdf_engine.render_preview_jpeg(marathi_bytes, is_pdf=False, rotation_cw=270)),
            "raw_preview_data_url": _b64_jpeg(pdf_engine.render_preview_jpeg(marathi_bytes, is_pdf=False, rotation_cw=0, max_width=420)),
        },
    ]

    excluded = [
        {
            "id": "exc_1",
            "source_filename": "tamil_bill_expired.jpg",
            "slot_label": "Tamil Electricity Bill",
            "language_code": "ta-IN",
            "language_label": "Tamil",
            "bill_date": "05/07/2026",
            "age_days": 173,
            "prism_recency": 0.039,
            "reason": "Over 90 days old (dated 05/07/2026 — 173 days old)",
            "preview_data_url": _b64_jpeg(pdf_engine.render_preview_jpeg(tamil_bytes, is_pdf=False, rotation_cw=0)),
            "translation_en": (
                "Tamil Nadu Generation and Distribution Corporation (TANGEDCO)\n"
                "Connection No.: 09-224-018-441 · Consumer: Rajesh Krishna Kulkarni\n"
                "Address: No. 14, Anna Nagar West, Chennai 600040\n"
                "Bill Date: 05/07/2026 · Amount: ₹1,890/-"
            ),
        }
    ]

    variants = [
        {"doc_label": "PAN Identity Card", "language": "English", "name": "R. K. KULKARNI", "name_roman_or_en": "R. K. KULKARNI"},
        {"doc_label": "Income Certificate", "language": "Hindi", "name": "राजेश कृष्ण कुलकर्णी", "name_roman_or_en": "Rajesh Krishna Kulkarni"},
        {"doc_label": "Marathi Electricity Bill", "language": "Marathi", "name": "राजेश कृ. कुलकर्णी", "name_roman_or_en": "Rajesh K. Kulkarni"},
    ]

    session = PacketSession(
        session_id=uuid.uuid4().hex[:12],
        portal_id="education_loan_kyc",
        portal_name="Education loan / Co-applicant KYC",
        max_kb=max_kb,
        today_str="25/12/2026",
        mode="offline_sample_trace",
        affidavit_decision="pending",
        affidavit_statement=(
            "I, Rajesh Krishna Kulkarni, declare that the names shown on my PAN, "
            "income certificate and electricity bill all refer to me."
        ),
        canonical_name="Rajesh Krishna Kulkarni",
        reference_id="ABCDE1234F",
        name_variants=variants,
        prism_summary={
            "choice": "abbreviated_initial_match",
            "probabilities": {
                "abbreviated_initial_match_hi": 0.924,
                "abbreviated_initial_match_mr": 0.732,
                "unrelated_control": 0.033,
                "marathi_recency_valid": 0.880,
                "tamil_recency_valid": 0.039,
            },
            "elapsed_ms": 151,
            "output_tokens": 0,
        },
        timings={
            "doc_ai_s": 5.81,
            "mayura_ms": 1703,
            "prism_ms": 151,
            "local_compile_ms": int((time.perf_counter() - t0) * 1000),
            "total_s": 7.8,
        },
        documents=docs,
        excluded=excluded,
        pdf_store=pdf_store,
    )
    return finalize_session_artifacts(session)
