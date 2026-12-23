"""Exercise the actual scheduler-to-voice integration with no paid calls."""
from datetime import datetime, timezone
import tempfile
from pathlib import Path
import unittest
from unittest.mock import patch

from fastapi.testclient import TestClient
from server.app import Settings, create_app
from server.push import MockPush


class Integration(unittest.TestCase):
    @patch.dict("os.environ", {"HERMES_CALLS_LIVE_ENABLED": "0"})
    def test_scheduled_ring_answer_view_and_revoke(self):
        with tempfile.TemporaryDirectory() as tmp:
            now = 1_800_000_000
            config = Settings("admin-unit-test", "device-unit-test", "https://example.invalid", str(Path(tmp) / "test.sqlite"))
            app = create_app(config, MockPush(), clock=lambda: now, worker=False)
            with TestClient(app) as c:
                admin = {"Authorization": "Bearer admin-unit-test"}
                device = {"Authorization": "Bearer device-unit-test"}
                self.assertEqual(c.post("/v1/devices/register", headers=device, json={
                    "token": "a" * 64, "environment": "sandbox"
                }).status_code, 200)
                plan = c.post("/v1/calls", headers=admin, json={
                    "scheduled_at": datetime.fromtimestamp(now + 3, timezone.utc).isoformat()
                })
                self.assertEqual(plan.status_code, 201, plan.text)
                cid = plan.json()["id"]
                now += 3
                app.state.tick()
                self.assertEqual(c.get(f"/v1/calls/{cid}", headers=admin).json()["reason"], "mock")
                answer = c.post(f"/v1/calls/{cid}/answer", headers=device)
                self.assertEqual(answer.status_code, 200)
                voice = {"Authorization": "Bearer " + answer.json()["voice_token"]}
                self.assertEqual(c.get(f"/voice/{cid}").status_code, 200)
                self.assertEqual(c.post(f"/v1/voice/{cid}/session", headers=voice, json={"sdp": "v=0"}).status_code, 503)
                self.assertEqual(c.post(f"/v1/calls/{cid}/end", headers=device).json()["state"], "ended")
                self.assertEqual(c.post(f"/v1/voice/{cid}/session", headers=voice, json={"sdp": "v=0"}).status_code, 401)
