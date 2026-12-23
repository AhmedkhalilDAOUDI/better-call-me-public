import tempfile
from pathlib import Path
import unittest
from briefing_delivery import available_voice, finalize, reserve


class DeliveryTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.state = Path(temp.name) / "state"

    def test_no_duplicate_after_incomplete_or_complete_attempt(self):
        a = reserve(self.state, "one")
        with self.assertRaisesRegex(ValueError, "already exists"):
            reserve(self.state, "one")
        self.assertEqual(finalize(a, returncode=0, stdout="Playback result=complete n=12 eof=1 n=43"),
                         "local_playback_complete_remote_unverified")
        with self.assertRaisesRegex(ValueError, "already exists"):
            reserve(self.state, "one")

    def test_exit_zero_without_eof_does_not_confirm(self):
        a = reserve(self.state, "one")
        self.assertEqual(finalize(a, returncode=0, stdout="Playback started expected_ms=1000"),
                         "attempt_ended_remote_unverified")

    def test_reject_paths_and_concurrent_listener(self):
        with self.assertRaises(ValueError):
            reserve(self.state, "../other")
        with available_voice(self.state):
            with self.assertRaisesRegex(ValueError, "already listening"):
                with available_voice(self.state):
                    self.fail("unexpected lock acquisition")
