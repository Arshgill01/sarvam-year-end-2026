"""Run the 6-pair Indian acoustic-trap kill test (clean studio vs. 8 kHz phone + ambient noise)."""
from array import array
import argparse
import json
import math
import os
from pathlib import Path
import random
import re
import sys
from urllib import error

import pair

PAIRS = [
    {
        "id": "seat-13-30",
        "lang": "hi-IN",
        "context": "Bus 42",
        "unit": "Seat",
        "text_a": "बस 42, seat 13 पर आइए।",
        "text_b": "बस 42, seat 30 पर आइए।",
        "aliases_a": ["13", "१३", "तेरह", "thirteen"],
        "aliases_b": ["30", "३०", "तीस", "thirty"],
    },
    {
        "id": "upi-1900-2900",
        "lang": "hi-IN",
        "context": "UPI Soundbox",
        "unit": "Rupees",
        "text_a": "आपका भुगतान उन्नीस सौ रुपये प्राप्त हुआ।",
        "text_b": "आपका भुगतान उनतीस सौ रुपये प्राप्त हुआ।",
        "aliases_a": ["उन्नीस", "19", "1900", "१९", "१९००", "nineteen"],
        "aliases_b": ["उनतीस", "29", "2900", "२९", "२९००", "twenty-nine", "twentynine"],
    },
    {
        "id": "counter-15-50",
        "lang": "hi-IN",
        "context": "Counter 3",
        "unit": "Rupees",
        "text_a": "कृपया काउंटर पर पंद्रह रुपये जमा करें।",
        "text_b": "कृपया काउंटर पर पचास रुपये जमा करें।",
        "aliases_a": ["पंद्रह", "पन्द्रह", "15", "१५", "fifteen"],
        "aliases_b": ["पचास", "50", "५०", "fifty"],
    },
    {
        "id": "token-49-79",
        "lang": "hi-IN",
        "context": "Clinic Queue",
        "unit": "Token",
        "text_a": "टोकन नंबर उनचास काउंटर तीन पर आएं।",
        "text_b": "टोकन नंबर उनासी काउंटर तीन पर आएं।",
        "aliases_a": ["उनचास", "49", "४९", "forty-nine", "fortynine"],
        "aliases_b": ["उनासी", "वासी", "79", "७९", "seventy-nine", "seventynine"],
    },
    {
        "id": "coach-b2-d2",
        "lang": "en-IN",
        "context": "Train 12002",
        "unit": "Coach",
        "text_a": "Train 12002, coach B2 is at platform 4.",
        "text_b": "Train 12002, coach D2 is at platform 4.",
        "aliases_a": ["b2", "b-2", "b 2", "b two", "bee 2", "bee two", "बी2", "बी 2"],
        "aliases_b": ["d2", "d-2", "d 2", "d two", "dee 2", "dee two", "डी2", "डी 2"],
    },
    {
        "id": "code-m8-n8",
        "lang": "en-IN",
        "context": "Verification IVR",
        "unit": "Code",
        "text_a": "Your verification code starts with M8 today.",
        "text_b": "Your verification code starts with N8 today.",
        "aliases_a": ["m8", "m-8", "m 8", "m eight", "em 8", "em eight", "एम8", "एम 8"],
        "aliases_b": ["n8", "n-8", "n 8", "n eight", "en 8", "en eight", "एन8", "एन 8"],
    },
]


def _mulaw_quantize(x, mu=255.0):
    """Simulate 8-bit ITU-T G.711 mu-law companding quantization on normalized [-1, 1] audio."""
    x = max(-1.0, min(1.0, x))
    sign = -1.0 if x < 0 else 1.0
    comp = math.log1p(mu * abs(x)) / math.log1p(mu)
    step = round(comp * 127.0) / 127.0
    return sign * ((1.0 + mu) ** step - 1.0) / mu


def simulate_phone_channel(wav_bytes, snr_db=13.0, seed=42):
    """Convert studio PCM16 WAV into 8 kHz PSTN phone band (300-3400 Hz) + mu-law + ambient rumble."""
    (channels, _, src_rate), raw_samples = pair._read_pcm16(wav_bytes)
    if channels > 1:
        mono = [
            sum(raw_samples[i + c] for c in range(channels)) / (channels * 32768.0)
            for i in range(0, len(raw_samples), channels)
        ]
    else:
        mono = [s / 32768.0 for s in raw_samples]

    target_rate = 8000
    out_len = max(1, int(len(mono) * target_rate / src_rate))
    ratio = src_rate / target_rate
    resampled = []
    for i in range(out_len):
        pos = i * ratio
        idx = int(pos)
        frac = pos - idx
        s0 = mono[min(idx, len(mono) - 1)]
        s1 = mono[min(idx + 1, len(mono) - 1)]
        resampled.append(s0 + frac * (s1 - s0))

    # First-order 300 Hz high-pass followed by two-stage 3400 Hz low-pass at 8 kHz
    dt = 1.0 / target_rate
    rc_hp = 1.0 / (2.0 * math.pi * 300.0)
    alpha_hp = rc_hp / (rc_hp + dt)
    hp = []
    prev_x, prev_y = 0.0, 0.0
    for x in resampled:
        y = alpha_hp * (prev_y + x - prev_x)
        hp.append(y)
        prev_x, prev_y = x, y

    rc_lp = 1.0 / (2.0 * math.pi * 3400.0)
    alpha_lp = dt / (rc_lp + dt)
    band = hp
    for _ in range(2):
        lp, prev = [], 0.0
        for x in band:
            prev = prev + alpha_lp * (x - prev)
            lp.append(prev)
        band = lp

    sig_rms = math.sqrt(sum(x * x for x in band) / len(band)) or 1e-4
    rng = random.Random(seed)
    # Shaped low-mid transit/street rumble rather than flat white hiss
    raw_noise, brown = [], 0.0
    for _ in range(len(band)):
        brown = 0.82 * brown + 0.18 * rng.uniform(-1.0, 1.0)
        raw_noise.append(brown)
    n_rms = math.sqrt(sum(n * n for n in raw_noise) / len(raw_noise)) or 1e-4
    target_n_rms = sig_rms / (10.0 ** (snr_db / 20.0))
    scale_n = target_n_rms / n_rms

    pcm = array(
        "h",
        (
            max(-32768, min(32767, round(_mulaw_quantize(x + n * scale_n) * 32767)))
            for x, n in zip(band, raw_noise)
        ),
    )
    return pair._write_pcm16((1, 2, target_rate), pcm)


def alias_match(transcript, aliases):
    words = [w.casefold() for w in pair.tokens(transcript)]
    norm = " ".join(words)
    word_set = set(words)
    for alias in aliases:
        aw = [w.casefold() for w in pair.tokens(alias)]
        if not aw:
            continue
        if len(aw) > 1:
            seq = " ".join(aw)
            if f" {seq} " in f" {norm} ":
                return True
        elif aw[0] in word_set:
            return True
    return False


def evaluate_witness(transcript_a, transcript_b, spec):
    a_has_a = alias_match(transcript_a, spec["aliases_a"])
    a_has_b = alias_match(transcript_a, spec["aliases_b"])
    b_has_b = alias_match(transcript_b, spec["aliases_b"])
    b_has_a = alias_match(transcript_b, spec["aliases_a"])
    return {
        "transcript_a": transcript_a,
        "transcript_b": transcript_b,
        "a_recognized": bool(a_has_a and not a_has_b),
        "b_recognized": bool(b_has_b and not b_has_a),
        "separated": bool(a_has_a and not a_has_b and b_has_b and not b_has_a),
    }


def run_suite(out_dir, live=False, key="", tts_model="bulbul:v4-flash", speaker=None, stt_model="saaras:v4", seed=20261225):
    out_dir = Path(out_dir)
    blind_dir = out_dir / "blind"
    blind_dir.mkdir(parents=True, exist_ok=True)
    rng = random.Random(seed)
    results = []
    blind_key = []

    for idx, spec in enumerate(PAIRS, start=1):
        opt_a, opt_b = pair.single_change(spec["text_a"], spec["text_b"])
        if live:
            raw_a = pair.synthesize(spec["text_a"], key, lang=spec["lang"], model=tts_model, speaker=speaker)
            raw_b = pair.synthesize(spec["text_b"], key, lang=spec["lang"], model=tts_model, speaker=speaker)
        else:
            raw_a = pair._tone_fixture(410 + idx * 25, gain=0.18, rate=16000)
            raw_b = pair._tone_fixture(490 + idx * 25, gain=0.24, rate=16000)

        clean_a, clean_b = pair.match_levels(raw_a, raw_b)
        phone_a, phone_b = pair.match_levels(
            simulate_phone_channel(clean_a, seed=seed + idx * 2),
            simulate_phone_channel(clean_b, seed=seed + idx * 2 + 1),
        )

        if live:
            clean_tr_a = pair.witness(clean_a, key, lang=spec["lang"], model=stt_model, mode="codemix")
            clean_tr_b = pair.witness(clean_b, key, lang=spec["lang"], model=stt_model, mode="codemix")
            phone_tr_a = pair.witness(phone_a, key, lang=spec["lang"], model=stt_model, mode="codemix")
            phone_tr_b = pair.witness(phone_b, key, lang=spec["lang"], model=stt_model, mode="codemix")
            src_tag = tts_model + (f" ({speaker})" if speaker else "")
        else:
            clean_tr_a, clean_tr_b = spec["text_a"], spec["text_b"]
            phone_tr_a, phone_tr_b = spec["text_a"], spec["text_b"]
            src_tag = "offline-tone-fixture"

        clean_eval = evaluate_witness(clean_tr_a, clean_tr_b, spec)
        phone_eval = evaluate_witness(phone_tr_a, phone_tr_b, spec)

        for channel, (wa, wb), verdict in (
            ("clean", (clean_a, clean_b), clean_eval),
            ("phone", (phone_a, phone_b), phone_eval),
        ):
            pdir = out_dir / spec["id"] / channel
            pdir.mkdir(parents=True, exist_ok=True)
            (pdir / "a.wav").write_bytes(wa)
            (pdir / "b.wav").write_bytes(wb)
            manifest = {
                "context": f"{spec['context']} ({channel})",
                "unit": spec["unit"],
                "options": [opt_a, opt_b],
                "phrases": {opt_a: spec["text_a"], opt_b: spec["text_b"]},
                "language_code": spec["lang"],
                "source": f"{src_tag} · {channel}",
                "levels": pair.check_levels(wa, wb),
                "machine_witness": {
                    **verdict,
                    "note": "Machine ASR witness only; human listening trials remain separate.",
                },
            }
            (pdir / "pair.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=2) + "\n")

        pick_b = rng.random() < 0.5
        chosen_opt = opt_b if pick_b else opt_a
        chosen_phone = phone_b if pick_b else phone_a
        chosen_clean = clean_b if pick_b else clean_a
        phone_blind_path = blind_dir / f"trial-{idx:02d}-{spec['id']}-phone.wav"
        clean_blind_path = blind_dir / f"trial-{idx:02d}-{spec['id']}-clean.wav"
        phone_blind_path.write_bytes(chosen_phone)
        clean_blind_path.write_bytes(chosen_clean)
        blind_key.append(
            {
                "trial": idx,
                "id": spec["id"],
                "context": spec["context"],
                "options": [opt_a, opt_b],
                "answer": chosen_opt,
                "phone_clip": str(phone_blind_path),
                "clean_clip": str(clean_blind_path),
            }
        )
        results.append(
            {
                "trial": idx,
                "id": spec["id"],
                "lang": spec["lang"],
                "context": spec["context"],
                "options": [opt_a, opt_b],
                "clean_witness": clean_eval,
                "phone_witness": phone_eval,
            }
        )

    summary = {"mode": "live" if live else "offline", "tts_model": tts_model, "stt_model": stt_model, "pairs": results}
    (out_dir / "summary.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2) + "\n")
    (out_dir / "blind_key.json").write_text(json.dumps(blind_key, ensure_ascii=False, indent=2) + "\n")
    return summary


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--out", type=Path, required=True, help="Output directory for WAV pairs and summary.json")
    cli.add_argument("--tts-model", default="bulbul:v4-flash")
    cli.add_argument("--speaker", default=None)
    cli.add_argument("--stt-model", default="saaras:v4")
    cli.add_argument("--live", action="store_true", help="Call live Sarvam Bulbul TTS and Saaras STT APIs")
    args = cli.parse_args()
    try:
        summary = run_suite(
            args.out,
            live=args.live,
            key=os.getenv("SARVAM_API_KEY", "").strip(),
            tts_model=args.tts_model,
            speaker=args.speaker,
            stt_model=args.stt_model,
        )
        for row in summary["pairs"]:
            c_ok = "PASS" if row["clean_witness"]["separated"] else "CONFUSED"
            p_ok = "PASS" if row["phone_witness"]["separated"] else "CONFUSED"
            opts = " vs ".join(row["options"])
            print(f"{row['trial']}. {row['id']} ({opts}) · Saaras clean={c_ok} | phone={p_ok}")
    except error.HTTPError as exc:
        body = ""
        try:
            body = exc.read().decode("utf-8", "ignore")[:240]
        except Exception:
            pass
        sys.exit(f"Sarvam HTTP {exc.code}: {body}")
    except OSError as exc:
        sys.exit(f"Audio or network operation failed: {exc}")
    except ValueError as exc:
        sys.exit(str(exc))
