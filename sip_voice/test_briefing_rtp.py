"""Actual SDK receiver-path test: synthetic localhost SIP only, never a real account."""
import math
import pathlib
import shutil
import struct
import subprocess
import sys
import tempfile
import unittest
import wave


FRAMEWORKS = pathlib.Path.home() / "Applications/Linphone.app/Contents/Frameworks"


def tone_power(samples, rate, freq):
    c = 2 * math.cos(2 * math.pi * freq / rate)
    prev = prev2 = 0.0
    for sample in samples:
        cur = float(sample) + c * prev - prev2
        prev2, prev = prev, cur
    return prev * prev + prev2 * prev2 - c * prev * prev2


def peak_tone(path, freq):
    with wave.open(str(path), "rb") as audio:
        assert audio.getsampwidth() == 2 and audio.getnchannels() == 1
        rate = audio.getframerate()
        data = list(v[0] for v in struct.iter_unpack("<h", audio.readframes(audio.getnframes())))
    size = rate // 5
    return max((tone_power(data[k:k+size], rate, freq) / size**2
                for k in range(0, len(data) - size + 1, size // 2)), default=0.0)


@unittest.skipUnless(sys.platform == "darwin" and (FRAMEWORKS / "linphone.framework").is_dir()
                     and shutil.which("clang"), "requires local Mac Linphone SDK")
class BriefingReceiverTests(unittest.TestCase):
    def test_receiver_has_tail_only_for_completed_playback(self):
        with tempfile.TemporaryDirectory() as temp:
            d = pathlib.Path(temp)
            source = pathlib.Path(__file__).with_name("loopback.c")
            binary = d / "loopback"
            subprocess.run(["clang", "-std=c11", "-Werror", "-Wall", "-Wextra", "-F" + str(FRAMEWORKS),
                            "-Wl,-rpath," + str(FRAMEWORKS), "-framework", "linphone", "-framework", "bctoolbox",
                            str(source), "-o", str(binary)], check=True, timeout=20)
            fixture = d / "test-tone.wav"
            rate = 16000
            with wave.open(str(fixture), "wb") as wav:
                wav.setparams((1, 2, rate, 0, "NONE", "not compressed"))
                chunks = ((1.0, 440), (1.1, 0), (.9, 997))
                wav.writeframes(b"".join(
                    struct.pack("<h", int(5500 * math.sin(2 * math.pi * hz * i / rate)))
                    for seconds, hz in chunks for i in range(int(seconds * rate))))
            checks = (("--briefing", "eof=1", True), ("--briefing-early-hangup", "eof=0", False))
            for mode, expected, tail in checks:
                with self.subTest(mode=mode):
                    run = d / mode[2:]
                    run.mkdir(mode=0o700)
                    receive = run / "receive.wav"
                    result = subprocess.run([str(binary), str(fixture), str(receive), str(run), mode],
                                            capture_output=True, text=True, timeout=15)
                    self.assertEqual(result.returncode, 0, result.stdout + result.stderr[-1200:])
                    self.assertIn(expected, result.stdout)
                    self.assertGreater(peak_tone(receive, 440), 50000)
                    if tail:
                        self.assertGreater(peak_tone(receive, 997), 50000)
                    else:
                        self.assertLess(peak_tone(receive, 997), 10000)
