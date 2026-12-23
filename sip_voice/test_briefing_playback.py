"""Offline regression for long playback evidence. Never opens a call."""
import pathlib
import shutil
import subprocess
import tempfile
import unittest
import wave


@unittest.skipUnless(shutil.which("cc"), "needs a C compiler")
class BriefingPlaybackTests(unittest.TestCase):
    def test_long_file_does_not_complete_at_26_seconds(self):
        harness = r'''
#include <assert.h>
#include "briefing_playback.h"
int main(int argc, char **argv) {
    assert(argc == 3);
    assert(briefing_wav_ms(argv[1]) == 45235);
    assert(briefing_wav_ms(argv[2]) == -1);
    assert(briefing_progress(45235, 8000, -1, 1) == BRIEFING_WAIT);
    assert(briefing_progress(45235, 26200, -1, 0) == BRIEFING_STOPPED);
    assert(briefing_progress(45235, 26200, 26200, 0) == BRIEFING_EARLY_EOF);
    assert(briefing_progress(45235, 45235, 45235, 0) == BRIEFING_WAIT);
    assert(briefing_progress(45235, 45685, 45235, 0) == BRIEFING_WAIT);
    assert(briefing_progress(45235, 46435, 45235, 0) == BRIEFING_COMPLETE);
    assert(briefing_progress(45235, 50235, -1, 1) == BRIEFING_STALLED);
    return 0;
}
'''
        with tempfile.TemporaryDirectory() as temp:
            d = pathlib.Path(temp)
            source, binary = d / "test.c", d / "test"
            source.write_text(harness)
            subprocess.run(["cc", "-std=c11", "-Wall", "-Wextra", "-Werror", "-I",
                            str(pathlib.Path(__file__).resolve().parent), str(source), "-o", str(binary)],
                           check=True, timeout=20)
            wavfile, truncated = d / "synthetic.wav", d / "truncated.wav"
            with wave.open(str(wavfile), "wb") as wav:
                wav.setparams((1, 2, 16000, 0, "NONE", "not compressed"))
                wav.writeframes(b"\0\0" * 723760)
            truncated.write_bytes(wavfile.read_bytes()[:-500])
            subprocess.run([str(binary), str(wavfile), str(truncated)], check=True, timeout=5)
