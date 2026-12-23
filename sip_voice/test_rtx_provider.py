import json
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
import tempfile
from threading import Thread
from unittest import TestCase
from unittest.mock import patch

from conversation import choices, spoken_reply
from rtx_provider import RTXClient, RTXError, settings, validate_base

class RTXChecks(TestCase):
    def setUp(self):
        observed=self.observed=[]
        class Mock(BaseHTTPRequestHandler):
            def log_message(self,*args):
                pass
            def send_json(self,value):
                data=json.dumps(value).encode()
                self.send_response(200); self.send_header("Content-Length",str(len(data))); self.end_headers()
                self.wfile.write(data)
            def do_GET(self):
                observed.append((self.path,self.headers.get("Authorization"),None))
                self.send_json({"data":[{"id":"sample:local"}]})
            def do_POST(self):
                data=json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                observed.append((self.path,self.headers.get("Authorization"),data))
                self.send_json({"choices":[{"message":{"content":"The garden was called Cedar."}}]})
        self.server=ThreadingHTTPServer(("127.0.0.1",0),Mock)
        self.worker=Thread(target=self.server.serve_forever,daemon=True)
        self.worker.start()
        self.url=f"http://127.0.0.1:{self.server.server_port}/v1"
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.worker.join,3)
        self.addCleanup(self.server.shutdown)

    def test_actual_loopback_client_and_call_integration(self):
        client=RTXClient(self.url,"sample:local","fixture-token")
        client.verify()
        h=[{"role":"user","content":"My garden is called Cedar."},
           {"role":"assistant","content":"That’s a lovely name."}]
        with patch("conversation.post",return_value=bytes(3200)) as voice:
            self.assertTrue(spoken_reply("What was the garden called?",("voice","tts","not-used","test",None),h,text_client=client))
        self.assertEqual(voice.call_count,1)
        self.assertIn("/text-to-speech/",voice.call_args.args[0])
        self.assertEqual([o[0] for o in self.observed],["/v1/models","/v1/chat/completions"])
        _,auth,request=self.observed[-1]
        self.assertEqual(auth,"Bearer fixture-token")
        self.assertEqual(request["model"],"sample:local")
        self.assertFalse(request["stream"])
        self.assertNotIn("tools",request)
        self.assertIn("Cedar",str(request["messages"]))
        self.assertEqual(h[-1]["content"],"The garden was called Cedar.")

    def test_does_not_use_hosted_reply_when_local_model_is_unavailable(self):
        client=RTXClient(self.url,"missing")
        with self.assertRaisesRegex(RTXError,"not listed"): client.verify()
        with patch("conversation.post") as external, patch.object(RTXClient,"reply",side_effect=RTXError("offline")):
            with self.assertRaisesRegex(RTXError,"offline"):
                spoken_reply("Tell me a short story.",("voice","tts","not-used","test",None),[],text_client=client)
            external.assert_not_called()

    def test_rejects_non_loopback_and_credentials_embedded_in_url(self):
        for url in ["http://192.168.1.10:8080/v1","http://localhost:8080/v1",
                    "http://user@127.0.0.1:8080/v1","http://127.0.0.1:8080/v1?target=elsewhere",
                    "http://127.0.0.1:80/v1"]:
            with self.subTest(url=url), self.assertRaises(RTXError): validate_base(url)

    def test_private_config_is_required_when_loading_credentials(self):
        with tempfile.TemporaryDirectory() as d:
            p=Path(d)/"rtx.env"
            p.write_text(f"BCM_RTX_BASE_URL={self.url}\nBCM_RTX_MODEL=sample:local\n")
            p.chmod(0o644)
            with self.assertRaisesRegex(RTXError,"private regular file"): settings(p,{})
            p.chmod(0o600)
            self.assertEqual(settings(p,{}).model,"sample:local")
