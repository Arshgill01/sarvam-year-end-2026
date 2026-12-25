# Earcheck

Can a passenger choose the right ticket after hearing a bus announcement?

Open [index.html](index.html) in a browser. No server or account required.

1. Prepare two short recordings with permission to use them. Keep the voice and wording identical except for “Bus forty-two, seat thirteen” versus “Bus forty-two, seat thirty.”
2. Load each clip under the intended seat. Switch to listener view before handing over the device.
3. The listener plays a random announcement, then picks a ticket or “I’m not sure.” The ticket order is randomized independently. After the choice, compare the intended seat with the response and replay if needed.

Audio stays in the browser. Results disappear on the next trial. The recording labels are supplied by the operator. No recordings are included and no speech-quality finding is claimed. The listening trial accepts local files independently of the translation check below.

## Does the ticket survive translation?

A small experiment for the [Sarvam Year-End Hackathon](https://www.sarvam.ai/year-end-hackathon). Translate a fictional bus announcement into Hindi, then check whether the two numbers survive in the same order. A seat change matters even if a sentence sounds fluent.

```text
Bus 42, seat 13.  →  बस 42, सीट 13.
```

This was the result of one live [Sarvam Translate](https://docs.sarvam.ai/api-reference/text/translate-text) request on Dec 25, 2026 using `sarvam-translate:v1`.

### Run the translation check

Use Python 3.12 or later. No packages required.

```sh
python3 -m unittest -v
python3 check.py
```

The default uses an offline example with Devanagari digits. For one real request, supply `SARVAM_API_KEY` through your environment and run `python3 check.py --live`. This consumes API credits. If a macOS Python installation lacks a CA bundle, use `SSL_CERT_FILE=/etc/ssl/cert.pem python3 check.py --live` with the system trust bundle.

The check flags missing, reordered or changed numbers for manual review. Numbers spelled out in words also need review. Passing only confirms that the digits and expected script are present. It cannot tell whether the seat and bus labels were swapped.

## Optional browser check

With Python Playwright and Chrome already installed, run `python3 check_listener.py`. It creates temporary silent WAV files and checks playback controls, the blind choice, replay, uncertainty, invalid files, keyboard use, viewport overflow and absence of HTTP requests. The page itself needs neither Python nor Playwright.
