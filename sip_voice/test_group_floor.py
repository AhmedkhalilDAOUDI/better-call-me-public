import unittest
from group_floor import Floor,Speaker

class FloorTest(unittest.TestCase):
    def test_both_are_serialized(self):
        f=Floor()
        prompt,a=f.human_turn("Both, how are you?",verified_human=True)
        self.assertEqual((prompt,a.speaker),("how are you?",Speaker.SONIA))
        b=f.finished(a)
        self.assertEqual(b.speaker,Speaker.ALFRED)
        self.assertFalse(f.may_play(a))
        self.assertTrue(f.may_play(b))
        self.assertIsNone(f.finished(b))

    def test_no_echo_or_ambiguous_address(self):
        f=Floor()
        self.assertIsNone(f.human_turn("Sonia, look at this",verified_human=False))
        self.assertIsNone(f.human_turn("I asked Alfred once",verified_human=True))
        self.assertIsNone(f.human_turn("Alfred",verified_human=True))

    def test_interruption_and_end_invalidate_old_audio(self):
        f=Floor()
        _,a=f.human_turn("Both: go",verified_human=True)
        _,b=f.human_turn("Alfred, wait",verified_human=True)
        self.assertFalse(f.may_play(a))
        self.assertIsNone(f.finished(a))
        self.assertTrue(f.may_play(b))
        f.end()
        self.assertFalse(f.may_play(b))
        self.assertIsNone(f.human_turn("Sonia, are you there?",verified_human=True))

if __name__=="__main__": unittest.main()
