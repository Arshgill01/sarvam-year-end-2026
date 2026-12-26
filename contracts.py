"""Portal rule contracts (built-in Indian portals + Sarvam 105B custom rule compiler)."""
from __future__ import annotations

import copy
import re
from typing import Any

import httpx

from sarvam_client import SarvamClient

BUILTIN_CONTRACTS: dict[str, dict[str, Any]] = {
    "sbi_education_loan": {
        "id": "sbi_education_loan",
        "name": "Education loan",
        "subtitle": "Co-applicant KYC",
        "description": "SBI / Vidya Lakshmi style tight byte caps (PAN <=100 KB, proofs <=200 KB, address <90d).",
        "slots": [
            {
                "id": "pan_card",
                "label": "PAN Identity Card",
                "description": "Indian PAN card with 10-character alphanumeric ID",
                "format": "pdf",
                "max_kb": 100,
                "max_age_days": None,
                "translate_if_regional": False,
                "required": True,
                "check_identity": True,
            },
            {
                "id": "income_certificate",
                "label": "Income Certificate",
                "description": "Government-issued annual income certificate in Hindi, Bengali, or regional language",
                "format": "pdf",
                "max_kb": 200,
                "max_age_days": None,
                "translate_if_regional": True,
                "required": True,
                "check_identity": True,
            },
            {
                "id": "fee_demand_letter",
                "label": "College Fee Demand Letter",
                "description": "University admission confirmation and education loan fee demand letter",
                "format": "pdf",
                "max_kb": 200,
                "max_age_days": None,
                "translate_if_regional": False,
                "required": True,
                "check_identity": False,
            },
            {
                "id": "address_proof",
                "label": "Utility Address Proof",
                "description": "Recent electricity, water, or gas utility bill showing residential address",
                "format": "pdf",
                "max_kb": 150,
                "max_age_days": 90,
                "translate_if_regional": True,
                "required": True,
                "check_identity": True,
            },
        ],
    },
    "mahadbt_scholarship": {
        "id": "mahadbt_scholarship",
        "name": "State scholarship",
        "subtitle": "MahaDBT / Domicile",
        "description": "State scholarship portal (Income/Domicile <=150 KB, ID <=100 KB, Address <90d).",
        "slots": [
            {
                "id": "identity_card",
                "label": "Identity Proof (PAN / ID)",
                "description": "Government photo identity card",
                "format": "pdf",
                "max_kb": 100,
                "max_age_days": None,
                "translate_if_regional": False,
                "required": True,
                "check_identity": True,
            },
            {
                "id": "income_or_domicile",
                "label": "Income / Domicile Certificate",
                "description": "Tehsildar-issued income or domicile certificate in regional script",
                "format": "pdf",
                "max_kb": 150,
                "max_age_days": None,
                "translate_if_regional": True,
                "required": True,
                "check_identity": True,
            },
            {
                "id": "address_proof",
                "label": "Recent Address Proof",
                "description": "Electricity or utility bill issued within 90 days",
                "format": "pdf",
                "max_kb": 150,
                "max_age_days": 90,
                "translate_if_regional": True,
                "required": True,
                "check_identity": True,
            },
            {
                "id": "college_admission",
                "label": "College Admission / Fee Receipt",
                "description": "Institution admission or fee demand letter",
                "format": "pdf",
                "max_kb": 250,
                "max_age_days": None,
                "translate_if_regional": False,
                "required": True,
                "check_identity": False,
            },
        ],
    },
    "govt_exam_tight": {
        "id": "govt_exam_tight",
        "name": "Govt exam / Portal",
        "subtitle": "Strict <=100 KB caps",
        "description": "Extreme low-KB government upload caps (ID <=80 KB, address <=100 KB, certs <=120 KB).",
        "slots": [
            {
                "id": "photo_id",
                "label": "Photo ID Card",
                "description": "PAN, Aadhaar, or government photo ID",
                "format": "pdf",
                "max_kb": 80,
                "max_age_days": None,
                "translate_if_regional": False,
                "required": True,
                "check_identity": True,
            },
            {
                "id": "address_proof",
                "label": "Address Proof (<90d)",
                "description": "Recent utility bill or residential proof",
                "format": "pdf",
                "max_kb": 100,
                "max_age_days": 90,
                "translate_if_regional": True,
                "required": True,
                "check_identity": True,
            },
            {
                "id": "category_or_income",
                "label": "Income / Category Certificate",
                "description": "Government-issued certificate",
                "format": "pdf",
                "max_kb": 120,
                "max_age_days": None,
                "translate_if_regional": True,
                "required": True,
                "check_identity": True,
            },
        ],
    },
}


def get_contract(contract_id: str) -> dict[str, Any]:
    return copy.deepcopy(BUILTIN_CONTRACTS.get(contract_id, BUILTIN_CONTRACTS["sbi_education_loan"]))


def normalize_contract(raw: dict[str, Any]) -> dict[str, Any]:
    """Validate and sanitize a compiled or user-edited PortalContract."""
    name = str(raw.get("name") or "Custom portal").strip()[:48] or "Custom portal"
    subtitle = str(raw.get("subtitle") or "Compiled rules").strip()[:48]
    raw_slots = raw.get("slots") or []
    slots: list[dict[str, Any]] = []
    seen: set[str] = set()
    for i, s in enumerate(raw_slots[:10]):
        if not isinstance(s, dict):
            continue
        label = str(s.get("label") or f"Document {i + 1}").strip()[:48]
        sid = re.sub(r"[^a-z0-9]+", "_", str(s.get("id") or label).lower()).strip("_") or f"slot_{i + 1}"
        if sid in seen:
            sid = f"{sid}_{i + 1}"
        seen.add(sid)
        try:
            max_kb = int(s.get("max_kb") or 200)
        except (TypeError, ValueError):
            max_kb = 200
        max_kb = max(40, min(max_kb, 5000))
        max_age_raw = s.get("max_age_days")
        try:
            max_age_days = int(max_age_raw) if max_age_raw not in (None, "", 0, "0") else None
        except (TypeError, ValueError):
            max_age_days = None
        fmt = str(s.get("format") or "pdf").lower()
        if fmt not in ("pdf", "jpg"):
            fmt = "pdf"
        slots.append(
            {
                "id": sid,
                "label": label,
                "description": str(s.get("description") or label).strip()[:160],
                "format": fmt,
                "max_kb": max_kb,
                "max_age_days": max_age_days,
                "translate_if_regional": bool(s.get("translate_if_regional", True)),
                "required": bool(s.get("required", True)),
                "check_identity": bool(s.get("check_identity", "fee" not in label.lower())),
            }
        )
    if not slots:
        return get_contract("sbi_education_loan")
    return {
        "id": str(raw.get("id") or "custom_portal"),
        "name": name,
        "subtitle": subtitle,
        "description": str(raw.get("description") or "Compiled from pasted portal requirements.").strip()[:180],
        "slots": slots,
    }


def compile_contract_offline(raw_text: str) -> dict[str, Any]:
    """Deterministic parser fallback for pasted checklist text when SARVAM_API_KEY is unset."""
    lines = [ln.strip("•-* \t") for ln in re.split(r"[\n;]+", raw_text) if ln.strip()]
    if len(lines) == 1 and "," in lines[0]:
        lines = [part.strip() for part in lines[0].split(",") if part.strip()]
    slots = []
    for idx, line in enumerate(lines[:8]):
        kb_match = re.search(r"(\d{2,4})\s*(kb|mb)", line, flags=re.IGNORECASE)
        max_kb = 200
        if kb_match:
            val = int(kb_match.group(1))
            max_kb = val * 1024 if kb_match.group(2).lower() == "mb" else val
        age_match = re.search(r"(\d{1,3})\s*(?:days?|d\b)", line, flags=re.IGNORECASE)
        mon_match = re.search(r"(\d{1,2})\s*months?", line, flags=re.IGNORECASE)
        max_age = int(age_match.group(1)) if age_match else (int(mon_match.group(1)) * 30 if mon_match else None)
        fmt = "jpg" if re.search(r"\b(?:jpg|jpeg|photo|passport\s+photo)\b", line, flags=re.IGNORECASE) else "pdf"
        # Build clean concise slot label before size/age qualifiers
        label = re.split(r"(?:\bunder\b|\bmax\b|\bless\b|<=|<|\bpdf\b|\bjpg\b|\bwithin\b|\()", line, maxsplit=1, flags=re.IGNORECASE)[0].strip(" -:,")
        if len(label) < 3:
            label = f"Document {idx + 1}"
        slots.append(
            {
                "id": re.sub(r"[^a-z0-9]+", "_", label.lower()).strip("_") or f"slot_{idx + 1}",
                "label": label.title()[:44],
                "description": line[:140],
                "format": fmt,
                "max_kb": max_kb,
                "max_age_days": max_age,
                "translate_if_regional": bool(
                    re.search(r"translat|regional|hindi|marathi|tamil|kannada|bengali|bill|cert|domicile|income", line, flags=re.IGNORECASE)
                ),
                "required": "optional" not in line.lower(),
                "check_identity": "fee" not in line.lower() and "receipt" not in line.lower(),
            }
        )
    return normalize_contract(
        {
            "id": "custom_compiled",
            "name": "Custom portal",
            "subtitle": f"{len(slots)} compiled slots",
            "description": "Compiled from pasted requirements.",
            "slots": slots,
        }
    )


async def compile_contract_live(raw_text: str, api_key: str) -> tuple[dict[str, Any], int]:
    """Compile arbitrary pasted Indian portal instructions into a strict PortalContract via Sarvam 105B."""
    sarvam = SarvamClient(api_key=api_key)
    system_prompt = (
        "You compile messy Indian bank, scholarship, visa, or government upload instructions into a strict JSON PortalContract. "
        "Return ONLY a JSON object with keys: name (short 2-4 word portal name), subtitle (short 2-4 word scope), "
        "slots (array of objects with keys: id, label, description, format ('pdf' or 'jpg'), max_kb (integer, default 200), "
        "max_age_days (integer or null, e.g. 90 for 'last 3 months' or '<90 days'), translate_if_regional (boolean), "
        "required (boolean), check_identity (boolean — true for ID/address/income/domicile docs where applicant name must match))."
    )
    async with httpx.AsyncClient(timeout=httpx.Timeout(30.0)) as http:
        res = await sarvam.chat_json(http, system_prompt, f"Portal requirements:\n{raw_text[:2500]}")
    elapsed_ms = int(res.pop("_elapsed_ms", 0))
    return normalize_contract(res), elapsed_ms
