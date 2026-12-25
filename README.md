# Earcheck

Can a passenger choose the right ticket after hearing a bus announcement?

Open [index.html](index.html) in a browser. No server or account required.

1. Prepare two short recordings with permission to use them. Keep the voice and wording identical except for one contrasting detail, such as “Bus forty-two, seat thirteen” versus “Bus forty-two, seat thirty.”
2. Load each clip under its intended option (or open **Customize ticket labels or load pair.json** to test another route, label or `pair.json` manifest). Switch to listener view before handing over the device.
3. The listener plays a random announcement without seeing the transcript or voice source, then picks a ticket or **Record as unsure — couldn’t tell**. Ticket order is randomized independently.
4. On reveal, compare both clips side by side (**Hear seat 13** / **Hear seat 30**) to isolate why a pair was confused. **Next listener** starts a fresh blind trial while keeping the session tally (matched, confused, unsure) hidden until the next reveal. **Copy report** exports a sanitized text summary without file names or personal data. **Change clips (reset tally)** clears the session.

Audio stays in the browser (`Content-Security-Policy: default-src 'none'; media-src blob:`). Recording labels are supplied by the operator. No recordings are included and no speech-quality finding is claimed.

## Prepare and check minimal pairs (`pair.py`)

Verify that two announcement scripts differ in only one word or number and that two 16-bit PCM WAV recordings share equal loudness so volume cannot hint at the answer:

```sh
python3 -m unittest -v
python3 pair.py
python3 pair.py --check clip-13.wav clip-30.wav --text-a "बस 42, seat 13 पर आइए।" --text-b "बस 42, seat 30 पर आइए।"
```

The default run uses a non-speech tone fixture offline and spends nothing. With `SARVAM_API_KEY` set and explicit approval to spend API credits, `python3 pair.py --live --out trial-pair` synthesizes both lines with Sarvam Bulbul (`bulbul:v4-flash` by default, or another authorized `--tts-model`), matches RMS loudness, transcribes each clip with Saaras (`saaras:v4` in `codemix` mode) as a separate machine witness, and writes `a.wav`, `b.wav` and `pair.json` for `index.html`. Machine witness results are kept separate from human picks; live speech results are not claimed here.

## Does the ticket survive translation? (`check.py`)

A small experiment for the [Sarvam Year-End Hackathon](https://www.sarvam.ai/year-end-hackathon). Translate a fictional bus announcement into Hindi, then check whether the two numbers survive in the same order. A seat change matters even if a sentence sounds fluent.

```text
Bus 42, seat 13.  →  बस 42, सीट 13.
```

This was the result of one live [Sarvam Translate](https://docs.sarvam.ai/api-reference/text/translate-text) request on Dec 25, 2026 using `sarvam-translate:v1`.

```sh
python3 check.py
```

The default uses an offline example with Devanagari digits. For one real request, supply `SARVAM_API_KEY` through your environment and run `python3 check.py --live` (consumes API credits; on macOS Python without a bundled CA store, prefix `SSL_CERT_FILE=/etc/ssl/cert.pem`). Passing confirms only that the digits and expected script survived in order, not whether labels were swapped.

## Optional browser check

With Python Playwright and Chrome already installed, run `python3 check_listener.py`. It creates temporary silent WAV files and checks playback controls, the blind choice, side-by-side clip comparison, multi-listener tally persistence, sanitized report copy, `pair.json` customization, invalid files, keyboard use, viewport overflow and absence of HTTP requests. The page itself needs neither Python nor Playwright.
