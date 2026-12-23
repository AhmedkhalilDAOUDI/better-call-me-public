"""One-device VoIP push provider. No contact list, broadcast, or retries."""
import os
import time
from dataclasses import dataclass
from pathlib import Path
from uuid import uuid4


class MockPush:
    def send(self, device, payload):
        return "mock"


@dataclass
class APNS:
    team: str
    key_id: str
    key_path: str
    bundle: str

    @classmethod
    def from_environment(cls):
        return cls(*(os.environ[key] for key in (
            "APNS_TEAM_ID", "APNS_KEY_ID", "APNS_KEY_PATH", "APNS_BUNDLE_ID"
        )))

    def send(self, device, payload):
        import httpx
        import jwt

        host = ("api.sandbox.push.apple.com" if device["environment"] == "sandbox"
                else "api.push.apple.com")
        headers = {
            "authorization": "bearer " + jwt.encode(
                {"iss": self.team, "iat": int(time.time())},
                Path(self.key_path).read_bytes(), algorithm="ES256",
                headers={"kid": self.key_id},
            ),
            "apns-topic": self.bundle + ".voip",
            "apns-push-type": "voip",
            "apns-priority": "10",
            "apns-expiration": "0",
            "apns-id": str(uuid4()),
        }
        with httpx.Client(http2=True, timeout=10) as client:
            r = client.post(f"https://{host}/3/device/{device['token']}",
                            headers=headers, json=payload)
        if r.status_code == 200:
            return "apns_accepted"
        # Do not echo arbitrary gateway response text or credential-bearing URLs.
        try:
            reason = r.json().get("reason", "")
        except (ValueError, AttributeError):
            reason = ""
        reason = reason if isinstance(reason, str) and reason.isascii() and reason.isalnum() and len(reason) <= 60 else "Rejected"
        raise PushError(f"apns_{r.status_code}_{reason}")


class PushError(Exception):
    pass
