"""Fingerprint scheduling and retry tests. No real account or network is used."""

from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from codex_history import accounts, fingerprints, profiles


class FingerprintTests(unittest.TestCase):
    def setUp(self):
        self.temp = Path(tempfile.mkdtemp(prefix="codex-history-fingerprint-"))
        self.addCleanup(lambda: __import__("shutil").rmtree(self.temp, ignore_errors=True))
        home = self.temp / "home"
        home.mkdir()
        self.profile = profiles.Profile("profile", "测试账号", home, "managed")
        self.store = fingerprints.Store(self.temp)

    def test_daily_claim_is_per_home_and_manual_is_independent(self):
        self.assertTrue(self.store.status(self.profile).enabled)
        started = self.store.claim(self.profile, True)
        self.assertIsNotNone(started)
        self.store.finish(self.profile, started, "gpt-test  ·  已完成")
        self.assertFalse(self.store.status(self.profile).due())
        self.assertIsNotNone(self.store.claim(self.profile, False))

    def test_other_window_cannot_overlap_long_retry_round(self):
        started = self.store.claim(self.profile, True)
        second = fingerprints.Store(self.temp)
        with patch.object(fingerprints.time, "time", return_value=started + 1200):
            self.assertTrue(second.status(self.profile).running)
            self.assertIsNone(second.claim(self.profile, False))
        self.store.finish(self.profile, started, "done")
        self.assertIsNone(second.claim(self.profile, True))
        self.assertIsNotNone(second.claim(self.profile, False))

    def test_disabled_account_allows_manual_check_only(self):
        self.store.enable(self.profile, False)
        self.assertIsNone(self.store.claim(self.profile, True))
        self.assertIsNotNone(self.store.claim(self.profile, False))

    def test_bad_event_can_be_retried(self):
        for raw in (b'broken', b'[]'):
            with self.assertRaises(fingerprints.ProbeError):
                fingerprints.final_reply(raw)

    def test_each_failed_challenge_gets_three_retries(self):
        identity = accounts.Identity("apiKey", model="gpt-test")
        calls = []

        class SDK:
            @staticmethod
            def generate_challenges(count):
                return [{"id": str(i), "expected_count": 300, "prompt": "numbers"}
                        for i in range(count)]

            @staticmethod
            def parse_numbers(text):
                return list(range(1, 333))

        class Detector:
            def analyze(self, outputs, strict):
                return {"decision": "scored", "used_outputs": 3,
                        "results": [{"display_name": "Test model", "model": "test",
                                     "probability": 0.5}]}

        def ask(*args):
            calls.append(args[3])
            if len(calls) <= 3:
                raise fingerprints.ProbeError("temporary")
            return "1 2 3"

        probe = fingerprints.Probe(self.profile, False)
        with patch.object(fingerprints, "load_detector", return_value=(SDK, Detector())), \
                patch.object(probe, "ask", side_effect=ask), \
                patch.object(fingerprints, "inspect_account", return_value=identity):
            result = probe.measure(self.temp, identity)
        self.assertIn("Test model", result)
        self.assertEqual(len(calls), 6)

        with tempfile.TemporaryDirectory() as folder, \
                patch.object(fingerprints, "load_detector", return_value=(SDK, Detector())), \
                patch.object(probe, "ask", side_effect=fingerprints.ProbeError("failed")) as failed:
            with self.assertRaises(fingerprints.ProbeError):
                probe.measure(Path(folder), identity)
            self.assertEqual(failed.call_count, 4)

    def test_warning_events_are_ignored_but_tools_are_rejected(self):
        raw = ('{"type":"item.completed","item":{"type":"error",'
               '"severity":"warning"}}\n'
               '{"type":"item.completed","item":{"type":"agent_message",'
               '"text":"1 2"}}\n{"type":"turn.completed"}')
        self.assertEqual(fingerprints.final_reply(raw), "1 2")
        bad = '{"type":"item.completed","item":{"type":"function_call"}}'
        with self.assertRaises(fingerprints.ProbeError):
            fingerprints.final_reply(bad)


if __name__ == "__main__":
    unittest.main()
