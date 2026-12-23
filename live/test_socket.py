import asyncio
import base64
import json
import os
import unittest
from unittest.mock import patch

from fastapi import FastAPI
from fastapi.testclient import TestClient
import httpx
from starlette.websockets import WebSocketDisconnect

from .routes import install


class Provider:
    def __init__(self, inject_delegation=False):
        self.sent = []
        self.q = None
        self.inject_delegation = inject_delegation

    def connect(self, url, **kwargs):
        self.connection = (url, kwargs)
        return self

    async def __aenter__(self):
        self.q = asyncio.Queue()
        return self

    async def __aexit__(self, *exc):
        return False

    def __aiter__(self):
        return self

    async def __anext__(self):
        return json.dumps(await self.q.get())

    async def send(self, raw):
        event = json.loads(raw)
        self.sent.append(event)
        if event["type"] == "session.start":
            await self.q.put({"type":"session.started"})
        elif event["type"] == "session.input_audio.append":
            await self.q.put({"type":"session.output_audio.delta", "delta": event["audio"]})
            await self.q.put({"type":"session.input_transcript.delta","delta":"Any news?","start_ms":0,"end_ms":400})
            if self.inject_delegation:
                for _ in range(2):
                    await self.q.put({"type":"session.delegation.created","delegation":{"id":"delegate1","offset_ms":500}})
        elif event["type"] == "session.commentary.append":
            await self.q.put({"type":"session.output_audio.delta", "delta":base64.b64encode(b"\xff\xff").decode()})


class NativeTest(unittest.TestCase):
    def setUp(self):
        env = patch.dict(os.environ, {}, clear=True)
        env.start()
        self.addCleanup(env.stop)
        self.valid = True
        self.app = FastAPI()
        self.provider = Provider()
        self.app.state.live_ws_connect = self.provider.connect

    def setup_client(self):
        install(self.app, lambda call, token: self.valid and token == "voice-" + call)
        self.client = TestClient(self.app)
        self.addCleanup(self.client.close)

    def enable(self):
        os.environ.update(HERMES_CALLS_LIVE_ENABLED="1", OPENAI_API_KEY="server-mock-key")

    def ws(self, call="a", token=None):
        return self.client.websocket_connect("/v1/voice/"+call+"/socket",
                                              headers={"Authorization":"Bearer " + (token or "voice-"+call)})

    def test_unauthorized_and_disabled(self):
        self.setup_client()
        with self.assertRaises(WebSocketDisconnect) as err, self.ws(token="wrong"):
            pass
        self.assertEqual(err.exception.code, 1008)
        with self.ws() as phone:
            self.assertEqual(phone.receive_json()["type"], "error")
        self.assertEqual(self.provider.sent, [])

    def test_bidirectional_frames_interrupt_end_and_shared_quota(self):
        self.enable()
        self.setup_client()
        with self.ws() as phone:
            self.assertEqual(phone.receive_json(), {"type":"ready"})
            res = self.client.post("/v1/voice/a/session", headers={"Authorization":"Bearer voice-a"}, json={"sdp":"v=0"})
            self.assertEqual(res.status_code, 409)
            phone.send_bytes(b"\x00\x01\x00\x02")
            self.assertEqual(phone.receive_bytes(), b"\x00\x01\x00\x02")
            self.assertEqual(phone.receive_json(), {"type":"clear"})
            phone.send_json({"type":"end"})
            self.assertEqual(phone.receive_json()["type"], "ended")
        start, media, close = self.provider.sent
        self.assertEqual(start["session"]["audio"]["format"], {"type":"audio/pcm","rate":24000})
        self.assertEqual(self.provider.connection[0], "wss://api.openai.com/v1/live/sessions")
        self.assertEqual(media["type"], "session.input_audio.append")
        self.assertEqual(close["type"], "session.close")

    def test_revocation_closes_provider(self):
        self.enable()
        self.setup_client()
        with self.ws() as phone:
            self.assertEqual(phone.receive_json()["type"], "ready")
            self.valid = False
            self.assertEqual(phone.receive_json(), {"type":"ended","message":"The call is no longer authorized."})
        self.assertEqual(self.provider.sent[-1]["type"], "session.close")

    def test_limit_closes_provider(self):
        self.enable()
        os.environ["HERMES_CALLS_LIVE_MAX_SECONDS"] = "1"
        self.setup_client()
        with self.ws() as phone:
            self.assertEqual(phone.receive_json()["type"], "ready")
            self.assertEqual(phone.receive_json(), {"type":"ended","message":"Call reached its time limit."})
        self.assertEqual(self.provider.sent[-1]["type"], "session.close")

    def test_native_delegation_only_once(self):
        self.enable()
        self.provider.inject_delegation = True
        os.environ.update(HERMES_CALLS_HERMES_READONLY="1", HERMES_CALLS_HERMES_TOKEN="test-token",
                          HERMES_CALLS_HERMES_BASE_URL="http://127.0.0.1:8070")
        requests = []
        def fake(request):
            requests.append(request)
            return httpx.Response(200, json={"choices":[{"message":{"content":"Verified."}}]})
        self.app.state.live_http_transport = httpx.MockTransport(fake)
        self.setup_client()
        with self.ws() as phone:
            self.assertEqual(phone.receive_json()["type"], "ready")
            phone.send_bytes(b"\x00\x01")
            self.assertEqual(phone.receive_bytes(), b"\x00\x01")
            self.assertEqual(phone.receive_json()["type"], "clear")
            self.assertEqual(phone.receive_bytes(), b"\xff\xff")
        self.assertEqual(len(requests), 1)
        events = [x for x in self.provider.sent if x.get("delegation_id") == "delegate1"]
        self.assertEqual([e["type"] for e in events], ["session.thinking.append", "session.commentary.append"])
