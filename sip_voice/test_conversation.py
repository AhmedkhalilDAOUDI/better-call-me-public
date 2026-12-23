from unittest import TestCase
from unittest.mock import patch
import io, json, struct, subprocess, tempfile, wave
import conversation as c
from conversation import VoiceActivity, mono, as_wave, call_limits, active_call, cloud_reply, parse_wave_header, ROOT

class TestConversation(TestCase):
    def test_wav_and_silence(self):
        voice=struct.pack("<h",1000)*320
        wav=as_wave(voice,16000)
        self.assertEqual(parse_wave_header(io.BytesIO(wav)),(16000,44,1))
        with wave.open(io.BytesIO(wav),"rb") as f:
            self.assertEqual(f.readframes(320),voice)
        det=VoiceActivity(16000)
        for frame in [bytes(640)]*25+[voice]*8:
            self.assertIsNone(det.accept(frame))
        out=None
        for _ in range(28):
            out=det.accept(bytes(640))
        self.assertIn(voice,out)
    def test_header_is_deferred_until_call_ends(self):
        self.assertIsNone(parse_wave_header(io.BytesIO(bytes(44))))
        self.assertEqual(parse_wave_header(io.BytesIO(bytes(44)),(8000,44,1)),(8000,44,1))
    def test_stereo_phone_stream(self):
        buf=io.BytesIO()
        with wave.open(buf,"wb") as f:
            f.setnchannels(2);f.setsampwidth(2);f.setframerate(48000)
            f.writeframes(struct.pack("<hh",1000,-200)*10)
        self.assertEqual(parse_wave_header(buf),(48000,44,2))
        self.assertEqual(mono(struct.pack("<hh",1000,-200)*10,2),struct.pack("<h",400)*10)
    def test_providers_get_only_intended_input(self):
        clip=as_wave(bytes(3200),16000)
        urls=[]
        def fake(url,headers,body,cap=128000):
            urls.append(url)
            if url.endswith("/speech-to-text"):
                self.assertIn(clip,body)
                self.assertNotIn(b"NVIDIA",body)
                return b'{"text":"What color is a clear sky?"}'
            obj=json.loads(body)
            if url.endswith("/chat/completions"):
                self.assertNotIn(clip,body)
                self.assertEqual(obj["messages"][-1]["content"],"What color is a clear sky?")
                self.assertNotIn("tools",obj)
                return b'{"choices":[{"message":{"content":"Blue."}}]}'
            self.assertEqual(obj["text"],"Blue.")
            return bytes(3200)
        hist=[]
        with patch("conversation.post",fake):
            out=cloud_reply(clip,("voice","tts","model","voice-key","llm-key"),hist)
        self.assertEqual(len(urls),3)
        self.assertEqual(parse_wave_header(io.BytesIO(out)),(16000,44,1))
        self.assertEqual([o["role"] for o in hist],["user","assistant"])
    def test_duration_modes_and_concurrent_call_guard(self):
        self.assertEqual(call_limits(),(3,85))
        self.assertEqual(call_limits(long_call=True),(16,300))
        self.assertEqual(call_limits(until_hangup=True),(0,0))
        with self.assertRaises(ValueError):
            call_limits(long_call=True,until_hangup=True)
        from pathlib import Path
        with tempfile.TemporaryDirectory() as path:
            args={"STATE":Path(path)/"test.lock"}
            with active_call(args):
                with self.assertRaisesRegex(ValueError,"already active"):
                    with active_call(args): pass
            with active_call(args): pass
    def test_until_hangup_survives_silence_and_old_reply_cap(self):
        from contextlib import redirect_stdout
        from pathlib import Path
        from conversation import start_call
        calls=[]
        class FakeCall:
            def __init__(self,argv,**kwargs):
                self.path=Path(argv[4])
                self.stdin=io.BytesIO()
                self.ended=False
                calls.append(argv[-2:])
                for n in range(1,19):
                    (self.path/f"listen-{n}").write_text("8000 44 1")
            def poll(self):
                return 0 if self.ended or (self.path/"reply-17.wav").exists() else None
            def terminate(self):
                self.ended=True
        with tempfile.TemporaryDirectory() as d, redirect_stdout(io.StringIO()) as output:
            guard={"STATE":Path(d)/"rate.lock","preflight":lambda:None}
            (Path(d)/"transcribe-local").touch()
            with patch("conversation.ROOT",Path(d)), patch("conversation.runpy.run_path",return_value=guard), \
                 patch("conversation.pilot.config",return_value="mock"), \
                 patch("conversation.choices",return_value=("voice","tts","model","x","y")), \
                 patch("conversation.subprocess.Popen",side_effect=FakeCall), \
                 patch("conversation.listen",side_effect=[None,None]+[b"wave"]*17), \
                 patch("conversation.local_transcript",return_value="hello"), \
                 patch("conversation.spoken_reply",return_value=b"spoken"):
                start_call("live",True,until_hangup=True)
            self.assertEqual(calls,[["0","0"]])
            self.assertIn("17 audio replies",output.getvalue())
    def test_broken_audio_reply_recovers_without_advancing_history(self):
        from contextlib import redirect_stdout
        from pathlib import Path
        from conversation import render_turn
        cfg=("voice","tts","model","voice-key","llm-key")
        with tempfile.TemporaryDirectory() as d, redirect_stdout(io.StringIO()) as output:
            root=Path(d)
            cached=as_wave(bytes(3200),16000)
            (root/"recovery.wav").write_bytes(cached)
            history=[]
            model=b'{"choices":[{"message":{"content":"Four."}}]}'
            with patch("conversation.ROOT",root), patch("conversation.post",side_effect=[
                    model,ValueError("Provider response exceeded cap"),model,bytes(3200)]):
                first,recovered=render_turn(b"clip",cfg,history,root,lambda _: "Tell me a color.")
                self.assertEqual(first,cached)
                self.assertTrue(recovered)
                self.assertEqual(history,[])
                second,recovered=render_turn(b"clip",cfg,history,root,lambda _: "Please try again.")
                self.assertTrue(second)
                self.assertFalse(recovered)
                self.assertEqual(len(history),2)
            self.assertIn("Keeping the call open",output.getvalue())
    def test_basic_arithmetic_uses_calculation_not_the_model(self):
        from conversation import simple_arithmetic, spoken_reply
        self.assertEqual(simple_arithmetic("What is two plus two?"),"2 plus 2 is 4.")
        self.assertEqual(simple_arithmetic("2+2 = 3"),"2 plus 2 is 4.")
        self.assertEqual(simple_arithmetic("What’s 3 minus 5?"),"3 minus 5 is -2.")
        self.assertEqual(simple_arithmetic("7 / 2"),"7 divided by 2 is 7 over 2.")
        self.assertEqual(simple_arithmetic("5 divided by zero"),"Division by zero is undefined.")
        self.assertIsNone(simple_arithmetic("Talk about two plus two in the book."))
        self.assertIsNone(simple_arithmetic("2+2+2"))
        cfg=("voice","tts","model","voice-key","llm-key")
        with patch("conversation.post",return_value=bytes(3200)) as api:
            self.assertTrue(spoken_reply("what is two plus two?",cfg,[]))
        self.assertEqual(api.call_count,1)
        self.assertIn("/text-to-speech/",api.call_args.args[0])
        self.assertEqual(json.loads(api.call_args.args[2])["text"],"2 plus 2 is 4.")
    def test_unapproved_does_not_start_sip_process(self):
        from conversation import start_call
        with patch("conversation.runpy.run_path",return_value={"preflight":lambda:None}), \
             patch("conversation.pilot.config",return_value="mock"), \
             patch("conversation.subprocess.Popen") as child:
            with self.assertRaisesRegex(ValueError,"consent"):
                start_call("live",False)
            child.assert_not_called()


class IncomingWaitTests(TestCase):
    def test_waits_for_registration_then_connection(self):
        import tempfile, pathlib
        from unittest.mock import Mock, patch
        with tempfile.TemporaryDirectory() as d:
            path=pathlib.Path(d)
            proc=Mock(); proc.poll.return_value=None
            steps=iter(["inbound-ready","inbound-connected"])
            def tick(_): (path/next(steps)).touch()
            with patch.object(c.time,"sleep",side_effect=tick):
                c.await_incoming(path,proc,30)
            self.assertTrue((path/"inbound-connected").exists())

    def test_helper_exit_before_registration_is_reported(self):
        import tempfile, pathlib
        from unittest.mock import Mock
        with tempfile.TemporaryDirectory() as d:
            proc=Mock(); proc.poll.return_value=1
            with self.assertRaisesRegex(c.Shown,"could not register"):
                c.await_incoming(pathlib.Path(d),proc,30)
