import math
import struct
import tempfile
from pathlib import Path
from unittest import TestCase
from barge import BargeGate
from conversation import as_wave,capture_interruption
import time

def tone(hz,rate,frames,level):
    return b"".join(struct.pack("<h",round(level*math.sin(i*2*math.pi*hz/rate))) for i in range(frames))

class TestBarge(TestCase):
    def test_scaled_playback_does_not_interrupt_but_independent_voice_does(self):
        with tempfile.TemporaryDirectory() as d:
            reference=Path(d)/"reply.wav"
            reference.write_bytes(as_wave(tone(150,16000,16000,5600),16000))
            echo=BargeGate(reference)
            self.assertFalse(any(echo.accept(tone(150,8000,160,1400)) for _ in range(12)))
            voice=BargeGate(reference)
            self.assertFalse(any(voice.accept(tone(410,8000,160,2300)) for _ in range(4)))
            self.assertTrue(voice.accept(tone(410,8000,160,2300)))
    def test_silence_resets_onset(self):
        with tempfile.TemporaryDirectory() as d:
            reference=Path(d)/"reply.wav"
            reference.write_bytes(as_wave(tone(150,16000,16000,5600),16000))
            gate=BargeGate(reference)
            for _ in range(4):
                self.assertFalse(gate.accept(tone(410,8000,160,2300)))
            self.assertFalse(gate.accept(bytes(320)))
            self.assertFalse(gate.accept(tone(410,8000,160,2300)))
    def test_quiet_speech_onset(self):
        with tempfile.TemporaryDirectory() as d:
            reference=Path(d)/"reply.wav"
            reference.write_bytes(as_wave(tone(150,16000,16000,5600),16000))
            gate=BargeGate(reference)
            self.assertTrue(any(gate.accept(tone(410,8000,160,640)) for _ in range(6)))

    def test_can_interrupt_greeting_and_keeps_buffered_onset(self):
        class Playing:
            def poll(self): return None
        with tempfile.TemporaryDirectory() as d:
            p=Path(d)
            greeting=p/"hello.wav"
            greeting.write_bytes(as_wave(tone(150,16000,16000,5600),16000))
            speech=tone(410,8000,160*16,900)
            (p/"rx.wav").write_bytes(as_wave(speech+bytes(320*36),8000))
            (p/"play-0").write_text("44")
            clip=capture_interruption(p,Playing(),1,time.monotonic()+2,greeting)
            self.assertTrue((p/"cut-0").exists())
            self.assertIn(speech[:960],clip)
