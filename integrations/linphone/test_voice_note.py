import io
from pathlib import Path
import sys
import unittest
from unittest.mock import patch
import wave

sys.path.insert(0,str(Path(__file__).with_name("hermes-linphone-private")))
from voice_note import make_wave, requested, revision_prompt, spoken_reply, strip_request, target_seconds, voice_revision

class VoiceNoteTest(unittest.TestCase):
    def test_explicit_request(self):
        for t in ("voice: hey","Vocal: raconte une blague","Send me a voice note",
                  "Can you reply with audio?","Reply as audio"):
            self.assertTrue(requested(t))
        for t in ("How does a voice note work?","I got the audio reply","Let's not use voice notes"):
            self.assertFalse(requested(t))
        self.assertEqual(strip_request("voice: explain RAG"),"explain RAG")

    def test_transport_is_not_sent_to_model(self):
        greeting="Say a short, natural hello as Sonia. Output only the words to speak."
        self.assertEqual(strip_request("Can you send me a voice message?"),greeting)
        self.assertEqual(strip_request("voice:"),greeting)
        self.assertEqual(strip_request("Send me a voice note about RAG"),"Talk briefly about RAG")
        self.assertEqual(strip_request("Send me a voice note saying good morning"),"good morning")
        self.assertEqual(strip_request("Tell me something useful"),"Tell me something useful")

    def test_false_transport_limit_and_content(self):
        self.assertEqual(spoken_reply("I can't send voice messages. Hey, how's your day?"),"Hey, how's your day?")
        self.assertEqual(spoken_reply("I can’t send a voice note. But I can write it out."),"Hey, I’m here. What would you like to talk about?")
        self.assertEqual(spoken_reply("I can't tell you the result without more data."),"I can't tell you the result without more data.")
        self.assertEqual(spoken_reply("Je ne peux pas envoyer de note vocale. Bonjour, Khalil."),"Bonjour, Khalil.")
        self.assertEqual(spoken_reply("I can't hear your voice from this text."),"I can't hear your voice from this text.")

    def test_voice_revision_can_include_language_and_time(self):
        message="Make it 17sec long and speak Japanese"
        self.assertTrue(voice_revision(message))
        self.assertEqual(target_seconds(message),17)
        self.assertIn("Japanese",revision_prompt(message))
        self.assertTrue(voice_revision("Make it shorter",recent=True))
        self.assertFalse(voice_revision("Make it shorter"))
        self.assertFalse(voice_revision("Please write a 17 second Japanese intro"))
        self.assertIsNone(target_seconds("Make it 70 seconds"))

    def test_translation_requests_audio_without_prefix(self):
        source="Translate it to arabic on a voice message"
        self.assertTrue(requested(source))
        self.assertEqual(strip_request(source),"Translate it to arabic. Return only the words to speak, with no delivery commentary.")
        self.assertTrue(requested("Can you explain that as a voice note?"))
        self.assertFalse(requested("Translate it to Arabic without audio"))
        self.assertFalse(requested("What does the button on a voice message do?"))
        self.assertEqual(spoken_reply('{"text":"أهلاً. بس رسائل الصوت مش متاحة هون، فقط عالتلغرام. كيف كان يومك؟"}'),"أهلاً. كيف كان يومك؟")

    def test_wav_format_and_duration(self):
        @patch("voice_note.configured_voice",return_value=("a"*20,"eleven_multilingual_v2","fake"))
        @patch("voice_note.urllib.request.build_opener")
        def run(http,_):
            http.return_value.open.return_value.__enter__.return_value.read.return_value=b"\x00\x01"*16000
            data,ms=make_wave("A synthetic line")
            self.assertEqual(ms,1000)
            with wave.open(io.BytesIO(data),"rb") as f:
                self.assertEqual((f.getnchannels(),f.getsampwidth(),f.getframerate()),(1,2,16000))
        run()

if __name__=="__main__": unittest.main()
