import tempfile
from pathlib import Path
import unittest

import gauntlet
import pair


class GauntletTests(unittest.TestCase):
    def test_all_six_pairs_are_strict_single_token_minimal_pairs(self):
        self.assertEqual(len(gauntlet.PAIRS), 6)
        for spec in gauntlet.PAIRS:
            with self.subTest(pair_id=spec["id"]):
                a, b = pair.single_change(spec["text_a"], spec["text_b"])
                self.assertNotEqual(a.casefold(), b.casefold())

    def test_phone_channel_resamples_to_8khz_and_matches_levels(self):
        studio = pair._tone_fixture(900, gain=0.25, seconds=0.4, rate=22050)
        degraded = gauntlet.simulate_phone_channel(studio)
        params, _ = pair._read_pcm16(degraded)
        self.assertEqual(params, (1, 2, 8000))
        self.assertLess(pair.rms_dbfs(degraded), 0.0)

    def test_alias_matching_handles_digits_and_words(self):
        upi = next(p for p in gauntlet.PAIRS if p["id"] == "upi-1900-2900")
        verdict = gauntlet.evaluate_witness("आपका भुगतान 1900 रुपये प्राप्त हुआ", "आपका भुगतान उनतीस सौ रुपये प्राप्त हुआ", upi)
        self.assertTrue(verdict["separated"])
        swapped = gauntlet.evaluate_witness("आपका भुगतान 2900 रुपये प्राप्त हुआ", "आपका भुगतान 2900 रुपये प्राप्त हुआ", upi)
        self.assertFalse(swapped["separated"])

    def test_offline_suite_writes_manifests_and_blind_trials(self):
        with tempfile.TemporaryDirectory() as d:
            summary = gauntlet.run_suite(d, live=False)
            self.assertEqual(len(summary["pairs"]), 6)
            self.assertTrue((Path(d) / "summary.json").is_file())
            self.assertTrue((Path(d) / "blind_key.json").is_file())
            self.assertEqual(len(list((Path(d) / "blind").glob("*-phone.wav"))), 6)
            self.assertTrue((Path(d) / "seat-13-30" / "phone" / "pair.json").is_file())
