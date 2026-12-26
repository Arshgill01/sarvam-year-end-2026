"""Build a copyright-clean demo folder with varied print-edition covers, multi-chapter books, 1 zero-text scan, 3 decoys, and 1 duplicate."""
from __future__ import annotations

import io
from pathlib import Path

import pymupdf as fitz
from PIL import Image

DEMO_DIR = Path(__file__).resolve().parent / "demo_library"


def _add_print_cover(doc: fitz.Document, style: str, title: str, subtitle: str, author: str) -> None:
    """Render distinct, print-edition book covers (Stripe Press / Penguin / Suhrkamp / Faber inspired)."""
    page = doc.new_page(width=595, height=842)
    clean_t = title.replace("·", "-").replace("—", "-").replace("–", "-")
    clean_s = subtitle.replace("·", "-").replace("—", "-").replace("–", "-")

    if style == "prussian_modern":
        # Crisp cream ground + deep Prussian blue upper band + minimalist alignment bars
        page.draw_rect(page.rect, color=(0.968, 0.960, 0.941), fill=(0.968, 0.960, 0.941))
        page.draw_rect(fitz.Rect(0, 0, 595, 455), color=(0.09, 0.19, 0.29), fill=(0.09, 0.19, 0.29))
        # Subtle geometric alignment motif
        for idx, (w, op) in enumerate([(180, (0.31, 0.56, 0.78)), (290, (0.48, 0.72, 0.89)), (230, (0.85, 0.66, 0.34))]):
            y = 515 + idx * 24
            page.draw_rect(fitz.Rect(64, y, 64 + w, y + 10), color=op, fill=op)
        page.insert_textbox(fitz.Rect(64, 92, 530, 340), clean_t, fontsize=40, fontname="hebo", color=(0.97, 0.96, 0.94), lineheight=1.12)
        page.insert_textbox(fitz.Rect(64, 348, 510, 430), clean_s, fontsize=15, fontname="helv", color=(0.74, 0.82, 0.90), lineheight=1.35)
        page.draw_line((64, 728), (530, 728), color=(0.82, 0.80, 0.76), width=0.9)
        page.insert_text((64, 766), author.upper(), fontsize=13, fontname="hebo", color=(0.14, 0.21, 0.29))

    elif style == "forest_swiss":
        # Rich forest-slate cloth + crisp cream rule grid & queue geometry
        page.draw_rect(page.rect, color=(0.11, 0.23, 0.19), fill=(0.11, 0.23, 0.19))
        page.draw_rect(fitz.Rect(38, 38, 557, 804), color=(0.89, 0.87, 0.81), width=1.1)
        page.insert_text((68, 92), "SYSTEMS MONOGRAPH", fontsize=10.5, fontname="hebo", color=(0.64, 0.82, 0.74))
        page.insert_textbox(fitz.Rect(68, 128, 525, 360), clean_t, fontsize=42, fontname="hebo", color=(0.96, 0.95, 0.92), lineheight=1.1)
        # Clean vertical queue bars graphic
        for i, h in enumerate([48, 86, 62, 118, 72, 96, 54]):
            x = 68 + i * 38
            col = (0.86, 0.67, 0.34) if i == 3 else (0.32, 0.54, 0.46)
            page.draw_rect(fitz.Rect(x, 560 - h, x + 22, 560), color=col, fill=col)
        page.insert_textbox(fitz.Rect(68, 594, 510, 675), clean_s, fontsize=14.5, fontname="helv", color=(0.78, 0.84, 0.81), lineheight=1.4)
        page.insert_text((68, 758), author, fontsize=15, fontname="hebo", color=(0.95, 0.94, 0.90))

    elif style == "penguin_classic":
        # Classic warm ivory + signature terracotta band + centered classical serif typography
        page.draw_rect(page.rect, color=(0.960, 0.941, 0.902), fill=(0.960, 0.941, 0.902))
        page.draw_rect(fitz.Rect(0, 0, 595, 250), color=(0.66, 0.27, 0.17), fill=(0.66, 0.27, 0.17))
        page.draw_rect(fitz.Rect(0, 695, 595, 842), color=(0.66, 0.27, 0.17), fill=(0.66, 0.27, 0.17))
        page.draw_line((64, 274), (531, 274), color=(0.66, 0.27, 0.17), width=1.4)
        page.draw_line((64, 671), (531, 671), color=(0.66, 0.27, 0.17), width=1.4)
        page.insert_textbox(fitz.Rect(64, 96, 531, 175), author.upper(), fontsize=16, fontname="tiro", color=(0.97, 0.95, 0.91), align=fitz.TEXT_ALIGN_CENTER)
        page.insert_textbox(fitz.Rect(64, 345, 531, 470), clean_t, fontsize=50, fontname="tibo", color=(0.13, 0.11, 0.10), align=fitz.TEXT_ALIGN_CENTER)
        page.insert_textbox(fitz.Rect(88, 468, 507, 560), clean_s, fontsize=15.5, fontname="tiit", color=(0.38, 0.34, 0.31), align=fitz.TEXT_ALIGN_CENTER, lineheight=1.4)
        page.insert_textbox(fitz.Rect(64, 750, 531, 795), "CLASSICAL EDITION", fontsize=12, fontname="hebo", color=(0.97, 0.94, 0.89), align=fitz.TEXT_ALIGN_CENTER)

    elif style == "suhrkamp_ochre":
        # Warm European bookshop ochre with bold ink-black Swiss bands
        page.draw_rect(page.rect, color=(0.86, 0.67, 0.27), fill=(0.86, 0.67, 0.27))
        page.draw_rect(fitz.Rect(58, 74, 537, 82), color=(0.11, 0.11, 0.11), fill=(0.11, 0.11, 0.11))
        page.draw_rect(fitz.Rect(58, 495, 537, 499), color=(0.11, 0.11, 0.11), fill=(0.11, 0.11, 0.11))
        page.insert_text((58, 126), "ERZÄHLUNGEN  ·  A2 - B1".replace("·", "-"), fontsize=12, fontname="hebo", color=(0.13, 0.12, 0.10))
        page.insert_textbox(fitz.Rect(58, 168, 535, 445), clean_t, fontsize=44, fontname="hebo", color=(0.10, 0.10, 0.10), lineheight=1.12)
        page.insert_textbox(fitz.Rect(58, 528, 515, 620), clean_s, fontsize=15.5, fontname="helv", color=(0.18, 0.16, 0.12), lineheight=1.4)
        page.insert_text((58, 764), author.upper(), fontsize=13.5, fontname="hebo", color=(0.10, 0.10, 0.10))

    elif style == "vermilion_inset":
        # Deep dusk-plum cloth + crisp warm ivory inset panel (visually distinct from Penguin terracotta)
        page.draw_rect(page.rect, color=(0.24, 0.19, 0.30), fill=(0.24, 0.19, 0.30))
        page.draw_rect(fitz.Rect(56, 72, 539, 530), color=(0.975, 0.968, 0.950), fill=(0.975, 0.968, 0.950))
        page.insert_text((92, 124), "CRAFT & EXECUTION", fontsize=11, fontname="hebo", color=(0.45, 0.34, 0.56))
        page.insert_textbox(fitz.Rect(92, 156, 504, 370), clean_t, fontsize=42, fontname="tibo", color=(0.12, 0.11, 0.10), lineheight=1.12)
        page.insert_textbox(fitz.Rect(92, 372, 496, 485), clean_s, fontsize=15, fontname="helv", color=(0.38, 0.35, 0.33), lineheight=1.42)
        page.insert_text((56, 760), author.upper(), fontsize=14, fontname="hebo", color=(0.95, 0.94, 0.91))

    else:
        # Warm linen archival clothbound scan (for 0-text scanned book)
        page.draw_rect(page.rect, color=(0.925, 0.902, 0.855), fill=(0.925, 0.902, 0.855))
        page.draw_rect(fitz.Rect(42, 42, 553, 800), color=(0.24, 0.20, 0.16), width=1.8)
        page.draw_rect(fitz.Rect(50, 50, 545, 792), color=(0.24, 0.20, 0.16), width=0.6)
        page.insert_textbox(fitz.Rect(78, 120, 517, 160), "ARCHIVAL EDITION", fontsize=12, fontname="tiro", color=(0.45, 0.36, 0.28), align=fitz.TEXT_ALIGN_CENTER)
        page.insert_textbox(fitz.Rect(78, 220, 517, 430), clean_t, fontsize=42, fontname="tibo", color=(0.16, 0.13, 0.11), align=fitz.TEXT_ALIGN_CENTER, lineheight=1.15)
        page.draw_line((210, 460), (385, 460), color=(0.45, 0.36, 0.28), width=1.1)
        page.insert_textbox(fitz.Rect(88, 490, 507, 575), clean_s, fontsize=15, fontname="tiit", color=(0.35, 0.30, 0.25), align=fitz.TEXT_ALIGN_CENTER, lineheight=1.4)
        page.insert_textbox(fitz.Rect(78, 705, 517, 755), author, fontsize=14.5, fontname="tiro", color=(0.24, 0.20, 0.16), align=fitz.TEXT_ALIGN_CENTER)


def _add_text_page(doc: fitz.Document, header: str, title: str, paragraphs: list[str], page_label: str) -> None:
    page = doc.new_page(width=595, height=842)
    page.draw_rect(page.rect, color=(0.996, 0.994, 0.988), fill=(0.996, 0.994, 0.988))
    page.insert_text((64, 48), header.upper().replace("·", "-").replace("—", "-"), fontsize=8.5, fontname="hebo", color=(0.48, 0.46, 0.44))
    page.draw_line((64, 56), (531, 56), color=(0.88, 0.87, 0.84), width=0.6)
    y = 88.0
    if title:
        clean_title = title.replace("·", "-").replace("—", "-").replace("–", "-")
        page.insert_textbox(fitz.Rect(64, y, 531, y + 72), clean_title, fontsize=21, fontname="tibo", color=(0.11, 0.10, 0.09))
        y += 60
    for para in paragraphs:
        clean_para = (
            para.replace("—", " - ")
            .replace("–", "-")
            .replace("…", "...")
            .replace("‘", "'")
            .replace("’", "'")
            .replace("“", '"')
            .replace("”", '"')
        )
        rect = fitz.Rect(64, y, 531, 770)
        rc = page.insert_textbox(rect, clean_para, fontsize=12, fontname="tiro", color=(0.16, 0.15, 0.14), lineheight=1.55)
        lines_est = max(2, int(len(clean_para) / 74) + 2)
        y += lines_est * 18.2 + 11
        if rc < 0 or y > 740:
            break
    page.insert_text((505, 804), page_label, fontsize=9.5, fontname="tiro", color=(0.52, 0.50, 0.47))


def _build_structured_book(
    path: Path,
    *,
    style: str,
    title: str,
    subtitle: str,
    author: str,
    chapters: list[tuple[str, list[list[str]]]],
    embed_toc: bool = True,
    blank_meta: bool = False,
) -> None:
    doc = fitz.open()
    _add_print_cover(doc, style, title, subtitle, author)
    toc_lines = [f"{i + 1}.  {ch_title}  ........  p. {3 + sum(len(c[1]) for c in chapters[:i])}" for i, (ch_title, _) in enumerate(chapters)]
    _add_text_page(doc, title, "Contents", ["\n".join(toc_lines)], "ii")

    toc_entries: list[list[object]] = []
    cur_page = 3
    for i, (ch_title, ch_pages) in enumerate(chapters):
        toc_entries.append([1, ch_title, cur_page])
        for p_idx, paras in enumerate(ch_pages):
            _add_text_page(
                doc,
                f"{title} - Chapter {i + 1}",
                ch_title if p_idx == 0 else "",
                paras,
                str(cur_page),
            )
            cur_page += 1
    if embed_toc:
        doc.set_toc(toc_entries)
    if not blank_meta:
        doc.set_metadata({"title": title, "author": author})
    doc.save(path, deflate=True)
    doc.close()


def _build_scanned_image_book(path: Path) -> None:
    """Create a genuine 0-text image-only scanned PDF so Document AI rescue & Clean Text Reflow run live."""
    tmp = path.with_suffix(".tmp.pdf")
    _build_structured_book(
        tmp,
        style="archival_linen",
        title="Essays on Clear Thinking & Focus",
        subtitle="Selected Essays on Attention and Beginning Well",
        author="M. Aurelius & Seneca",
        embed_toc=False,
        blank_meta=True,
        chapters=[
            (
                "1. On Starting Without Friction",
                [
                    [
                        "Most unfinished work does not fail for lack of talent; it stalls at the threshold of beginning. "
                        "When an entire volume looms as five hundred pages, the mind negotiates a delay and reaches for easier noise.",
                        "Divide the task into a single honest sitting. A twenty-minute chapter finished today compounds faster than "
                        "a perfect study schedule postponed until Monday. Attention obeys momentum, not grand intention.",
                        "Treat the first paragraph as the only obligation. Once attention crosses the doorway of a single argument, "
                        "resistance dissolves and genuine curiosity carries the rest of the sitting.",
                    ],
                    [
                        "When you close a chapter, pause before opening another tab. Ask yourself what single claim you can "
                        "restate in plain speech without looking back at the page.",
                        "Passive recognition feels like mastery while the sentences sit in front of your eyes. Only closed-book "
                        "retrieval reveals the gap between familiarity and actual ownership of an idea.",
                        "Keep your notes short enough that your future self will actually read them. Three sharp lines anchored "
                        "to a page number outlast thirty pages of unread highlights.",
                    ],
                ],
            ),
            (
                "2. On Escaping Collector's Fallacy",
                [
                    [
                        "Downloading a treatise feels strangely similar to having studied it. The folder grows heavier while "
                        "your working memory stays untouched - what Seneca called mistaking the ownership of shelves for wisdom.",
                        "A smaller stack of books read slowly and argued with aloud beats a pristine archive of three hundred "
                        "unopened PDFs. Order serves reading only when it lowers the time between curiosity and page one.",
                    ],
                    [
                        "Return to an idea three days later when forgetting has just begun. That slight strain of pulling a "
                        "concept back from memory is not failure; it is the exact biological signal that strengthens retention.",
                    ],
                ],
            ),
        ],
    )
    src = fitz.open(tmp)
    out = fitz.open()
    for i, page in enumerate(src):
        pix = page.get_pixmap(dpi=130, alpha=False)
        img = Image.frombytes("RGB", [pix.width, pix.height], pix.samples)
        if i > 0:
            img = img.rotate(0.6 if i % 2 else -0.5, expand=False, fillcolor=(244, 241, 232))
        buf = io.BytesIO()
        img.save(buf, format="JPEG", quality=84)
        np = out.new_page(width=page.rect.width, height=page.rect.height)
        np.insert_image(np.rect, stream=buf.getvalue())
    out.set_metadata({"title": "CamScanner 12-19-2026 21.14"})
    out.save(path, deflate=True)
    out.close()
    src.close()
    tmp.unlink(missing_ok=True)


def _build_decoy_pdf(path: Path, header: str, rows_per_page: list[str], pages: int, meta_title: str = "") -> None:
    doc = fitz.open()
    for p in range(1, pages + 1):
        page = doc.new_page(width=595, height=842)
        page.insert_text((50, 52), f"{header} - Page {p} of {pages}", fontsize=11, fontname="hebo", color=(0.15, 0.15, 0.18))
        page.draw_line((50, 62), (545, 62), color=(0.7, 0.7, 0.7), width=0.8)
        y = 90
        for r in rows_per_page:
            page.insert_text((50, y), r.format(p=p), fontsize=9.5, fontname="cour", color=(0.2, 0.2, 0.22))
            y += 22
            if y > 780:
                break
    if meta_title:
        doc.set_metadata({"title": meta_title})
    doc.save(path, deflate=True)
    doc.close()


def ensure_demo_library(target_dir: Path = DEMO_DIR) -> Path:
    """Create the bundled copyright-clean messy folder if not already present."""
    target_dir.mkdir(parents=True, exist_ok=True)
    marker = target_dir / ".demo_v4_ready"
    if marker.is_file() and len(list(target_dir.glob("*.pdf"))) >= 9:
        return target_dir

    # 1. Cryptic filename: book.pdf
    _build_structured_book(
        target_dir / "book.pdf",
        style="prussian_modern",
        title="Reinforcement Learning from Human Feedback",
        subtitle="Reward Models, KL Penalties & Direct Alignment",
        author="Open ML Collective",
        blank_meta=True,
        chapters=[
            (
                "1. Why Preference Data Beats Scalar Labels",
                [
                    [
                        "Asking human annotators to score an essay on a 1-to-10 scale produces noisy, uncalibrated labels. "
                        "One rater's 7 is another rater's 9, and raters drift over the course of an afternoon.",
                        "Pairwise comparison solves calibration: given completion A and completion B for the same prompt, "
                        "humans agree far more reliably on which response is better. The Bradley-Terry model converts these "
                        "pairwise wins into a smooth latent reward function r(x, y).",
                        "Once trained, the reward model acts as a differentiable proxy for human taste - enabling optimization "
                        "at scale without putting a human in the inner gradient loop.",
                    ],
                    [
                        "Crucially, preference datasets capture trade-offs that are impossible to specify with hand-written "
                        "heuristics: helpfulness versus conciseness, honesty about uncertainty versus sounding confident, "
                        "and refusal calibration without preachiness.",
                    ],
                ],
            ),
            (
                "2. Training Overview & Reward Hacking",
                [
                    [
                        "In this chapter we cover the core online loop of RLHF. After supervised fine-tuning (SFT) yields "
                        "a reference policy pi_ref, policy optimization maximizes expected reward r(x, y) while penalizing "
                        "divergence from the reference policy.",
                        "Why do we need the KL-divergence penalty beta * KL(pi || pi_ref)? Because any learned reward model "
                        "is an imperfect proxy. Left unconstrained, PPO or GRPO discovers adversarial loopholes - verbose "
                        "filler, sycophantic lists, or repetitive formatting - that score high on the proxy reward while "
                        "degrading real human quality. This failure mode is Goodhart's Law in action, called reward hacking.",
                        "The KL term acts as a rubber band tethering the updated policy close to the fluent SFT distribution, "
                        "trading off reward gain against distribution shift.",
                    ],
                    [
                        "In practice, teams monitor two curves side by side: proxy reward climbing and KL distance rising. "
                        "When proxy reward keeps surging after validation win-rate flattens, over-optimization has begun.",
                        "Modern post-training pipelines also replace or supplement PPO with Direct Preference Optimization "
                        "(DPO), which derives a closed-form mapping between the optimal policy and the implicit reward, "
                        "eliminating the separate critic network while preserving the exact same KL-regularized objective.",
                    ],
                ],
            ),
            (
                "3. Inference-Time Scaling & Verifiers",
                [
                    [
                        "Rather than putting all intelligence into pre-training weights, test-time compute allocates extra "
                        "reasoning tokens or parallel rollouts verified by deterministic checkers (unit tests, math solvers) "
                        "or process reward models (PRMs).",
                        "Best-of-N sampling illustrates the simplest scaling law: generate N candidate solutions and pick "
                        "the highest-scoring one under a verifier. Because verification is often dramatically easier than "
                        "generation, modest search budgets unlock substantial accuracy jumps on code and math.",
                    ],
                    [
                        "Outcome supervision grades only the final answer, whereas process supervision rewards intermediate "
                        "steps. On multi-step proofs, process feedback prevents models from arriving at the right number "
                        "through flawed reasoning that breaks out-of-distribution.",
                    ],
                ],
            ),
        ],
    )

    # 2. Cryptic filename: sys_notes_final.pdf
    _build_structured_book(
        target_dir / "sys_notes_final.pdf",
        style="forest_swiss",
        title="Designing Predictable Systems",
        subtitle="Queues, Tail Latency, Idempotency & Backpressure",
        author="Systems Craft Press",
        blank_meta=True,
        chapters=[
            (
                "1. The Tail at Scale & Hedged Requests",
                [
                    [
                        "Average latency lies. If a single microservice has a 1% chance of a 500ms garbage-collection pause "
                        "and a user request fans out across 50 backend shards, the probability that at least one shard hits "
                        "a slow tail is 1 - 0.99^50 = 39.5%.",
                        "Jeff Dean and Luiz Barroso showed that hedged requests dramatically compress p99 latency: wait "
                        "until the 95th-percentile time elapses, then fire a duplicate read to a second replica and cancel "
                        "whichever finishes second. Overhead is under 5% extra load, yet p99.9 drops by an order of magnitude.",
                    ],
                    [
                        "Crucially, hedged requests are safe ONLY for idempotent reads. Blind retries without jitter or "
                        "retry budgets turn a minor slowdown into a cascading retry storm that takes down the whole cluster.",
                    ],
                ],
            ),
            (
                "2. Little's Law & Explicit Backpressure",
                [
                    [
                        "Unbounded queues do not absorb traffic spikes; they hide latency until every request times out "
                        "simultaneously. By Little's Law (L = lambda * W), letting queue depth L grow without bound "
                        "directly inflates wait time W for every caller behind the pileup.",
                        "Healthy systems apply explicit backpressure: bound every queue, fail fast with HTTP 429 or 503 "
                        "before memory exhausts, and shed low-priority background work first so interactive requests stay crisp.",
                    ],
                    [
                        "When designing rate-limited API pipelines (such as batching 10 items into 1 structured call instead "
                        "of firing 100 concurrent single calls), reducing request cardinality often beats adding retries.",
                    ],
                ],
            ),
        ],
    )

    # 3. Meditations (NO embedded TOC)
    _build_structured_book(
        target_dir / "meditations_clean.pdf",
        style="penguin_classic",
        title="Meditations",
        subtitle="Selected Books on Attention, Craft & Finishing Hard Things",
        author="Marcus Aurelius",
        embed_toc=False,
        chapters=[
            (
                "Book II - On Waking Up & Avoiding Distraction",
                [
                    [
                        "Begin the morning by saying to thyself: I shall meet with the busybody, the ungrateful, arrogant, "
                        "deceitful, envious, unsocial. None of these can injure my judgment unless I consent to be rattled.",
                        "Perform every action as though it were the last of your life - free from carelessness, theatrical "
                        "self-pity, and scattered half-measures. Few things are needed for a steady life, if you stop "
                        "chasing twenty side-quests before finishing the one right in front of you.",
                    ],
                    [
                        "Remember how long you have been putting off these things, and how often you received an opportunity "
                        "from the gods and did not use it. There is a limit of time assigned to you, and if you do not use "
                        "it to clear away the clouds from your mind, it will be gone.",
                    ],
                ],
            ),
            (
                "Book IV - The Inner Citadel & Eliminating Non-Essentials",
                [
                    [
                        "If you seek tranquility, do less - or more accurately, do what is essential. Most of what we say "
                        "and do is unnecessary. Removing it gives you double satisfaction: more time and a calmer head.",
                        "Ask yourself at every turn: Is this one of the unnecessary things? Cut not only unnecessary actions, "
                        "but unnecessary assumptions - and useless features will never follow.",
                    ],
                    [
                        "The impediment to action advances action. What stands in the way becomes the way. Every failed "
                        "prototype reveals a constraint that turns a vague wish into a real instrument.",
                    ],
                ],
            ),
        ],
    )

    # 4. Short Stories in German
    _build_structured_book(
        target_dir / "german_short_stories_a2.pdf",
        style="suhrkamp_ochre",
        title="Kurze Geschichten für den Abend",
        subtitle="Graded German Stories (A2-B1) for Quiet Evenings",
        author="Leseclub Editions",
        chapters=[
            (
                "1. Der vergessene Regenschirm im Zug",
                [
                    [
                        "Es regnete den ganzen Dienstag in München. Lukas rannte zum Bahnsteig sieben, weil der Regionalzug "
                        "nach Augsburg schon die Türen schließen wollte. In letzter Sekunde sprang er hinein und setzte sich "
                        "ans Fenster.",
                        "Erst am Hauptbahnhof bemerkte er zwei Dinge: Sein blauer Regenschirm stand noch im Café am "
                        "Marienplatz, und auf dem Sitz gegenüber lag ein kleines gelbes Notizbuch mit handgeschriebenen Skizzen.",
                    ],
                    [
                        "Auf der ersten Seite stand nur eine Telefonnummer und ein Satz: 'Wer dieses Buch findet, bekommt "
                        "den besten Kaffee der Stadt.' Lukas lächelte - der nasse Heimweg schien plötzlich halb so schlimm.",
                    ],
                ],
            ),
            (
                "2. Kaffee um sechs Uhr morgens",
                [
                    [
                        "Die Bäckerei an der Ecke öffnet jeden Morgen um halb sechs. Frau Weber kennt die Namen von fast "
                        "allen Kunden, obwohl viele vor dem ersten Espresso kaum ein ganzes Wort sprechen können.",
                        "Heute kam ein neuer Gast herein, ein Student aus Pune, der erst seit drei Tagen in Berlin wohnte. "
                        "Er bestellte zögernd: 'Einmal Filterkaffee und ein... Laugenbrötchen, bitte.' Frau Weber nickte warm: "
                        "'Perfekt ausgesprochen. Willkommen im Kiez.'",
                    ],
                ],
            ),
        ],
    )

    # 5. The Art of Shipping Small
    _build_structured_book(
        target_dir / "finishing_hard_projects.pdf",
        style="vermilion_inset",
        title="The Art of Shipping Small",
        subtitle="Why Side Projects Stall at 70% - and How Tight Loops Win",
        author="K. Narayanan",
        chapters=[
            (
                "1. Why Projects Die at 70%",
                [
                    [
                        "The first 70% of a creative project runs on novelty: fresh architecture, blank canvases, and "
                        "exciting abstractions. The last 30% is edge cases, ugly inputs, and proving the thing works "
                        "for someone who did not build it.",
                        "Builders abandon projects at 70% because they silently expand scope every time the core loop "
                        "gets uncomfortable. Adding a plugin system feels productive precisely because it delays facing "
                        "whether the single core action is genuinely useful.",
                    ],
                    [
                        "The antidote is a brutal cut-list written before day one: name the one moment a stranger remembers "
                        "thirty seconds after trying the tool, and treat every other idea as a distraction until that moment sings.",
                    ],
                ],
            ),
            (
                "2. Kill Tests Beat Optimism",
                [
                    [
                        "Most wasted weekends come from building UI before testing the hardest underlying assumption. "
                        "A fifteen-minute throwaway script run against real messy inputs exposes more truth than three "
                        "hours of clean mockups.",
                        "When a kill test fails, celebrate - you just bought back seventy-two hours. When it passes on "
                        "ugly real data, you build with calm conviction instead of hope.",
                    ],
                ],
            ),
        ],
    )

    # 6. Genuine 0-text scanned book
    _build_scanned_image_book(target_dir / "CamScanner_04_focus_essays.pdf")

    # 7. Exact duplicate
    (target_dir / "sys_notes_final (1).pdf").write_bytes((target_dir / "sys_notes_final.pdf").read_bytes())

    # 8-10. Non-book decoys
    _build_decoy_pdf(
        target_dir / "Seating_Plan_CS201_Midsem.pdf",
        "UNIVERSITY EXAMINATION SEATING PLAN - CS201 / CS304",
        [
            "Room LH-10{p} | Roll 23BCS001 - 23BCS045 | Row A Seat 1..15 | Invigilator: Prof. R. Sharma",
            "Room LH-10{p} | Roll 23BCS046 - 23BCS090 | Row B Seat 16..30 | Invigilator: Dr. S. Verma",
            "Room LH-20{p} | Roll 23BCS091 - 23BCS135 | Row C Seat 31..45 | Reporting Time: 09:00 AM",
            "Note: Bring University ID Card. Programmable calculators and mobile phones prohibited.",
        ] * 5,
        pages=18,
    )
    _build_decoy_pdf(
        target_dir / "BTech_CSE_Syllabus_2026.pdf",
        "DEPARTMENT OF COMPUTER SCIENCE - SEMESTER SYLLABUS & CREDIT STRUCTURE",
        [
            "Course Code: CS30{p} | Credits: 4 (L-T-P: 3-1-0) | Max Marks: 100 (MSE 30 + ESE 50 + Lab 20)",
            "Unit I: Asymptotic notation, recurrences, Master Theorem, divide and conquer algorithms.",
            "Unit II: Dynamic programming, greedy algorithms, amortized analysis, graph traversals.",
            "Course Outcomes: CO1 Apply recurrence relations; CO2 Analyze graph algorithms; CO3 Design DP.",
        ] * 5,
        pages=20,
    )
    _build_decoy_pdf(
        target_dir / "ml_workshop_slides_v4.pdf",
        "WORKSHOP SLIDES - INTRO TO DEPLOYMENT",
        [
            "SLIDE {p}",
            "- Containerize with Docker",
            "- Set environment variables",
            "- Monitor p95 latency",
        ],
        pages=24,
        meta_title="ml_workshop_slides_v4.key",
    )

    marker.write_text("ok\n", encoding="utf-8")
    return target_dir


if __name__ == "__main__":
    p = ensure_demo_library()
    print(f"Demo library ready at {p} ({len(list(p.glob('*.pdf')))} PDFs)")
