import io
import json
import unittest
from unittest.mock import patch

import check


class Ticket(unittest.TestCase):
    def test_digit_scripts(self):
        for text in ["बस ४२, सीट १३।", "बस 42, सीट 13।"]:
            check.inspect(text)

    def test_manual_review(self):
        for text in ["बस 13, सीट 42", "बस 42", "बस 42 सीट 30", "Bus 42, seat 13", "", None]:
            with self.subTest(text=text), self.assertRaises(ValueError):
                check.inspect(text)

    @patch("check.request.build_opener")
    def test_request(self, opener):
        client = opener.return_value
        client.open.return_value = io.BytesIO(json.dumps({"translated_text": "बस 42, सीट 13"}).encode())
        check.inspect(check.translate("fixture"))
        req = client.open.call_args.args[0]
        self.assertEqual(req.full_url, "https://api.sarvam.ai/translate")
        self.assertEqual(req.get_method(), "POST")
        self.assertEqual(req.get_header("Api-subscription-key"), "fixture")
        self.assertEqual(json.loads(req.data)["target_language_code"], "hi-IN")

    def test_no_key(self):
        with self.assertRaises(ValueError):
            check.translate("")
