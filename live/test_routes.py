import os
import unittest
from unittest.mock import patch

import httpx
from fastapi import FastAPI
from .routes import install


class LiveTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.env = patch.dict(os.environ, {}, clear=True)
        self.env.start()
        self.addCleanup(self.env.stop)
        self.app = FastAPI()
        self.seen = []
        self.app.state.live_http_transport = httpx.MockTransport(self.mock)
        install(self.app, lambda call, token: token == f"voice-{call}")
        self.client = httpx.AsyncClient(transport=httpx.ASGITransport(app=self.app), base_url="http://calls.test")
        self.addAsyncCleanup(self.client.aclose)

    def mock(self, req):
        self.seen.append(req)
        if req.url.path.endswith("/sessions"):
            return httpx.Response(200, json={"transport": {"sdp": "v=0\r\n"}})
        return httpx.Response(200, json={"choices":[{"message":{"content":"Verified answer."}}]})

    async def post(self, name, call="abc", token=None, data=None):
        if data is None:
            data = {"sdp":"v=0\r\n"} if name == "session" else {"delegation_id":"one","latest":"Test"}
        return await self.client.post(f"/v1/voice/{call}/{name}", json=data,
                                      headers={"Authorization":f"Bearer {token or 'voice-'+call}"})

    def enable(self):
        os.environ.update(HERMES_CALLS_LIVE_ENABLED="1", OPENAI_API_KEY="mock-key")

    def relay(self):
        self.enable()
        os.environ.update(HERMES_CALLS_HERMES_READONLY="1", HERMES_CALLS_HERMES_TOKEN="gateway-key",
                          HERMES_CALLS_HERMES_BASE_URL="http://127.0.0.1:8070/v1")

    async def test_page_asset_security(self):
        page = await self.client.get("/voice/abc")
        self.assertEqual(page.status_code, 200)
        self.assertIn("no-store", page.headers["cache-control"])
        self.assertIn("script-src 'self'", page.headers["content-security-policy"])
        self.assertIn("Start voice", page.text)
        js = await self.client.get("/voice-assets/voice.js")
        self.assertIn("history.replaceState", js.text)
        self.assertIn("session.thinking.append", js.text)

    async def test_disabled_or_missing_credential(self):
        self.assertEqual((await self.post("session")).status_code, 503)
        os.environ["HERMES_CALLS_LIVE_ENABLED"] = "1"
        self.assertEqual((await self.post("session")).status_code, 503)
        self.assertFalse(self.seen)

    async def test_auth_and_call_cap(self):
        self.enable()
        self.assertEqual((await self.post("session", token="wrong")).status_code, 401)
        self.assertEqual((await self.post("session")).status_code, 200)
        self.assertEqual((await self.post("session")).status_code, 409)
        self.assertEqual((await self.post("session", call="other")).status_code, 429)
        self.assertEqual((await self.post("end")).status_code, 200)
        self.assertEqual((await self.post("session", call="other")).status_code, 200)
        self.assertEqual(len(self.seen), 2)

    async def test_delegation_deduplication_and_privacy(self):
        self.relay()
        self.assertEqual((await self.post("delegate")).status_code, 410)
        self.assertEqual((await self.post("session")).status_code, 200)
        self.assertEqual((await self.post("delegate")).json(), {"content":"Verified answer."})
        self.assertEqual((await self.post("delegate")).status_code, 200)
        self.assertEqual((await self.post("delegate", data={"delegation_id":"two","latest":"Again."})).status_code, 200)
        opening, first, second = self.seen
        self.assertEqual(opening.url.host, "api.openai.com")
        self.assertEqual(first.url.host, "127.0.0.1")
        self.assertEqual(first.headers["X-Hermes-Session-Id"], second.headers["X-Hermes-Session-Id"])
        self.assertEqual(first.headers["Authorization"], "Bearer gateway-key")
        self.assertNotIn(b"gateway-key", opening.content)

    async def test_delegation_failure_never_auto_retries(self):
        self.relay()
        def broken(req):
            if req.url.path.endswith("/sessions"):
                return self.mock(req)
            self.seen.append(req)
            return httpx.Response(500)
        self.app.state.live_http_transport = httpx.MockTransport(broken)
        self.assertEqual((await self.post("session")).status_code, 200)
        self.assertEqual((await self.post("delegate")).status_code, 502)
        self.assertEqual((await self.post("delegate")).status_code, 409)
        self.assertEqual(len(self.seen), 2)

    async def test_public_relay_rejected(self):
        self.relay()
        os.environ["HERMES_CALLS_HERMES_BASE_URL"] = "https://example.org"
        self.assertEqual((await self.post("session")).status_code, 503)
        self.assertFalse(self.seen)
