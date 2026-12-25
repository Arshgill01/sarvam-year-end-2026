"""Prepare and verify minimal-pair announcements for blind Earcheck trials."""
from array import array
import argparse
import base64
import io
import json
import math
import os
from pathlib import Path
import re
import sys
from urllib import error, request
import uuid
import wave

from check import NoRedirect

DEFAULT_A = "बस 42, seat 13 पर आइए।"
DEFAULT_B = "बस 42, seat 30 पर आइए।"


PUNCT = ".,!?;:।\"'()[]{}—–-₹$"


def tokens(text):
    if not isinstance(text, str):
        raise ValueError("Expected announcement text")
    return [w for t in text.split() if (w := t.strip(PUNCT))]


def single_change(text_a, text_b):
    """Require two announcements to differ by exactly one word or number."""
    wa, wb = tokens(text_a), tokens(text_b)
    if len(wa) < 2 or len(wa) != len(wb):
        raise ValueError("Announcements must have the same word count and change one token.")
    diffs = [(a, b) for a, b in zip(wa, wb) if a.casefold() != b.casefold()]
    if len(diffs) != 1:
        raise ValueError("Announcements must differ in exactly one word or number.")
    return diffs[0]


def _read_pcm16(raw):
    with wave.open(io.BytesIO(raw), "rb") as w:
        params = (w.getnchannels(), w.getsampwidth(), w.getframerate())
        if params[1] != 2 or params[0] < 1:
            raise ValueError("Expected 16-bit PCM WAV audio")
        frames = w.readframes(w.getnframes())
    samples = array("h")
    samples.frombytes(frames)
    if sys.byteorder != "little":
        samples.byteswap()
    if not samples:
        raise ValueError("WAV clip contains no audio frames")
    return params, samples


def _write_pcm16(params, samples):
    out = array("h", samples)
    if sys.byteorder != "little":
        out.byteswap()
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(params[0])
        w.setsampwidth(params[1])
        w.setframerate(params[2])
        w.writeframes(out.tobytes())
    return buf.getvalue()


def rms_dbfs(raw):
    _, samples = _read_pcm16(raw)
    mean_sq = sum(s * s for s in samples) / len(samples)
    if mean_sq <= 0:
        raise ValueError("Clip is completely silent; speech trials need audible audio.")
    return 20.0 * math.log10(math.sqrt(mean_sq) / 32768.0)


def check_levels(wav_a, wav_b, max_db=1.5):
    pa, sa = _read_pcm16(wav_a)
    pb, sb = _read_pcm16(wav_b)
    if pa != pb:
        raise ValueError("Pair WAV formats (channels or sample rate) do not match.")
    db_a, db_b = rms_dbfs(wav_a), rms_dbfs(wav_b)
    if abs(db_a - db_b) > max_db:
        raise ValueError(f"Loudness differs by {abs(db_a - db_b):.1f} dB; match levels so volume is not a hint.")
    dur_a = len(sa) / (pa[0] * pa[2])
    dur_b = len(sb) / (pb[0] * pb[2])
    return {"dbfs_a": round(db_a, 2), "dbfs_b": round(db_b, 2),
            "seconds_a": round(dur_a, 2), "seconds_b": round(dur_b, 2)}


def match_levels(wav_a, wav_b, target_dbfs=-20.0):
    out = []
    for raw in (wav_a, wav_b):
        params, samples = _read_pcm16(raw)
        current = rms_dbfs(raw)
        gain = 10.0 ** ((target_dbfs - current) / 20.0)
        peak = max(abs(s) for s in samples)
        if peak * gain > 32767:
            gain = 32767 / peak
        scaled = array("h", (max(-32768, min(32767, round(s * gain))) for s in samples))
        out.append(_write_pcm16(params, scaled))
    return out[0], out[1]


def synthesize(text, key, lang="hi-IN", model="bulbul:v4-flash", speaker=None):
    if not key:
        raise ValueError("Set SARVAM_API_KEY for live synthesis")
    payload = {"text": text, "target_language_code": lang, "model": model}
    if speaker:
        payload["speaker"] = speaker
    req = request.Request(
        "https://api.sarvam.ai/text-to-speech",
        data=json.dumps(payload).encode(),
        headers={"api-subscription-key": key, "Content-Type": "application/json",
                 "Accept": "application/json", "User-Agent": "Earcheck/1.0"},
    )
    with request.build_opener(NoRedirect).open(req, timeout=20) as resp:
        data = json.load(resp)
    audios = data.get("audios") if isinstance(data, dict) else None
    if not isinstance(audios, list) or not audios or not isinstance(audios[0], str):
        raise ValueError("No audio returned by Sarvam TTS")
    return base64.b64decode(audios[0], validate=True)


def witness(wav_bytes, key, lang="hi-IN", model="saaras:v4", mode="codemix"):
    """Transcribe a clip with Saaras as a separate machine witness (never a substitute for human picks)."""
    if not key:
        raise ValueError("Set SARVAM_API_KEY for live Saaras witness")
    boundary = "earcheck-" + uuid.uuid4().hex
    parts = []
    for name, value in (("model", model), ("language_code", lang), ("mode", mode)):
        parts.append(
            f"--{boundary}\r\nContent-Disposition: form-data; name=\"{name}\"\r\n\r\n{value}\r\n".encode()
        )
    parts.append(
        (f"--{boundary}\r\nContent-Disposition: form-data; name=\"file\"; filename=\"clip.wav\"\r\n"
         "Content-Type: audio/wav\r\n\r\n").encode() + wav_bytes + b"\r\n"
    )
    parts.append(f"--{boundary}--\r\n".encode())
    req = request.Request(
        "https://api.sarvam.ai/speech-to-text",
        data=b"".join(parts),
        headers={"api-subscription-key": key,
                 "Content-Type": f"multipart/form-data; boundary={boundary}",
                 "Accept": "application/json", "User-Agent": "Earcheck/1.0"},
    )
    with request.build_opener(NoRedirect).open(req, timeout=20) as resp:
        data = json.load(resp)
    text = data.get("transcript") if isinstance(data, dict) else None
    if not isinstance(text, str) or not text.strip():
        raise ValueError("No transcript returned by Saaras witness")
    return text.strip()


def witness_verdict(transcript_a, transcript_b, opt_a, opt_b):
    ta = {w.casefold() for w in tokens(transcript_a)}
    tb = {w.casefold() for w in tokens(transcript_b)}
    a_ok = opt_a.casefold() in ta and opt_b.casefold() not in ta
    b_ok = opt_b.casefold() in tb and opt_a.casefold() not in tb
    return {
        "transcript_a": transcript_a,
        "transcript_b": transcript_b,
        "separated": bool(a_ok and b_ok),
        "note": "Machine ASR witness only; human listening trials remain separate.",
    }


def _tone_fixture(freq, gain=0.22, seconds=0.35, rate=8000):
    count = int(seconds * rate)
    samples = array("h", (round(32767 * gain * math.sin(2 * math.pi * freq * i / rate)) for i in range(count)))
    return _write_pcm16((1, 2, rate), samples)


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--text-a", default=DEFAULT_A)
    cli.add_argument("--text-b", default=DEFAULT_B)
    cli.add_argument("--context", default="Bus 42")
    cli.add_argument("--unit", default="Seat")
    cli.add_argument("--lang", default="hi-IN")
    cli.add_argument("--tts-model", default="bulbul:v4-flash")
    cli.add_argument("--speaker", default=None)
    cli.add_argument("--stt-model", default="saaras:v4")
    cli.add_argument("--check", nargs=2, metavar=("WAV_A", "WAV_B"),
                     help="Verify two existing local WAV files without API calls")
    cli.add_argument("--out", type=Path, help="Directory for pair.json and matched WAV clips")
    cli.add_argument("--live", action="store_true", help="Synthesize and witness via Sarvam APIs (spends credits)")
    args = cli.parse_args()
    try:
        opt_a, opt_b = single_change(args.text_a, args.text_b)
        if args.check:
            wav_a, wav_b = Path(args.check[0]).read_bytes(), Path(args.check[1]).read_bytes()
            stats = check_levels(wav_a, wav_b)
            print(f"Local pair · {opt_a} vs {opt_b} · {stats['dbfs_a']} / {stats['dbfs_b']} dBFS · level check passed")
            sys.exit(0)
        if args.live:
            key = os.getenv("SARVAM_API_KEY")
            raw_a = synthesize(args.text_a, key, lang=args.lang, model=args.tts_model, speaker=args.speaker)
            raw_b = synthesize(args.text_b, key, lang=args.lang, model=args.tts_model, speaker=args.speaker)
            wav_a, wav_b = match_levels(raw_a, raw_b)
            stats = check_levels(wav_a, wav_b)
            asr_a = witness(wav_a, key, lang=args.lang, model=args.stt_model)
            asr_b = witness(wav_b, key, lang=args.lang, model=args.stt_model)
            verdict = witness_verdict(asr_a, asr_b, opt_a, opt_b)
            source = args.tts_model + (f" ({args.speaker})" if args.speaker else "")
        else:
            wav_a, wav_b = match_levels(_tone_fixture(440, 0.14), _tone_fixture(520, 0.28))
            stats = check_levels(wav_a, wav_b)
            verdict = witness_verdict(args.text_a, args.text_b, opt_a, opt_b)
            source = "offline-tone-fixture (non-speech)"
        if args.out:
            args.out.mkdir(parents=True, exist_ok=True)
            (args.out / "a.wav").write_bytes(wav_a)
            (args.out / "b.wav").write_bytes(wav_b)
            manifest = {
                "context": args.context,
                "unit": args.unit,
                "options": [opt_a, opt_b],
                "phrases": {opt_a: args.text_a, opt_b: args.text_b},
                "language_code": args.lang,
                "source": source,
                "levels": stats,
                "machine_witness": verdict,
            }
            (args.out / "pair.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=2) + "\n")
        mode_label = "Live" if args.live else "Offline fixture"
        print(f"{mode_label} · {opt_a} vs {opt_b} · {stats['dbfs_a']}/{stats['dbfs_b']} dBFS · witness separated={verdict['separated']}")
    except error.HTTPError as exc:
        sys.exit(f"Sarvam HTTP {exc.code}")
    except OSError:
        sys.exit("Audio or network operation failed. Check paths, connectivity and TLS certificates.")
    except ValueError as exc:
        sys.exit(str(exc))
