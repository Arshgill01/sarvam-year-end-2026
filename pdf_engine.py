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


def fine_deskew_image(img: Image.Image, max_angle: float = 6.0) -> tuple[Image.Image, float]:
    """Straighten mild handheld camera skew (±max_angle°) via pure-Pillow horizontal projection sharpness."""
    rgb = img.convert("RGB")
    w, h = rgb.size
    if w < 120 or h < 120:
        return rgb, 0.0

    # Downsample to ~300px wide for sub-25ms projection scan
    sw = min(300, w)
    sh = max(60, int(h * sw / w))
    gray = rgb.resize((sw, sh), Image.Resampling.BILINEAR).convert("L")
    ink = gray.point(lambda p: 1 if p < 185 else 0, mode="L")
    raw_ink = ink.tobytes()
    ink_total = sum(raw_ink)
    if ink_total < (sw * sh) * 0.008 or ink_total > (sw * sh) * 0.65:
        return rgb, 0.0

    def _score(angle: float) -> int:
        rot = ink if angle == 0.0 else ink.rotate(angle, resample=Image.Resampling.NEAREST, expand=False, fillcolor=0)
        buf = rot.tobytes()
        # Sum of squared row-to-row ink gradients peaks sharply when ruled lines & text baselines are horizontal
        prev = sum(buf[0:sw])
        acc = 0
        for row in range(1, sh):
            off = row * sw
            cur = sum(buf[off : off + sw])
            d = cur - prev
            acc += d * d
            prev = cur
        return acc

    zero_score = _score(0.0)
    best_angle = 0.0
    best_score = zero_score

    # Coarse scan (-max_angle..+max_angle step 0.5°), then refine ±0.4° step 0.2°
    steps = int(round(max_angle * 2))
    for k in range(-steps, steps + 1):
        if k == 0:
            continue
        ang = k * 0.5
        sc = _score(ang)
        if sc > best_score:
            best_score = sc
            best_angle = ang

    if best_angle != 0.0:
        for delta in (-0.4, -0.2, 0.2, 0.4):
            ang = round(best_angle + delta, 2)
            if abs(ang) > max_angle:
                continue
            sc = _score(ang)
            if sc > best_score:
                best_score = sc
                best_angle = ang

    if abs(best_angle) < 0.4 or best_score < zero_score * 1.06:
        return rgb, 0.0

    # Sample four inset corners to match paper background seamlessly
    pad_x, pad_y = max(2, w // 40), max(2, h // 40)
    corners = [
        rgb.getpixel((pad_x, pad_y)),
        rgb.getpixel((w - 1 - pad_x, pad_y)),
        rgb.getpixel((pad_x, h - 1 - pad_y)),
        rgb.getpixel((w - 1 - pad_x, h - 1 - pad_y)),
    ]
    bg = tuple(sorted(c[ch] for c in corners)[2] for ch in range(3))
    straight = rgb.rotate(best_angle, resample=Image.Resampling.BICUBIC, expand=False, fillcolor=bg)
    return straight, best_angle


def render_page_images(
    source_bytes: bytes,
    is_pdf: bool,
    rotation_cw: int = 0,
    dpi: int = 160,
    crop_norm: tuple[float, float, float, float] | None = None,
    auto_straighten: bool = True,
) -> list[Image.Image]:
    """Rasterize PDF pages or load an image file, deskew via Vision rotation_cw + fine skew, and optionally Vision-crop."""
    if not is_pdf:
        im = deskew_pil_image(Image.open(io.BytesIO(source_bytes)), rotation_cw)
        im = _apply_crop_norm(im, crop_norm)
        if auto_straighten:
            im, _ = fine_deskew_image(im)
        return [im]
    images: list[Image.Image] = []
    with fitz.open(stream=source_bytes, filetype="pdf") as doc:
        for i, page in enumerate(doc):
            pix = page.get_pixmap(dpi=dpi, alpha=False)
            im = Image.open(io.BytesIO(pix.tobytes("png"))).convert("RGB")
            if rotation_cw % 360:
                im = deskew_pil_image(im, rotation_cw)
            if i == 0 and crop_norm:
                im = _apply_crop_norm(im, crop_norm)
            if auto_straighten:
                im, _ = fine_deskew_image(im)
            images.append(im)
    return images


def render_preview_jpeg(
    source_bytes: bytes,
    is_pdf: bool,
    rotation_cw: int = 0,
    crop_norm: tuple[float, float, float, float] | None = None,
    max_width: int = 920,
    auto_straighten: bool = True,
) -> bytes:
    """Return a clean JPEG preview of page 1 (cropped cleanly via Vision bbox_norm when available)."""
    imgs = render_page_images(
        source_bytes,
        is_pdf=is_pdf,
        rotation_cw=rotation_cw,
        dpi=160,
        crop_norm=crop_norm,
        auto_straighten=auto_straighten,
    )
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


def _ascii_safe(text: str) -> str:
    """Keep built-in PDF Base-14 Helvetica text clean and zero-font-overhead (~2-4 KB PDFs)."""
    s = (
        pdf_engine_norm(text)
        .replace("₹", "Rs. ")
        .replace("—", "-")
        .replace("–", "-")
        .replace("“", '"')
        .replace("”", '"')
        .replace("’", "'")
        .replace("·", "|")
        .replace("≤", "<=")
    )
    # Remove any non-Latin parenthetical annotations like '(from १७००...)' or '(राजेश ...)'
    s = re.sub(r"\([^)]*[^\x00-\x7F][^)]*\)", "", s)
    s = "".join(ch if 32 <= ord(ch) <= 126 or ch in "\n\t" else " " for ch in s)
    return "\n".join(" ".join(line.split()) for line in s.splitlines())


def pdf_engine_norm(text: str) -> str:
    return normalize_numerals(text)


def _render_base14_pdf(
    eyebrow: str,
    title: str,
    badge: str,
    meta: str,
    sections: list[tuple[str, Any]],
    footer_note: str,
    signature_line: str = "",
) -> bytes:
    """Build a crisp, printable ~2-4 KB A4 PDF using built-in Base-14 Helvetica (zero embedded font bloat)."""
    doc = fitz.open()
    page = doc.new_page(width=595, height=842)
    margin = 44
    width = 595 - 2 * margin
    y = 44.0

    def draw_text(text: str, size: float, font: str = "helv", color=(0.11, 0.14, 0.13), indent: float = 0.0, pad: float = 6.0) -> None:
        nonlocal y
        clean = _ascii_safe(text).strip()
        if not clean:
            return
        rect = fitz.Rect(margin + indent, y, margin + width, 795)
        # Estimate needed height iteratively via insert_textbox return value
        lh = size * 1.42
        est_lines = sum(max(1, int(len(ln) * size * 0.56 / max(60, width - indent)) + 1) for ln in clean.splitlines())
        h = max(lh + 4, est_lines * lh + 8)
        box = fitz.Rect(margin + indent, y, margin + width, min(795, y + h))
        rc = page.insert_textbox(box, clean, fontsize=size, fontname=font, color=color, lineheight=1.38)
        while rc < 0 and box.y1 < 795:
            box = fitz.Rect(box.x0, box.y0, box.x1, min(795, box.y1 + lh * 2))
            rc = page.insert_textbox(box, clean, fontsize=size, fontname=font, color=color, lineheight=1.38)
        used_lines = max(1, est_lines)
        y = min(790, y + used_lines * lh + pad)

    draw_text(eyebrow.upper(), 8.0, "hebo", color=(0.35, 0.42, 0.39), pad=3)
    draw_text(title, 15.5, "hebo", color=(0.05, 0.34, 0.27), pad=5)
    if badge:
        badge_rect = fitz.Rect(margin, y, margin + min(width, len(badge) * 5.2 + 16), y + 17)
        page.draw_rect(badge_rect, color=(0.78, 0.62, 0.36), fill=(0.99, 0.96, 0.88), width=0.7)
        page.insert_text((margin + 7, y + 12), _ascii_safe(badge), fontsize=8.0, fontname="hebo", color=(0.48, 0.28, 0.06))
        y += 25
    draw_text(meta, 9.0, "helv", color=(0.34, 0.39, 0.37), pad=10)

    for sec_title, payload in sections:
        if y > 730:
            break
        if sec_title:
            page.draw_line((margin, y + 14), (margin + width, y + 14), color=(0.82, 0.85, 0.83), width=0.7)
            draw_text(sec_title, 10.5, "hebo", color=(0.08, 0.24, 0.20), pad=8)
        if isinstance(payload, dict) and payload.get("kind") == "quote":
            q_top = y
            draw_text(f'"{payload["text"]}"', 11.5, "tiit", color=(0.14, 0.18, 0.16), indent=14, pad=10)
            page.draw_line((margin + 4, q_top), (margin + 4, y - 6), color=(0.04, 0.36, 0.28), width=2.4)
        elif isinstance(payload, list):
            # Table rows: list of tuples
            for r_idx, row in enumerate(payload[:14]):
                if y > 745:
                    break
                cols = [str(c) for c in row]
                n = max(1, len(cols))
                col_w = width / n if n > 2 else None
                row_h = 20.0
                if r_idx == 0 and len(cols) >= 3:
                    page.draw_rect(fitz.Rect(margin, y, margin + width, y + row_h), color=(0.82, 0.84, 0.82), fill=(0.95, 0.96, 0.95), width=0.5)
                    fnt = "hebo"
                else:
                    page.draw_rect(fitz.Rect(margin, y, margin + width, y + row_h), color=(0.86, 0.88, 0.86), width=0.5)
                    fnt = "helv"
                if n == 2:
                    page.insert_textbox(fitz.Rect(margin + 6, y + 4, margin + 175, y + row_h), _ascii_safe(cols[0])[:40], fontsize=8.8, fontname="helv", color=(0.35, 0.40, 0.38))
                    page.insert_textbox(fitz.Rect(margin + 180, y + 4, margin + width - 6, y + row_h), _ascii_safe(cols[1])[:78], fontsize=9.0, fontname="hebo", color=(0.10, 0.14, 0.12))
                else:
                    for ci, val in enumerate(cols):
                        cx0 = margin + ci * col_w + 5
                        cx1 = margin + (ci + 1) * col_w - 4
                        page.insert_textbox(fitz.Rect(cx0, y + 4, cx1, y + row_h), _ascii_safe(val)[:36], fontsize=8.3, fontname=fnt, color=(0.12, 0.15, 0.14))
                y += row_h
            y += 10
        else:
            draw_text(str(payload), 9.5, "helv", color=(0.14, 0.18, 0.16), pad=10)

    if footer_note:
        y = max(y + 6, 710)
        page.draw_line((margin, y), (margin + width, y), color=(0.80, 0.82, 0.80), width=0.6)
        y += 8
        draw_text(footer_note, 8.3, "helv", color=(0.38, 0.43, 0.40), pad=12)
    if signature_line:
        draw_text(signature_line, 9.2, "hebo", color=(0.18, 0.22, 0.20), pad=4)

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
    """Create a compact (~3 KB) Self-Attestation / Notary-Ready English Draft Translation Sheet."""
    kv = [(k, v) for k, v in fields if v]
    return _render_base14_pdf(
        eyebrow="Packet Finisher | English Draft Translation Annexure",
        title=f"{doc_title} - English Translation Draft",
        badge="DRAFT - SELF-ATTESTATION / NOTARY READY",
        meta=f"Source language: {source_lang_label} | Authority: {issuing_authority or 'Original attached'} | Sarvam Document AI + Mayura v1 (formal)",
        sections=[
            ("Normalized Key Fields", kv),
            ("Formal English Rendering", translated_text[:1300]),
        ],
        footer_note="Verification notice: Machine-assisted English draft prepared for self-attestation or notarization. Verify all names, dates, and figures against the attached original before signing.",
        signature_line="Applicant / Co-Applicant Signature: ________________________    Date: ____________",
    )


def build_affidavit_pdf(
    canonical_name: str,
    name_variants: list[dict[str, str]],
    pan_or_id: str,
    portal_name: str,
    statement_text: str,
    today_str: str,
) -> bytes:
    """Create a compact (~3 KB) printable One-and-Same-Person Declaration Draft PDF."""
    rows = [("Document", "Language", "Name Shown (English / Transliterated)")] + [
        (v.get("doc_label", ""), v.get("language", ""), v.get("name_roman_or_en", v.get("name", "")))
        for v in name_variants
    ]
    return _render_base14_pdf(
        eyebrow="Packet Finisher | Identity Declaration Draft",
        title="One-and-Same-Person Declaration",
        badge="DRAFT - REVIEW AND SIGN BEFORE SUBMISSION",
        meta=f"Portal: {portal_name} | Date: {today_str} | Reference ID: {pan_or_id or 'Attached KYC'}",
        sections=[
            ("", {"kind": "quote", "text": statement_text}),
            ("Document Name Variants Reconciled", rows),
        ],
        footer_note="Print on plain paper for self-declaration or on non-judicial stamp paper if your lender requires notarization. Confirm every name above belongs to the same person before signing.",
        signature_line=f"Declarant: {canonical_name}    Signature: ________________________    Date: ____________",
    )


def build_audit_report_pdf(packet: dict[str, Any]) -> bytes:
    """Create compact (~3 KB) 00_Packet_Audit_Report.pdf including post-compression OCR proof."""
    inc_rows = [("Output File", "Slot", "Size / Cap", "Post-Compression OCR")] + [
        (d["output_filename"], d["slot_label"], f"{d['size_kb']:.1f} / {d['max_kb']} KB", d.get("ocr_proof_label", "Compiled"))
        for d in packet.get("included_files", [])
    ]
    sections: list[tuple[str, Any]] = [("Included Portal-Ready Files", inc_rows)]
    exc = packet.get("excluded_files") or []
    if exc:
        exc_rows = [("Source File", "Language", "Exclusion Reason")] + [
            (d["source_filename"], d["language_label"], d["reason"]) for d in exc
        ]
        sections.append(("Excluded Files (Held Out to Prevent Bounce)", exc_rows))
    return _render_base14_pdf(
        eyebrow="Packet Finisher | Pre-Upload Audit Receipt",
        title=f"{packet.get('portal_name', 'Portal Packet')} - Audit Report",
        badge="OCR-VERIFIED PACKET RECEIPT",
        meta=f"Date: {packet.get('today_str', '')} | Mode: {packet.get('mode', 'live')}",
        sections=sections,
        footer_note="Compiled deterministically via PyMuPDF from Sarvam Document AI (bbox crop + post-compression OCR verification), Mayura v1, Sarvam Prism, and Sarvam 105B.",
    )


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
