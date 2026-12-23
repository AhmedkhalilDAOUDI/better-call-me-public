"""Mock controller workflow, plus existing real-SDK same-player RTP tests."""
import contextlib
import io
import json
import pathlib
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

import conversation as c
from interactive_briefing import InteractiveBriefing


class InteractiveTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = pathlib.Path(tmp.name)

    def private(self, name, data):
        p = self.dir / name
        p.write_bytes(data)
        p.chmod(0o600)
        return p

    def test_update_and_single_invitation_prepared_without_provider(self):
        a = self.private("update.wav",c.as_wave(b"\x01\x00"*4000,16000))
        b = self.private("invitation.wav",c.as_wave(b"\x02\x00"*3000,16000))
        text = self.private("context.txt",b"Project A is in review.\nNo deployment.")
        brief = InteractiveBriefing.load(a,b,text,"attempt1",45)
        self.assertEqual(brief.pcm, b"\x01\x00"*4000 + bytes(9600) + b"\x02\x00"*3000)
        self.assertEqual(brief.summary,"Project A is in review. No deployment.")
        text.chmod(0o644)
        with self.assertRaises(ValueError):
            InteractiveBriefing.load(a,b,text,"attempt1",45)

    def test_context_stays_systematically_present_in_followups(self):
        model = Mock()
        model.reply.return_value = "I can help plan it, but I can't deploy anything from this call."
        args = ("ordinary voice","voice model","model","no live key","no live key")
        history = []
        with patch.object(c,"post",return_value=b"\x01\0"*2000) as post:
            c.spoken_reply("Could we deploy that now?",args,history,text_client=model,briefing_context="Project A is in review.")
            c.spoken_reply("What should I review?",args,history,text_client=model,briefing_context="Project A is in review.")
        messages = model.reply.call_args.args[0]
        self.assertIn("voice alone is not authorization",messages[0]["content"])
        self.assertEqual(messages[1]["role"],"assistant")
        self.assertIn("Project A is in review.",messages[1]["content"])
        self.assertIn("Could we deploy that now?",[m["content"] for m in messages])
        self.assertEqual(post.call_count,2)  # only mock speech rendering; tools don't exist

    def test_controller_waits_then_answers_same_call_and_never_redials(self):
        brief = InteractiveBriefing(bytes(32000),"Project A is in review.","once",45)
        proc = Mock()
        proc.poll.side_effect = lambda: 0 if getattr(proc,"hungup",False) is True else None
        seen = []
        def opened(*args,**kwargs):
            argv = args[0]
            path = pathlib.Path(argv[4])
            self.assertEqual(argv[1],"--chat")
            self.assertEqual(argv[-2:],["16","300"])
            self.assertEqual(pathlib.Path(argv[2]).read_bytes(),c.as_wave(brief.pcm,16000))
            (path/"listen-1").write_text("8000 44 1\n")
            (path/"listen-offset-1").write_text("644")
            proc.call_path = path
            return proc

        def listened(*args,**kwargs):
            self.assertEqual(len(seen),0)
            self.assertGreater(kwargs["seconds"],40)
            self.assertEqual(kwargs["start_offset"],644)
            return b"caller input"

        def render(clip,settings,history,path,transcriber,**kwargs):
            self.assertEqual(clip,b"caller input")
            self.assertEqual(kwargs["briefing_context"],brief.summary)
            seen.append("render")
            self.assertEqual(transcriber(clip),"How do we finish the review?")
            return b"spoken reply",False

        def get_overlap(path,proc,turn,*args,**kwargs):
            if turn==2:
                self.assertEqual((path/"reply-1.wav").read_bytes(),b"spoken reply")
                proc.hungup=True
            else:
                self.assertEqual(kwargs["max_wait"],125)
            return None

        with contextlib.ExitStack() as stack:
            def replace(name,**kwargs): return stack.enter_context(patch.object(c,name,**kwargs))
            stack.enter_context(patch.object(c.runpy,"run_path",return_value={"STATE":self.dir/"lock","preflight":lambda:None}))
            stack.enter_context(patch.object(c.pilot,"config",return_value="synthetic SIP config"))
            stack.enter_context(patch.object(c.subprocess,"Popen",side_effect=opened))
            replace("choices",return_value=("voice","voice-model","text","mock","mock"))
            replace("ROOT",new=self.dir)
            (self.dir/"transcribe-local").touch()
            local=replace("local_transcript",return_value="How do we finish the review?")
            replace("capture_interruption",side_effect=get_overlap)
            replace("listen",side_effect=listened)
            replace("render_turn",side_effect=render)
            replace("post",side_effect=AssertionError("unexpected provider call"))
            c.start_call("live",True,briefing=brief)
            self.assertEqual(local.call_count,1)
            self.assertEqual(json.loads((self.dir/"sonia-briefing-attempts"/"once.json").read_text()),
                             {"outcome":"caller_speech_received"})
            with self.assertRaises(ValueError):
                c.start_call("live",True,briefing=brief)
            self.assertEqual(c.subprocess.Popen.call_count,1)

    def test_idle_silence_times_out_without_transcription_or_providers(self):
        brief=InteractiveBriefing(bytes(8000),"Approved topic.","silence",45)
        proc=Mock()
        proc.poll.return_value=None
        clock=[10.0]
        def opened(argv,**kw):
            (pathlib.Path(argv[4])/"listen-1").write_text("8000 44 1\n")
            return proc
        def silent(*args,seconds,**kwargs):
            self.assertEqual(seconds,45)
            clock[0]+=seconds
            return None
        with contextlib.ExitStack() as stack:
            stack.enter_context(patch.object(c.runpy,"run_path",return_value={"STATE":self.dir/"lock","preflight":lambda:None}))
            stack.enter_context(patch.object(c.pilot,"config",return_value="synthetic"))
            stack.enter_context(patch.object(c.subprocess,"Popen",side_effect=opened))
            stack.enter_context(patch.object(c,"choices",return_value=("voice","voice-model","text","mock","mock")))
            stack.enter_context(patch.object(c,"ROOT",new=self.dir))
            (self.dir/"transcribe-local").touch()
            stack.enter_context(patch.object(c.time,"monotonic",side_effect=lambda:clock[0]))
            stack.enter_context(patch.object(c,"capture_interruption",return_value=None))
            stack.enter_context(patch.object(c,"listen",side_effect=silent))
            model=stack.enter_context(patch.object(c,"render_turn"))
            no_vendor=stack.enter_context(patch.object(c,"post"))
            c.start_call("live",True,briefing=brief)
            model.assert_not_called()
            no_vendor.assert_not_called()
            proc.terminate.assert_called_once()
        self.assertEqual(json.loads((self.dir/"sonia-briefing-attempts"/"silence.json").read_text()),
                         {"outcome":"attempt_ended_remote_unverified"})

    def test_reused_attempt_id_is_reported_by_name(self):
        brief=InteractiveBriefing(bytes(8000),"Approved topic.","once",45)
        argv=["conversation.py","--interactive-briefing","u.wav","--invitation-wav","i.wav","--briefing-context","c.txt",
              "--attempt-id","once","--approve-single-call","--provider-consent"]
        with patch.object(sys,"argv",argv), patch.object(c.InteractiveBriefing,"load",return_value=brief), \
             patch.object(c,"start_call",side_effect=c.Shown("Briefing attempt already exists. No automatic retry.")), \
             patch.object(sys,"stderr",new_callable=io.StringIO) as err:
            with self.assertRaises(SystemExit):
                c.main()
        self.assertIn("Briefing attempt already exists",err.getvalue())

    def test_other_errors_hide_their_message(self):
        brief=InteractiveBriefing(bytes(8000),"Approved topic.","once",45)
        argv=["conversation.py","--interactive-briefing","u.wav","--invitation-wav","i.wav","--briefing-context","c.txt",
              "--attempt-id","once","--approve-single-call","--provider-consent"]
        with patch.object(sys,"argv",argv), patch.object(c.InteractiveBriefing,"load",return_value=brief), \
             patch.object(c,"start_call",side_effect=ValueError("detail that may include private data")), \
             patch.object(sys,"stderr",new_callable=io.StringIO) as err:
            with self.assertRaises(SystemExit):
                c.main()
        self.assertIn("(ValueError)",err.getvalue())
        self.assertNotIn("private data",err.getvalue())

    def test_consent_and_supporting_files_required_before_preflight(self):
        done = subprocess.run([sys.executable,"-B",c.__file__,"--interactive-briefing","not-a-file.wav"],
                              capture_output=True,text=True,timeout=5)
        self.assertEqual(done.returncode,2)
        self.assertIn("--approve-single-call",done.stderr)
        self.assertIn("--provider-consent",done.stderr)
