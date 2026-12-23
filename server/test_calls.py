"""Local API and dispatch tests; never hit APNs."""
from datetime import datetime, timezone
import tempfile
from pathlib import Path
import unittest
from unittest.mock import patch
from uuid import UUID

from fastapi.testclient import TestClient
from fastapi import HTTPException

from .app import create_app, Settings, ACTIVE_SECONDS, RING_SECONDS
from .push import APNS, PushError


class PushSpy:
    def __init__(self):
        self.sent = []
        self.error = None

    def send(self, device, payload):
        self.sent.append((dict(device), payload))
        if self.error:
            raise self.error
        return "mock"


class Tests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.now = 1_800_000_000
        self.push = PushSpy()
        self.settings = Settings("admin-test", "device-test", "https://example.invalid", str(Path(self.tmp.name)/"test.sqlite"))
        with patch("server.app.import_module") as import_mock:
            import_mock.return_value.install.side_effect = self.install
            self.app = create_app(self.settings, self.push, clock=lambda:self.now, worker=False)
        self.c = self.enterContext(TestClient(self.app))
        self.a = {"Authorization":"Bearer admin-test"}
        self.d = {"Authorization":"Bearer device-test"}

    def install(self, app, verify_voice):
        self.verify = verify_voice

    def reg(self, suffix="a"):
        return self.c.post("/v1/devices/register", headers=self.d,
                           json={"token":suffix*64,"environment":"sandbox"})

    def schedule(self, offset=3, key=None):
        return self.c.post("/v1/calls", headers=self.a|({"Idempotency-Key":key} if key else {}),
                           json={"scheduled_at":datetime.fromtimestamp(self.now+offset, timezone.utc).isoformat()})

    def state(self, id):
        return self.c.get(f"/v1/calls/{id}", headers=self.a).json()["state"]

    def test_auth_and_single_enrollment(self):
        self.assertEqual(self.schedule().status_code, 409)
        self.assertEqual(self.c.post("/v1/calls", headers=self.d, json={}).status_code, 401)
        self.assertEqual(self.c.post("/v1/devices/register", headers=self.a,json={}).status_code, 401)
        self.assertEqual(self.reg().status_code, 200)
        self.assertEqual(self.reg().status_code, 200)
        self.assertEqual(self.reg("b").status_code, 409)
        self.assertEqual(self.c.delete("/v1/devices", headers=self.a).status_code, 200)
        self.assertEqual(self.reg("b").status_code, 200)

    def test_schedule_only_bearer(self):
        from dataclasses import replace
        secret = "test-schedule-token-" + "a" * 24
        scoped = create_app(replace(self.settings, schedule=secret), self.push,
                            clock=lambda: self.now, worker=False, live=False)
        headers = {"Authorization": "Bearer " + secret}
        self.reg()
        with TestClient(scoped) as client:
            scheduled = client.post("/v1/calls", headers=headers, json={
                "scheduled_at": datetime.fromtimestamp(self.now+5, timezone.utc).isoformat()
            })
            self.assertEqual(scheduled.status_code, 201)
            id = scheduled.json()["id"]
            self.assertEqual(client.get(f"/v1/calls/{id}", headers=headers).status_code, 401)
            self.assertEqual(client.post(f"/v1/calls/{id}/cancel", headers=headers).status_code, 401)
            self.assertEqual(client.post(f"/v1/calls/{id}/answer", headers=headers).status_code, 401)
            self.assertEqual(client.delete("/v1/devices", headers=headers).status_code, 401)
            self.assertEqual(client.post("/v1/devices/register", headers=headers, json={}).status_code, 401)
        with self.assertRaises(ValueError):
            create_app(replace(self.settings, admin=secret, schedule=secret), self.push, live=False)
        with self.assertRaises(ValueError):
            create_app(replace(self.settings, schedule="too-short"), self.push, live=False)

    def test_full_mock_lifecycle(self):
        self.reg()
        status = self.schedule(key="once")
        self.assertEqual(status.status_code, 201)
        id = status.json()["id"]
        UUID(id)
        self.assertEqual(self.schedule(key="once").json()["id"], id)
        self.assertEqual(self.schedule(offset=4,key="once").status_code, 409)
        self.app.state.tick()
        self.assertFalse(self.push.sent)
        self.assertEqual(self.c.post(f"/v1/calls/{id}/answer", headers=self.d).status_code, 409)
        self.now += 3
        self.app.state.tick()
        self.app.state.tick()
        self.assertEqual(self.state(id), "ringing")
        self.assertEqual(len(self.push.sent), 1)
        self.assertEqual(self.push.sent[0][1], {"aps":{"content-available":1},"call_id":id,"caller_name":"Hermes"})
        result = self.c.post(f"/v1/calls/{id}/answer", headers=self.d)
        self.assertEqual(result.status_code, 200)
        self.assertEqual(result.json()["voice_url"], f"https://example.invalid/voice/{id}")
        token = result.json()["voice_token"]
        self.assertEqual(self.c.post(f"/v1/calls/{id}/answer", headers=self.d).json()["voice_token"], token)
        self.assertTrue(self.verify(id, token))
        with self.assertRaises(HTTPException):
            self.verify(id, "wrong")
        self.assertEqual(self.c.post(f"/v1/calls/{id}/end", headers=self.d).json()["state"], "ended")
        with self.assertRaises(HTTPException):
            self.verify(id, token)

    def test_deadlines_cancel_and_no_send(self):
        self.reg()
        cancelled=self.schedule(20).json()["id"]
        self.c.post(f"/v1/calls/{cancelled}/cancel",headers=self.a)
        missed = self.schedule().json()["id"]
        self.now+=240
        self.app.state.tick()
        self.assertEqual(self.state(missed),"expired")
        self.assertEqual(self.state(cancelled),"cancelled")
        self.assertFalse(self.push.sent)
        id=self.schedule(0).json()["id"]
        self.app.state.tick()
        self.now+=RING_SECONDS
        self.assertEqual(self.c.post(f"/v1/calls/{id}/answer",headers=self.d).status_code,409)
        self.assertEqual(self.state(id),"expired")

    def test_voice_expiry_and_failure(self):
        self.reg()
        self.push.error=PushError("apns_410_Unregistered")
        failed=self.schedule(0).json()["id"]
        self.app.state.tick()
        self.assertEqual(self.c.get(f"/v1/calls/{failed}",headers=self.a).json()["reason"], "apns_410_Unregistered")
        self.push.error=None
        id=self.schedule(0).json()["id"]
        self.app.state.tick()
        token=self.c.post(f"/v1/calls/{id}/answer",headers=self.d).json()["voice_token"]
        self.now+=ACTIVE_SECONDS
        with self.assertRaises(HTTPException):
            self.verify(id,token)
        self.assertEqual(self.state(id),"ended")


class APNSTests(unittest.TestCase):
    def test_mock_transport_uses_voip_headers_and_checked_responses(self):
        import httpx
        from cryptography.hazmat.primitives.asymmetric import ec
        from cryptography.hazmat.primitives import serialization

        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / "ephemeral.p8"
            p.write_bytes(ec.generate_private_key(ec.SECP256R1()).private_bytes(
                serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                serialization.NoEncryption()))
            provider = APNS("testteam", "testkey", str(p), "test.hermes")
            payload = {"aps":{"content-available":1},"call_id": "mock-call","caller_name":"Hermes"}
            token = "a" * 64
            with patch("httpx.Client") as client:
                send = client.return_value.__enter__.return_value.post
                send.return_value = httpx.Response(200)
                self.assertEqual(provider.send({"token":token,"environment":"sandbox"}, payload), "apns_accepted")
                args, kwargs = send.call_args
                self.assertEqual(args, (f"https://api.sandbox.push.apple.com/3/device/{token}",))
                self.assertEqual(kwargs["json"], payload)
                self.assertEqual(client.call_args.kwargs["http2"], True)
                self.assertEqual(kwargs["headers"]["apns-topic"], "test.hermes.voip")
                self.assertEqual(kwargs["headers"]["apns-expiration"], "0")
                self.assertEqual(kwargs["headers"]["apns-push-type"], "voip")
                self.assertTrue(kwargs["headers"]["authorization"].startswith("bearer "))
                send.return_value = httpx.Response(400,json={"reason":"invalid token with private response details"})
                with self.assertRaisesRegex(PushError, "^apns_400_Rejected$"):
                    provider.send({"token":token,"environment":"production"}, payload)
                self.assertEqual(send.call_args.args, (f"https://api.push.apple.com/3/device/{token}",))


if __name__ == "__main__":
    unittest.main()
