"""Check whether a translated bus ticket keeps its two identifying numbers."""
import argparse
import json
import os
import re
import sys
import unicodedata
from urllib import request, error

MESSAGE = "Bus 42, seat 13."
PAYLOAD = {"input": MESSAGE, "source_language_code": "en-IN",
           "target_language_code": "hi-IN", "model": "sarvam-translate:v1"}


def numbers(text):
    return [int(n) for n in re.findall(r"\d+", text)]


def inspect(text):
    if not isinstance(text, str) or not text.strip():
        raise ValueError("No translated text in response")
    if not any("DEVANAGARI LETTER" in unicodedata.name(ch, "") for ch in text):
        raise ValueError("Check manually. No Devanagari letters found.")
    if numbers(text) != numbers(MESSAGE):
        raise ValueError("Check manually. The original numbers changed order, vanished or were spelled out.")


class NoRedirect(request.HTTPRedirectHandler):
    def redirect_request(self, *args):
        return None


def translate(key):
    if not key:
        raise ValueError("Set SARVAM_API_KEY for the live check")
    req = request.Request("https://api.sarvam.ai/translate",
                          data=json.dumps(PAYLOAD).encode(),
                          headers={"api-subscription-key": key, "Content-Type": "application/json",
                                   "Accept": "application/json", "User-Agent": "TicketCheck/1.0"})
    with request.build_opener(NoRedirect).open(req, timeout=15) as response:
        data = json.load(response)
    if not isinstance(data, dict):
        raise ValueError("Unexpected response shape")
    return data.get("translated_text")


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--live", action="store_true", help="Make one Sarvam request using API credits")
    live = cli.parse_args().live
    try:
        text = translate(os.getenv("SARVAM_API_KEY")) if live else "बस ४२, सीट १३।"
        inspect(text)
        print("Live" if live else "Offline fixture", "·", MESSAGE, "→", text, "· digits preserved")
    except error.HTTPError as exc:
        sys.exit(f"Sarvam HTTP {exc.code}")
    except OSError:
        sys.exit("Network request failed. Check connectivity and TLS certificates.")
    except ValueError as exc:
        sys.exit(str(exc))
