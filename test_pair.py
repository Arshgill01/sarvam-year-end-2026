import base64
import io
import json
import unittest
from unittest.mock import patch

import pair


class MinimalPairTests(unittest.TestCase):
    def test_single_change(self):
        self.assertEqual(pair.single_change("Bus 42, seat 13.", "Bus 42, seat 30."), ("13", "30"))
        self.assertEqual(pair.single_change(pair.DEFAULT_A, pair.DEFAULT_B), ("13", "30"))
        for a, b in [
            ("Bus 42, seat 13.", "Bus 42, seat 13."),
            ("Bus 42, seat 13.", "Coach 42, seat 30."),
            ("Seat 13", "Bus 42 seat 30"),
        ]:
            with self.subTest(a=a, b=b), self.assertRaises(ValueError):
                pair.single_change(a, b)

    def test_level_matching_and_silence_guard(self):
        quiet = pair._tone_fixture(440, gain=0.06)
        loud = pair._tone_fixture(520, gain=0.45)
        with self.assertRaises(ValueError):
            pair.check_levels(quiet, loud)
        matched_a, matched_b = pair.match_levels(quiet, loud)
        stats = pair.check_levels(matched_a, matched_b)
        self.assertAlmostEqual(stats["dbfs_a"], stats["dbfs_b"], delta=0.3)
        silent = pair._write_pcm16((1, 2, 8000), [0] * 400)
        with self.assertRaises(ValueError):
            pair.rms_dbfs(silent)

    @patch("pair.request.build_opener")
    def test_synthesize_request(self, opener):
        wav = pair._tone_fixture(440, gain=0.2)
        payload = {"request_id": "req_1", "audios": [base64.b64encode(wav).decode()]}
        client = opener.return_value
        client.open.return_value = io.BytesIO(json.dumps(payload).encode())
        out = pair.synthesize(pair.DEFAULT_A, "fixture-key", lang="hi-IN", model="bulbul:v4-flash", speaker="shubh")
        self.assertEqual(out, wav)
        req = client.open.call_args.args[0]
        self.assertEqual(req.full_url, "https://api.sarvam.ai/text-to-speech")
        self.assertEqual(req.get_header("Api-subscription-key"), "fixture-key")
        sent = json.loads(req.data)
        self.assertEqual(sent["target_language_code"], "hi-IN")
        self.assertEqual(sent["model"], "bulbul:v4-flash")
        self.assertEqual(sent["speaker"], "shubh")

    @patch("pair.request.build_opener")
    def test_witness_request_and_verdict(self, opener):
        wav = pair._tone_fixture(440, gain=0.2)
        client = opener.return_value
        client.open.return_value = io.BytesIO(json.dumps({"transcript": "बस 42 seat 13 पर आइए"}).encode())
        transcript = pair.witness(wav, "fixture-key", lang="hi-IN", model="saaras:v4", mode="codemix")
        req = client.open.call_args.args[0]
        self.assertEqual(req.full_url, "https://api.sarvam.ai/speech-to-text")
        self.assertIn("multipart/form-data; boundary=earcheck-", req.get_header("Content-type"))
        self.assertIn(b'name="mode"\r\n\r\ncodemix', req.data)
        verdict = pair.witness_verdict(transcript, "बस 42 seat 30 पर आइए", "13", "30")
        self.assertTrue(verdict["separated"])
        confused = pair.witness_verdict("बस 42 seat 30 पर आइए", "बस 42 seat 30 पर आइए", "13", "30")
        self.assertFalse(confused["separated"])

    def test_live_calls_require_key(self):
        with self.assertRaises(ValueError):
            pair.synthesize("Bus 42, seat 13.", "")
        with self.assertRaises(ValueError):
            pair.witness(b"RIFF", "")
