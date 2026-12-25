"""Deterministic PDF splitting, rotation deskew, <200 KB compression, annexures, and ZIP assembly."""
from __future__ import annotations

import html
import io
import time
import zipfile
from typing import Any

import pymupdf as fitz
from PIL import Image, ImageOps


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
    # PIL.Image.rotate rotates counter-clockwise; clockwise norm° == (360 - norm)° CCW
    ccw = (360 - norm) % 360
    return img.rotate(ccw, expand=True)


def render_page_images(source_bytes: bytes, is_pdf: bool, rotation_cw: int = 0, dpi: int = 160) -> list[Image.Image]:
    """Rasterize PDF pages or load an image file and apply upright rotation."""
    if not is_pdf:
        im = Image.open(io.BytesIO(source_bytes))
        return [deskew_pil_image(im, rotation_cw)]
    images: list[Image.Image] = []
    with fitz.open(stream=source_bytes, filetype="pdf") as doc:
        for page in doc:
            pix = page.get_pixmap(dpi=dpi, alpha=False)
            im = Image.open(io.BytesIO(pix.tobytes("png"))).convert("RGB")
            if rotation_cw % 360:
                im = deskew_pil_image(im, rotation_cw)
            images.append(im)
    return images


def render_preview_jpeg(source_bytes: bytes, is_pdf: bool, rotation_cw: int = 0, max_width: int = 920) -> bytes:
    """Return a clean, tightly framed JPEG preview of page 1 for legible browser inspection."""
    imgs = render_page_images(source_bytes, is_pdf=is_pdf, rotation_cw=rotation_cw, dpi=160)
    im = imgs[0].convert("RGB")
    # Trim excess uniform blank page margin (e.g. half-empty A4 scans) while keeping generous breathing room
    gray = im.convert("L")
    mask = gray.point(lambda p: 255 if p < 238 else 0)
    bbox = mask.getbbox()
    if bbox:
        pad = 36
        x0 = max(0, bbox[0] - pad)
        y0 = max(0, bbox[1] - pad)
        x1 = min(im.width, bbox[2] + pad)
        y1 = min(im.height, bbox[3] + pad)
        if (x1 - x0) > 200 and (y1 - y0) > 160:
            im = im.crop((x0, y0, x1, y1))
    if im.width > max_width:
        h = int(im.height * max_width / im.width)
        im = im.resize((max_width, h), Image.Resampling.LANCZOS)
    buf = io.BytesIO()
    im.save(buf, format="JPEG", quality=88, optimize=True)
    return buf.getvalue()


def _html_to_compact_pdf(body_html: str) -> bytes:
    """Render clean editorial HTML into a compact single-page A4 PDF using PyMuPDF."""
    doc = fitz.open()
    page = doc.new_page(width=595, height=842)  # A4 points
    css = """
    body { font-family: Helvetica, Arial, sans-serif; color: #1b2421; font-size: 10.5pt; line-height: 1.48; }
    h1 { font-size: 15pt; margin: 0 0 4pt 0; color: #14362e; }
    h2 { font-size: 11pt; margin: 14pt 0 6pt 0; color: #14362e; border-bottom: 1px solid #cfd6d2; padding-bottom: 3pt; }
    .eyebrow { font-size: 8.5pt; text-transform: uppercase; letter-spacing: 0.8pt; color: #54665f; margin-bottom: 4pt; }
    .badge { display: inline-block; font-size: 8pt; font-weight: bold; color: #7a4c14; background: #fef3dc; padding: 2pt 6pt; border: 1px solid #e2c58f; border-radius: 3pt; }
    .meta { font-size: 9pt; color: #52615b; margin: 6pt 0 12pt 0; }
    table { width: 100%; border-collapse: collapse; margin: 8pt 0 12pt 0; font-size: 9.5pt; }
    th, td { border: 1px solid #d5dbd7; padding: 6pt 8pt; text-align: left; vertical-align: top; }
    th { background: #f2f5f3; font-weight: bold; color: #20312b; }
    .quote { font-family: Times-Roman, Georgia, serif; font-size: 11.5pt; background: #f9faf8; border-left: 3px solid #00634e; padding: 10pt 12pt; margin: 12pt 0; }
    .sig { margin-top: 26pt; font-size: 9.5pt; color: #404f49; }
    .note { font-size: 8.5pt; color: #5d6a65; margin-top: 10pt; border-top: 1px dashed #c8d0cc; padding-top: 8pt; }
    """
    rect = fitz.Rect(42, 42, 553, 800)
    page.insert_htmlbox(rect, body_html, css=css)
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
    """Create 00_Packet_Audit_Report.pdf summarizing included files, byte budgets, and exclusions."""
    inc_rows = "".join(
        f"<tr><td>{html.escape(d['output_filename'])}</td>"
        f"<td>{html.escape(d['slot_label'])}</td>"
        f"<td>{html.escape(d['language_label'])}</td>"
        f"<td>{d['size_kb']:.1f} KB</td>"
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
    <div class="eyebrow">Packet Finisher · Pre-Upload Audit Receipt</div>
    <h1>{html.escape(packet.get('portal_name', 'Portal Packet'))} — Audit Report</h1>
    <p class="meta">Date: <b>{html.escape(packet.get('today_str', ''))}</b> · Size cap: <b>&le; {int(packet.get('max_kb', 200))} KB per PDF</b> · Mode: <b>{html.escape(packet.get('mode', 'live'))}</b></p>
    <h2>Included Portal-Ready PDFs</h2>
    <table>
      <tr><th>Output File</th><th>Slot</th><th>Language</th><th>Size</th><th>Checks</th></tr>
      {inc_rows}
    </table>
    {exc_section}
    <p class="note">Generated deterministically via PyMuPDF from Sarvam Document AI, Mayura v1, Sarvam Prism, and Sarvam 105B checks.</p>
    """
    return _html_to_compact_pdf(body)


def compress_to_under_kb(
    source_bytes: bytes,
    is_pdf: bool,
    max_kb: int = 200,
    rotation_cw: int = 0,
    append_pdf_bytes: bytes | None = None,
) -> tuple[bytes, dict[str, Any]]:
    """Binary-search scale and JPEG quality so output PDF (+ optional annexure) fits strictly <= max_kb."""
    t0 = time.perf_counter()
    max_bytes = max_kb * 1024
    raw_imgs = render_page_images(source_bytes, is_pdf=is_pdf, rotation_cw=rotation_cw, dpi=150)

    def _assemble(scale: float, quality: int) -> bytes:
        out = fitz.open()
        for im in raw_imgs:
            w = max(320, int(im.width * scale))
            h = max(320, int(im.height * scale))
            resized = im.resize((w, h), Image.Resampling.LANCZOS) if scale < 1.0 else im
            jbuf = io.BytesIO()
            resized.save(jbuf, format="JPEG", quality=quality, optimize=True)
            # Fit inside clean A4-proportioned PDF points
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

    # Fast check if raw PDF already fits cleanly with zero rotation and no annexure
    if is_pdf and (rotation_cw % 360 == 0) and not append_pdf_bytes and len(source_bytes) <= max_bytes:
        return source_bytes, {
            "scale": 1.0,
            "quality": 100,
            "bytes": len(source_bytes),
            "kb": round(len(source_bytes) / 1024, 1),
            "elapsed_ms": int((time.perf_counter() - t0) * 1000),
            "passthrough": True,
        }

    best: tuple[bytes, float, int] | None = None
    for scale in (1.0, 0.85, 0.72, 0.60, 0.50, 0.40, 0.32):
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

    pdf_bytes, used_scale, used_q = best
    return pdf_bytes, {
        "scale": used_scale,
        "quality": used_q,
        "bytes": len(pdf_bytes),
        "kb": round(len(pdf_bytes) / 1024, 1),
        "elapsed_ms": int((time.perf_counter() - t0) * 1000),
        "passthrough": False,
    }


def build_packet_zip(entries: list[tuple[str, bytes]], max_kb: int | None = None) -> bytes:
    """Package compiled PDFs into a deterministic ZIP archive, asserting every PDF honors max_kb."""
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, mode="w", compression=zipfile.ZIP_DEFLATED) as zf:
        for name, data in entries:
            if max_kb is not None and name.lower().endswith(".pdf") and len(data) > max_kb * 1024:
                raise ValueError(f"{name} exceeds {max_kb} KB limit ({len(data)/1024:.1f} KB).")
            zf.writestr(name, data)
    return buf.getvalue()
