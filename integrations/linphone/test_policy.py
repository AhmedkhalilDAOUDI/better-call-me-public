import unittest
from pathlib import Path
import sys

sys.path.insert(0,str(Path(__file__).with_name("hermes-linphone-private")))
from policy import Seen,decode,identity,inbound

class PolicyTest(unittest.TestCase):
    def test_roundtrip_and_limit(self):
        body="Ça marche 👍"
        wire=b"BCM_MSG 0 58 "+body.encode().hex().encode()+b"\n"
        self.assertEqual(decode(wire),(0,"X",body))
        for wire in (b"BCM_MSG 7 58 41",b"BCM_MSG 0 58 00",b"BCM_MSG 0 58 f",
                     b"BCM_MSG 0 58 gg",b"BCM_MSG 0 58 c0af",b"BCM_MSG 0 58 "+b"41"*4097):
            self.assertIsNone(decode(wire))
    def test_group_routing_and_no_remote_commands(self):
        self.assertEqual(inbound(1,"@Sonia: hi","sonia"),"hi")
        self.assertEqual(inbound(1,"Alfred, hi","alfred"),"hi")
        self.assertIsNone(inbound(1,"Alfred: hi","sonia"))
        self.assertIsNone(inbound(1,"Look at Alfred","alfred"))
        self.assertIsNone(inbound(1,"Sonia: /update","sonia"))
        self.assertIsNone(inbound(0," /approve 123","alfred"))
        self.assertEqual(inbound(0,"hey","alfred"),"hey")
    def test_identity_and_replay(self):
        self.assertEqual(identity("sip:Owner@sip.linphone.org"),"sip:owner@sip.linphone.org")
        for s in (None,"sip:owner@example.com","sip:owner@sip.linphone.org;transport=udp"):
            with self.assertRaises(ValueError): identity(s)
        seen=Seen()
        self.assertTrue(seen.add(0,"hello"))
        self.assertFalse(seen.add(0,"hello"))
        self.assertTrue(seen.add(1,"hello"))

if __name__=="__main__": unittest.main()
