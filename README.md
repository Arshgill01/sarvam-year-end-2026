# Does the ticket survive translation?

A small experiment for the [Sarvam Year-End Hackathon](https://www.sarvam.ai/year-end-hackathon). Translate a fictional bus announcement into Hindi, then check whether the two numbers survive in the same order. A seat change matters even if a sentence sounds fluent.

```text
Bus 42, seat 13.  →  बस 42, सीट 13.
```

This was the result of one live [Sarvam Translate](https://docs.sarvam.ai/api-reference/text/translate-text) request on Dec 25, 2026 using `sarvam-translate:v1`.

## Run locally

Use Python 3.12 or later. No packages required.

```sh
python3 -m unittest -v
python3 check.py
```

The default uses an offline example with Devanagari digits. For one real request, supply `SARVAM_API_KEY` through your environment and run `python3 check.py --live`. This consumes API credits. If a macOS Python installation lacks a CA bundle, use `SSL_CERT_FILE=/etc/ssl/cert.pem python3 check.py --live` with the system trust bundle.

The check flags missing, reordered or changed numbers for manual review. Numbers spelled out in words also need review. Passing only confirms that the digits and expected script are present. It cannot tell whether the seat and bus labels were swapped.
