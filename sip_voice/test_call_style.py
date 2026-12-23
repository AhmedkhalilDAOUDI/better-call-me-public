import tempfile
from pathlib import Path
from unittest import TestCase
from call_style import looks_like_echo, model_intro, next_opening, script_matches, style_prompt

class StyleTests(TestCase):
    def test_openings_do_not_repeat_within_a_cycle(self):
        with tempfile.TemporaryDirectory() as d:
            f=Path(d)/"openers.txt"
            first=[next_opening(f,"en") for _ in range(64)]
            self.assertEqual(len(set(first)),64)
            self.assertEqual(next_opening(f,"en"),first[0])
    def test_unexpected_script_and_repetitive_vendor_intro(self):
        self.assertFalse(script_matches("मैं NVIDIA के शोधकर्ताओं द्वारा प्रशिक्षित हूं।","en"))
        self.assertTrue(script_matches("I’m glad. What happened next?","en"))
        self.assertTrue(script_matches("Ça me fait plaisir de t’entendre.","fr"))
        self.assertTrue(script_matches("سلام، كيف داز نهارك؟","ar"))
        self.assertTrue(model_intro("I am a language model trained by NVIDIA researchers."))
        self.assertFalse(model_intro("NVIDIA makes GPUs."))
    def test_echo_requires_close_match(self):
        h=[{"role":"assistant","content":"I’m glad you went for a walk today."}]
        self.assertTrue(looks_like_echo("I’m glad you went for a walk today.",h))
        self.assertFalse(looks_like_echo("I went for a run after work, and it rained.",h))
        self.assertFalse(looks_like_echo("Today.",h))
    def test_selected_language_is_explicit(self):
        self.assertIn("Stay in French",style_prompt("fr",True))
        self.assertIn("never invent personal memory",style_prompt("en",True))
