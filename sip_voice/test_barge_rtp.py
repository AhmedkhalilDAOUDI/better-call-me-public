"""Real localhost two-party audio, production cut/next-turn and VAD, no providers."""
import pathlib
import subprocess
import sys
import tempfile
import time
import unittest

from conversation import as_wave, capture_interruption
from test_barge import tone
from test_briefing_rtp import FRAMEWORKS, peak_tone


@unittest.skipUnless(sys.platform == "darwin" and (FRAMEWORKS / "linphone.framework").is_dir(), "needs Mac Linphone SDK")
class BargeRTP(unittest.TestCase):
    def test_remote_overlap_cuts_old_audio_and_next_turn_is_audible(self):
        with tempfile.TemporaryDirectory() as tmp:
            d = pathlib.Path(tmp)
            binary = d / "loopback"
            subprocess.run(["clang", "-std=c11", "-Wall", "-Wextra", "-Werror", "-F" + str(FRAMEWORKS),
                            "-Wl,-rpath," + str(FRAMEWORKS), "-framework", "linphone", "-framework", "bctoolbox",
                            str(pathlib.Path(__file__).with_name("loopback.c")), "-o", str(binary)],
                           check=True, timeout=20)
            reference = d / "greeting.wav"
            reference.write_bytes(as_wave(tone(150, 16000, 40000, 6500) + tone(997, 16000, 9600, 5000), 16000))
            for talk in (False, True):
                with self.subTest(talk=talk):
                    run = d / str(talk)
                    run.mkdir(mode=0o700)
                    stimulus = run / "input.wav"
                    # 0.35 s silence, 0.45 s scaled playback echo, then either silence or an independent utterance surrogate.
                    incoming = bytes(2 * 5600) + tone(150, 16000, 7200, 1400)
                    incoming += tone(410, 16000, 5600, 2700) if talk else bytes(11200)
                    stimulus.write_bytes(as_wave(incoming + bytes(32000), 16000))
                    received = run / "received.wav"
                    with subprocess.Popen([str(binary), str(reference), str(received), str(run), "--barge", str(stimulus)],
                                          stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True) as proc:
                        try:
                            clip = capture_interruption(run, proc, 1, time.monotonic() + 6, reference)
                            if clip:
                                (run / "clip.wav").write_bytes(clip)
                                (run / "pending.wav").write_bytes(as_wave(tone(781, 16000, 16000, 5500), 16000))
                                (run / "pending.wav").rename(run / "reply-1.wav")
                            out, _ = proc.communicate(timeout=8)
                            self.assertEqual(proc.returncode, 0, out)
                            self.assertIn(f"cut={int(talk)}", out)
                        finally:
                            if proc.poll() is None:
                                proc.kill()
                    if talk:
                        self.assertIsNotNone(clip)
                        self.assertGreater(peak_tone(run / "clip.wav", 410), 50000)
                        self.assertLess(peak_tone(received, 997), 10000)
                        self.assertGreater(peak_tone(received, 781), 50000)
                    else:
                        self.assertIsNone(clip)
                        self.assertGreater(peak_tone(received, 997), 50000)
                        self.assertLess(peak_tone(received, 781), 10000)
