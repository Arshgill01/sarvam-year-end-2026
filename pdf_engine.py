"""Deterministic PDF splitting, Vision-guided cropping, adaptive compression, OCR survival checks, and ZIP assembly."""
from __future__ import annotations

import html
import io
import re
import time
import zipfile
from typing import Any

import pymupdf as fitz
from PIL import Image, ImageFilter, ImageOps

DEVANAGARI_DIGITS = str.maketrans("०१२३४५६७८९", "0123456789")
BENGALI_DIGITS = str.maketrans("০১২৩৪৫৬৭৮৯", "0123456789")
KANNADA_DIGITS = str.maketrans("೦೧೨೩೪೫೬೭೮೯", "0123456789")
TAMIL_DIGITS = str.maketrans("௦௧௨௩௪௫௬௭௮௯", "0123456789")


def normalize_numerals(text: str) -> str:
    return (
        text.translate(DEVANAGARI_DIGITS)
        .translate(BENGALI_DIGITS)
        .translate(KANNADA_DIGITS)
        .translate(TAMIL_DIGITS)
    )


def pdf_page_count(pdf_bytes: bytes) -> int:
    with fitz.open(stream=pdf_bytes, filetype="pdf") as doc:
        return len(doc)


def split_pdf_pages(pdf_bytes: bytes, pages_1based: list[int]) -> bytes:
    """Extract specific 1-based pages from a PDF into a clean standalone PDF."""
    if not pages_1based:
        raise ValueError("pages_1based must not be empty.")
    with fitz.open(stream=pdf_bytes, filetype="pdf") as src:
        out = fitz.open()
        for pno in pages_1based:
            idx = pno - 1
            if idx < 0 or idx >= len(src):
                raise ValueError(f"Page {pno} out of range (1..{len(src)}).")
            out.insert_pdf(src, from_page=idx, to_page=idx)
        data = out.tobytes(deflate=True)
        out.close()
        return data


def deskew_pil_image(img: Image.Image, rotation_cw: int) -> Image.Image:
    """Rotate image upright using Sarvam Document AI's clockwise correction angle (`rotation_cw`)."""
    img = ImageOps.exif_transpose(img).convert("RGB")
    norm = int(rotation_cw) % 360
    if norm == 0:
        return img
    ccw = (360 - norm) % 360
    return img.rotate(ccw, expand=True)


def compute_content_crop_norm(blocks: list[dict[str, Any]] | None, pad: float = 0.045) -> tuple[float, float, float, float] | None:
    """Compute a tight normalized [x0, y0, x1, y1] content crop box from Document AI block bboxes."""
    if not blocks:
        return None
    xs0, ys0, xs1, ys1 = [], [], [], []
    for b in blocks:
        bb = b.get("bbox_norm")
        if isinstance(bb, list) and len(bb) == 4:
            x0, y0, x1, y1 = [float(v) for v in bb]
            if x1 > x0 and y1 > y0:
                xs0.append(max(0.0, x0))
                ys0.append(max(0.0, y0))
                xs1.append(min(1.0, x1))
                ys1.append(min(1.0, y1))
    if not xs0:
        return None
    cx0 = max(0.0, min(xs0) - pad)
    cy0 = max(0.0, min(ys0) - pad)
    cx1 = min(1.0, max(xs1) + pad)
    cy1 = min(1.0, max(ys1) + pad)
    area = (cx1 - cx0) * (cy1 - cy0)
    # Only crop when it actually removes meaningful dead margin (>12% of page area)
    if area < 0.05 or area > 0.90:
        return None
    return (cx0, cy0, cx1, cy1)


def remap_blocks_after_crop(
    blocks: list[dict[str, Any]] | None,
    crop_norm: tuple[float, float, float, float] | None,
) -> list[dict[str, Any]]:
    """Remap Document AI normalized bounding boxes into the Vision-cropped image frame."""
    if not blocks:
        return []
    if not crop_norm:
        return blocks
    cx0, cy0, cx1, cy1 = crop_norm
    cw = max(1e-6, cx1 - cx0)
    ch = max(1e-6, cy1 - cy0)
    remapped = []
    for b in blocks:
        bb = b.get("bbox_norm")
        if not (isinstance(bb, list) and len(bb) == 4):
            continue
        nx0 = max(0.0, min(1.0, (float(bb[0]) - cx0) / cw))
        ny0 = max(0.0, min(1.0, (float(bb[1]) - cy0) / ch))
        nx1 = max(0.0, min(1.0, (float(bb[2]) - cx0) / cw))
        ny1 = max(0.0, min(1.0, (float(bb[3]) - cy0) / ch))
        remapped.append({**b, "bbox_norm": [round(nx0, 4), round(ny0, 4), round(nx1, 4), round(ny1, 4)]})
    return remapped


def _apply_crop_norm(im: Image.Image, crop_norm: tuple[float, float, float, float] | None) -> Image.Image:
    if not crop_norm:
        return im
    cx0, cy0, cx1, cy1 = crop_norm
    w, h = im.size
    box = (int(cx0 * w), int(cy0 * h), int(cx1 * w), int(cy1 * h))
    if box[2] - box[0] < 180 or box[3] - box[1] < 140:
        return im
    return im.crop(box)


def render_page_images(
    source_bytes: bytes,
    is_pdf: bool,
    rotation_cw: int = 0,
    dpi: int = 160,
    crop_norm: tuple[float, float, float, float] | None = None,
) -> list[Image.Image]:
    """Rasterize PDF pages or load an image file, deskew via Vision rotation_cw, and optionally Vision-crop."""
    if not is_pdf:
        im = deskew_pil_image(Image.open(io.BytesIO(source_bytes)), rotation_cw)
        return [_apply_crop_norm(im, crop_norm)]
    images: list[Image.Image] = []
    with fitz.open(stream=source_bytes, filetype="pdf") as doc:
        for i, page in enumerate(doc):
            pix = page.get_pixmap(dpi=dpi, alpha=False)
            im = Image.open(io.BytesIO(pix.tobytes("png"))).convert("RGB")
            if rotation_cw % 360:
                im = deskew_pil_image(im, rotation_cw)
            if i == 0 and crop_norm:
                im = _apply_crop_norm(im, crop_norm)
            images.append(im)
    return images


def render_preview_jpeg(
    source_bytes: bytes,
    is_pdf: bool,
    rotation_cw: int = 0,
    crop_norm: tuple[float, float, float, float] | None = None,
    max_width: int = 920,
) -> bytes:
    """Return a clean JPEG preview of page 1 (cropped cleanly via Vision bbox_norm when available)."""
    imgs = render_page_images(source_bytes, is_pdf=is_pdf, rotation_cw=rotation_cw, dpi=160, crop_norm=crop_norm)
    im = imgs[0].convert("RGB")
    if im.width > max_width:
        h = int(im.height * max_width / im.width)
        im = im.resize((max_width, h), Image.Resampling.LANCZOS)
    buf = io.BytesIO()
    im.save(buf, format="JPEG", quality=88, optimize=True)
    return buf.getvalue()


def render_pdf_first_page_jpeg(pdf_bytes: bytes, dpi: int = 150) -> bytes:
    """Render page 1 of a compiled output PDF back to JPEG for closed-loop Document AI legibility audit."""
    with fitz.open(stream=pdf_bytes, filetype="pdf") as doc:
        pix = doc[0].get_pixmap(dpi=dpi, alpha=False)
        im = Image.open(io.BytesIO(pix.tobytes("png"))).convert("RGB")
    buf = io.BytesIO()
    im.save(buf, format="JPEG", quality=92)
    return buf.getvalue()


def check_critical_token_survival(critical_tokens: list[str], post_ocr_text: str) -> dict[str, Any]:
    """Compare critical fields (IDs, dates, amounts, Indic name parts) against post-compression OCR text."""
    hay = normalize_numerals(post_ocr_text).casefold()
    hay_compact = re.sub(r"[\s,₹/-]+", "", hay)
    checked: list[dict[str, Any]] = []
    seen: set[str] = set()
    for raw_tok in critical_tokens:
        tok = raw_tok.strip()
        if not tok or len(tok) < 2:
            continue
        key = normalize_numerals(tok).casefold()
        if key in seen:
            continue
        seen.add(key)
        tok_compact = re.sub(r"[\s,₹/-]+", "", key)
        survived = (key in hay) or (len(tok_compact) >= 3 and tok_compact in hay_compact)
        checked.append({"token": tok, "survived": survived})
    total = len(checked)
    passed = sum(1 for c in checked if c["survived"])
    return {
        "total": total,
        "survived": passed,
        "rate": round(passed / total, 3) if total else 1.0,
        "all_survived": (passed == total),
        "tokens": checked,
    }


def _html_to_compact_pdf(body_html: str) -> bytes:
    """Render clean editorial HTML into a compact single-page A4 PDF using PyMuPDF."""
    doc = fitz.open()
    page = doc.new_page(width=595, height=842)
    css = """
    body { font-family: Helvetica, Arial, sans-serif; color: #1b2421; font-size: 10.5pt; line-height: 1.48; }
    h1 { font-size: 15pt; margin: 0 0 4pt 0; color: #14362e; }
    h2 { font-size: 11pt; margin: 14pt 0 6pt 0; color: #14362e; border-bottom: 1px solid #cfd6d2; padding-bottom: 3pt; }
    .eyebrow { font-size: 8.5pt; text-transform: uppercase; letter-spacing: 0.8pt; color: #54665f; margin-bottom: 4pt; }
    .badge { display: inline-block; font-size: 8pt; font-weight: bold; color: #7a4c14; background: #fef3dc; padding: 2pt 6pt; border: 1px solid #e2c58f; border-radius: 3pt; }
    .meta { font-size: 9pt; color: #52615b; margin: 6pt 0 12pt 0; }
    table { width: 100%; border-collapse: collapse; margin: 8pt 0 12pt 0; font-size: 9.2pt; }
    th, td { border: 1px solid #d5dbd7; padding: 5.5pt 7.5pt; text-align: left; vertical-align: top; }
    th { background: #f2f5f3; font-weight: bold; color: #20312b; }
    .quote { font-family: Times-Roman, Georgia, serif; font-size: 11.5pt; background: #f9faf8; border-left: 3px solid #00634e; padding: 10pt 12pt; margin: 12pt 0; }
    .sig { margin-top: 26pt; font-size: 9.5pt; color: #404f49; }
    .note { font-size: 8.5pt; color: #5d6a65; margin-top: 10pt; border-top: 1px dashed #c8d0cc; padding-top: 8pt; }
    """
    page.insert_htmlbox(fitz.Rect(42, 42, 553, 800), body_html, css=css)
    try:
        doc.subset_fonts()
    except Exception:
        pass
    out = doc.tobytes(deflate=True, garbage=3)
    doc.close()
    return out


def build_translation_annexure_pdf(
    doc_title: str,
    source_lang_label: str,
    issuing_authority: str,
    fields: list[tuple[str, str]],
    translated_text: str,
) -> bytes:
    """Create a clearly labeled Self-Attestation / Notary-Ready English Draft Translation Sheet."""
    rows_html = "".join(
        f"<tr><td style='width:34%;color:#4d5c56;'>{html.escape(k)}</td><td><b>{html.escape(v)}</b></td></tr>"
        for k, v in fields
        if v
    )
    excerpt = html.escape(translated_text.strip()[:1400]).replace("\n", "<br>")
    body = f"""
    <div class="eyebrow">Packet Finisher · English Draft Translation Annexure</div>
    <h1>{html.escape(doc_title)} — English Translation Draft</h1>
    <div><span class="badge">DRAFT · SELF-ATTESTATION / NOTARY READY</span></div>
    <p class="meta">Source language: <b>{html.escape(source_lang_label)}</b> · Issuing authority: <b>{html.escape(issuing_authority or 'Original attached')}</b> · Generated via Sarvam Document AI + Mayura v1 (formal mode, international numerals).</p>
    <h2>Normalized Key Fields</h2>
    <table>{rows_html or '<tr><td>See translated text below</td></tr>'}</table>
    <h2>Formal English Rendering</h2>
    <p style="font-size:9.5pt;">{excerpt}</p>
    <p class="note"><b>Verification notice:</b> This is a machine-assisted English draft prepared for self-attestation or formal notarization. Compare all names, dates, and figures against the attached original scan before signing or uploading.</p>
    <div class="sig">Co-Applicant / Applicant Signature: ____________________________ &nbsp;&nbsp;&nbsp; Date: ______________</div>
    """
    return _html_to_compact_pdf(body)


def build_affidavit_pdf(
    canonical_name: str,
    name_variants: list[dict[str, str]],
    pan_or_id: str,
    portal_name: str,
    statement_text: str,
    today_str: str,
) -> bytes:
    """Create a printable One-and-Same-Person Declaration Draft PDF."""
    rows_html = "".join(
        f"<tr><td>{html.escape(v.get('doc_label', ''))}</td>"
        f"<td>{html.escape(v.get('language', ''))}</td>"
        f"<td><b>{html.escape(v.get('name_roman_or_en', v.get('name', '')))}</b></td></tr>"
        for v in name_variants
    )
    body = f"""
    <div class="eyebrow">Packet Finisher · Pre-Filled Identity Declaration Draft</div>
    <h1>One-and-Same-Person Declaration</h1>
    <div><span class="badge">DRAFT · REVIEW AND SIGN BEFORE SUBMISSION</span></div>
    <p class="meta">Prepared for: <b>{html.escape(portal_name)}</b> · Date: <b>{html.escape(today_str)}</b> · Reference ID: <b>{html.escape(pan_or_id or 'Attached KYC')}</b></p>
    <div class="quote">&ldquo;{html.escape(statement_text)}&rdquo;</div>
    <h2>Document Name Variants Reconciled</h2>
    <table>
      <tr><th>Document</th><th>Script / Language</th><th>Name Shown (English / Transliterated)</th></tr>
      {rows_html}
    </table>
    <p class="note"><b>Instructions:</b> Print on plain paper for self-declaration or on non-judicial stamp paper if your lender requires notarization. Confirm that every name above belongs to the same individual before signing.</p>
    <div class="sig">Declarant Name: <b>{html.escape(canonical_name)}</b><br><br>Signature: ____________________________ &nbsp;&nbsp;&nbsp; Place &amp; Date: ____________________</div>
    """
    return _html_to_compact_pdf(body)


def build_audit_report_pdf(packet: dict[str, Any]) -> bytes:
    """Create 00_Packet_Audit_Report.pdf including post-compression OCR verification proof."""
    inc_rows = "".join(
        f"<tr><td>{html.escape(d['output_filename'])}</td>"
        f"<td>{html.escape(d['slot_label'])}</td>"
        f"<td>{d['size_kb']:.1f} / {d['max_kb']} KB</td>"
        f"<td>{html.escape(d.get('ocr_proof_label', 'Compiled'))}</td>"
        f"<td>{html.escape(d['status_note'])}</td></tr>"
        for d in packet.get("included_files", [])
    )
    exc_rows = "".join(
        f"<tr><td>{html.escape(d['source_filename'])}</td>"
        f"<td>{html.escape(d['language_label'])}</td>"
        f"<td>{html.escape(d['reason'])}</td></tr>"
        for d in packet.get("excluded_files", [])
    )
    exc_section = (
        f"<h2>Excluded Files (Held Out to Prevent Portal Bounce)</h2>"
        f"<table><tr><th>File</th><th>Language</th><th>Reason</th></tr>{exc_rows}</table>"
        if exc_rows
        else ""
    )
    body = f"""
    <div class="eyebrow">Packet Finisher · Closed-Loop OCR-Verified Audit Receipt</div>
    <h1>{html.escape(packet.get('portal_name', 'Portal Packet'))} — Audit Report</h1>
    <p class="meta">Date: <b>{html.escape(packet.get('today_str', ''))}</b> · Mode: <b>{html.escape(packet.get('mode', 'live'))}</b></p>
    <h2>Included Portal-Ready Files</h2>
    <table>
      <tr><th>Output File</th><th>Slot</th><th>Byte Budget</th><th>Post-Compression OCR</th><th>Actions</th></tr>
      {inc_rows}
    </table>
    {exc_section}
    <p class="note">Generated deterministically via PyMuPDF from Sarvam Document AI (bbox crop + closed-loop OCR verification), Mayura v1, Sarvam Prism, and Sarvam 105B.</p>
    """
    return _html_to_compact_pdf(body)


def _enhance_for_strategy(im: Image.Image, strategy: str) -> Image.Image:
    if strategy == "grayscale_adaptive":
        g = ImageOps.grayscale(im)
        g = ImageOps.autocontrast(g, cutoff=1)
        g = g.filter(ImageFilter.UnsharpMask(radius=1.1, percent=130, threshold=3))
        return g
    return im.convert("RGB")


def compress_to_under_kb(
    source_bytes: bytes,
    is_pdf: bool,
    max_kb: int = 200,
    rotation_cw: int = 0,
    crop_norm: tuple[float, float, float, float] | None = None,
    strategy: str = "color_cropped",
    output_format: str = "pdf",
    append_pdf_bytes: bytes | None = None,
) -> tuple[bytes, dict[str, Any]]:
    """Binary-search scale & JPEG quality under `max_kb`, supporting Vision crop + adaptive grayscale."""
    t0 = time.perf_counter()
    max_bytes = max_kb * 1024
    raw_imgs = render_page_images(
        source_bytes, is_pdf=is_pdf, rotation_cw=rotation_cw, dpi=160, crop_norm=crop_norm
    )
    prepped = [_enhance_for_strategy(im, strategy) for im in raw_imgs]

    def _assemble(scale: float, quality: int) -> bytes:
        if output_format == "jpg":
            im0 = prepped[0]
            w = max(200, int(im0.width * scale))
            h = max(200, int(im0.height * scale))
            resized = im0.resize((w, h), Image.Resampling.LANCZOS) if scale < 1.0 else im0
            jbuf = io.BytesIO()
            resized.save(jbuf, format="JPEG", quality=quality, optimize=True)
            return jbuf.getvalue()

        out = fitz.open()
        for im in prepped:
            w = max(320, int(im.width * scale))
            h = max(320, int(im.height * scale))
            resized = im.resize((w, h), Image.Resampling.LANCZOS) if scale < 1.0 else im
            jbuf = io.BytesIO()
            resized.save(jbuf, format="JPEG", quality=quality, optimize=True)
            pt_w = 595.0
            pt_h = pt_w * (resized.height / max(1, resized.width))
            page = out.new_page(width=pt_w, height=pt_h)
            page.insert_image(page.rect, stream=jbuf.getvalue())
        if append_pdf_bytes:
            with fitz.open(stream=append_pdf_bytes, filetype="pdf") as extra:
                out.insert_pdf(extra)
        data = out.tobytes(deflate=True, garbage=3)
        out.close()
        return data

    # Passthrough only when no crop, no rotation, no annexure, color_cropped, and already <= max_kb
    if (
        output_format == "pdf"
        and is_pdf
        and strategy == "color_cropped"
        and crop_norm is None
        and (rotation_cw % 360 == 0)
        and not append_pdf_bytes
        and len(source_bytes) <= max_bytes
    ):
        return source_bytes, {
            "strategy": "passthrough",
            "vision_cropped": False,
            "scale": 1.0,
            "quality": 100,
            "raw_kb": round(len(source_bytes) / 1024, 1),
            "bytes": len(source_bytes),
            "kb": round(len(source_bytes) / 1024, 1),
            "max_kb": max_kb,
            "elapsed_ms": int((time.perf_counter() - t0) * 1000),
        }

    best: tuple[bytes, float, int] | None = None
    for scale in (1.0, 0.85, 0.72, 0.60, 0.50, 0.40, 0.32, 0.25):
        lo, hi = 24, 92
        found: tuple[bytes, float, int] | None = None
        while lo <= hi:
            mid = (lo + hi) // 2
            candidate = _assemble(scale, mid)
            if len(candidate) <= max_bytes:
                found = (candidate, scale, mid)
                lo = mid + 1
            else:
                hi = mid - 1
        if found is not None:
            best = found
            break

    if best is None:
        raise ValueError(f"Unable to compress document under {max_kb} KB (annexure may exceed budget).")

    out_bytes, used_scale, used_q = best
    return out_bytes, {
        "strategy": strategy,
        "vision_cropped": crop_norm is not None,
        "scale": used_scale,
        "quality": used_q,
        "raw_kb": round(len(source_bytes) / 1024, 1),
        "bytes": len(out_bytes),
        "kb": round(len(out_bytes) / 1024, 1),
        "max_kb": max_kb,
        "elapsed_ms": int((time.perf_counter() - t0) * 1000),
    }


def build_packet_zip(entries: list[tuple[str, bytes]], slot_caps: dict[str, int] | None = None) -> bytes:
    """Package compiled files into a deterministic ZIP, enforcing per-file byte budgets."""
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, mode="w", compression=zipfile.ZIP_DEFLATED) as zf:
        for name, data in entries:
            cap = (slot_caps or {}).get(name)
            if cap is not None and len(data) > cap * 1024:
                raise ValueError(f"{name} exceeds {cap} KB limit ({len(data)/1024:.1f} KB).")
            zf.writestr(name, data)
    return buf.getvalue()
