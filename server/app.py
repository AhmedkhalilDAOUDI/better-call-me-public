"""Hermes Calls. Start with uvicorn server.app:app (one worker)."""
import asyncio
import hashlib
import hmac
import logging
import os
import secrets
import time
from contextlib import asynccontextmanager, suppress
from dataclasses import dataclass, field
from datetime import datetime, timezone
from importlib import import_module
from pathlib import Path
from typing import Literal
from uuid import UUID, uuid4

from fastapi import Depends, FastAPI, Header, HTTPException
from pydantic import BaseModel, ConfigDict, Field

from .push import APNS, MockPush, PushError
from .store import Store

RING_SECONDS = 40
ACTIVE_SECONDS = 1800
MAX_DUE_LATENESS = 60
MAX_HORIZON = 7 * 86400
MAX_SCHEDULED = 10
log = logging.getLogger(__name__)


@dataclass(frozen=True)
class Settings:
    admin: str = field(repr=False)
    device: str = field(repr=False)
    base_url: str = "https://localhost:8443"
    db: str = "hermes-calls.sqlite"
    push_mode: str = "mock"
    schedule: str = field(default="", repr=False)

    @classmethod
    def from_environment(cls):
        return cls(os.getenv("HERMES_CALLS_ADMIN_TOKEN", ""),
                   os.getenv("HERMES_CALLS_DEVICE_TOKEN", ""),
                   os.getenv("HERMES_CALLS_BASE_URL", "https://localhost:8443"),
                   os.getenv("HERMES_CALLS_DB", "hermes-calls.sqlite"),
                   os.getenv("HERMES_CALLS_PUSH_MODE", "mock"),
                   os.getenv("HERMES_CALLS_SCHEDULE_TOKEN", ""))

    def validate(self):
        from urllib.parse import urlsplit
        parsed = urlsplit(self.base_url)
        if (parsed.scheme != "https" or not parsed.hostname or parsed.username or
                parsed.path not in ("", "/") or parsed.query or parsed.fragment):
            raise ValueError("HERMES_CALLS_BASE_URL must be an HTTPS origin")
        if self.push_mode not in {"mock", "apns"}:
            raise ValueError("HERMES_CALLS_PUSH_MODE must be mock or apns")
        if self.schedule and (len(self.schedule) < 32 or self.schedule in {self.admin, self.device}):
            raise ValueError("HERMES_CALLS_SCHEDULE_TOKEN must be distinct and 32+ characters")
        if self.push_mode == "apns" and (len(self.admin) < 32 or len(self.device) < 32 or self.admin == self.device):
            raise ValueError("APNs requires distinct admin and device secrets, 32+ characters each")


class Register(BaseModel):
    model_config = ConfigDict(extra="forbid")
    token: str = Field(min_length=16, max_length=512, pattern=r"^[0-9a-fA-F]+$")
    environment: Literal["sandbox", "production"]


class Schedule(BaseModel):
    model_config = ConfigDict(extra="forbid")
    scheduled_at: datetime
    caller_name: str = Field(default="Hermes", min_length=1, max_length=48)


def compare(a: str, b: str):
    return hmac.compare_digest(a.encode("utf-8"), b.encode("utf-8"))


def public(row):
    return {"id": row["id"], "caller_name": row["caller_name"],
            "scheduled_at": datetime.fromtimestamp(row["scheduled_at"], timezone.utc).isoformat(),
            "state": row["state"], "reason": row["reason"]}


def reap(db, now):
    db.execute("UPDATE calls SET state='expired', reason='missed_schedule' WHERE state='scheduled' AND scheduled_at<=?",
               (now - MAX_DUE_LATENESS,))
    db.execute("UPDATE calls SET state='expired', reason='no_answer' WHERE state='ringing' AND ring_expires<=?", (now,))
    db.execute("UPDATE calls SET state='ended', reason='session_timeout', voice_nonce=NULL WHERE state='answered' AND voice_expires<=?", (now,))


def create_app(settings=None, provider=None, *, clock=time.time, worker=True, live=True):
    settings = settings or Settings.from_environment()
    settings.validate()
    provider = provider or (APNS.from_environment() if settings.push_mode == "apns" else MockPush())
    store = None

    def dbstore():
        nonlocal store
        if store is None:
            if not Path(settings.db).exists():
                fd = os.open(settings.db, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
                os.close(fd)
            store = Store(settings.db)
        return store

    def auth(*secrets):
        def check(authorization: str | None = Header(default=None)):
            if not authorization or not authorization.startswith("Bearer ") or not any(
                secret and compare(authorization[7:], secret) for secret in secrets
            ):
                raise HTTPException(401, "Invalid bearer", headers={"WWW-Authenticate": "Bearer"})
        return check

    admin_secret = settings.admin if not compare(settings.admin, settings.device) else ""
    admin = auth(admin_secret)
    scheduler = auth(admin_secret, settings.schedule)
    client = auth(settings.device if not compare(settings.admin, settings.device) else "")

    def get(db, id):
        id = str(id)
        row = db.execute("SELECT * FROM calls WHERE id=?", (id,)).fetchone()
        if row is None:
            raise HTTPException(404, "Call not found")
        return row

    def voice_token(row):
        return hmac.new(settings.device.encode(), f"voice:{row['id']}:{row['voice_nonce']}".encode(), hashlib.sha256).hexdigest()

    # Called on every newly opened WebSocket. Live relay should separately enforce its
    # session timeout and terminate on voice token revocation / termination.
    def verify_voice(call_id, token):
        with dbstore().write() as db:
            row = get(db, call_id)
            if (not token or not settings.device or row["state"] != "answered" or
                    row["voice_expires"] <= clock() or not compare(voice_token(row), token)):
                raise HTTPException(401, "Call voice token is not active")
        return True

    def tick():
        now = int(clock())
        with dbstore().write() as db:
            reap(db, now)
            if db.execute("SELECT 1 FROM calls WHERE state IN ('ringing','answered') LIMIT 1").fetchone():
                return
            row = db.execute("SELECT * FROM calls WHERE state='scheduled' AND scheduled_at<=? ORDER BY scheduled_at,id LIMIT 1",
                             (now,)).fetchone()
            if not row:
                return
            device = db.execute("SELECT token, environment FROM device WHERE singleton=1").fetchone()
            if not device:
                db.execute("UPDATE calls SET state='failed', reason='no_device' WHERE id=?", (row["id"],))
                return
            db.execute("UPDATE calls SET state='ringing', ring_expires=? WHERE id=?", (now + RING_SECONDS, row["id"]))
        try:
            reason = provider.send(device, {"aps": {"content-available": 1},
                                            "call_id": row["id"], "caller_name": row["caller_name"]})
            state = "ringing"
        except PushError as e:
            reason, state = str(e), "failed"
        except Exception:
            reason, state = "push_transport_error", "failed"
        with dbstore().write() as db:
            db.execute("UPDATE calls SET state=?,reason=? WHERE id=? AND state='ringing'", (state, reason, row["id"]))

    async def run_worker():
        while True:
            try:
                await asyncio.to_thread(tick)
            except Exception as exc:
                # Do not print exception contents that could include environment data.
                log.error("Hermes scheduler tick failed: %s", type(exc).__name__)
            await asyncio.sleep(1)

    @asynccontextmanager
    async def lifespan(_app):
        dbstore()
        task = asyncio.create_task(run_worker()) if worker else None
        try:
            yield
        finally:
            if task is not None:
                task.cancel()
                with suppress(asyncio.CancelledError):
                    await task

    app = FastAPI(title="Hermes Calls", lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)
    app.state.tick = tick

    @app.get("/health")
    def health():
        return {"status": "ok", "push_mode": settings.push_mode, "ready": bool(settings.admin and settings.device and settings.admin != settings.device)}

    @app.post("/v1/devices/register", dependencies=[Depends(client)])
    def register(body: Register):
        with dbstore().write() as db:
            previous = db.execute("SELECT * FROM device").fetchone()
            if previous and (previous["token"] != body.token.lower() or previous["environment"] != body.environment):
                # A different enrollment requires an explicit admin unenroll first.
                raise HTTPException(409, "A device is already enrolled; have the admin remove it first")
            db.execute("INSERT OR IGNORE INTO device VALUES(1,?,?)", (body.token.lower(), body.environment))
        return {"registered": True}

    @app.delete("/v1/devices", dependencies=[Depends(admin)])
    def unenroll():
        with dbstore().write() as db:
            db.execute("DELETE FROM device")
            db.execute("UPDATE calls SET state='cancelled',reason='device_unenrolled',voice_nonce=NULL WHERE state IN ('scheduled','ringing','answered')")
        return {"registered": False}

    @app.post("/v1/calls", status_code=201, dependencies=[Depends(scheduler)])
    def schedule(body: Schedule, idempotency_key: str | None = Header(default=None, max_length=128)):
        if body.scheduled_at.tzinfo is None or body.scheduled_at.utcoffset() is None:
            raise HTTPException(422, "scheduled_at must include a timezone")
        try:
            start = int(body.scheduled_at.timestamp())
        except (ValueError, OverflowError, OSError):
            raise HTTPException(422, "Invalid scheduled_at")
        now = int(clock())
        name = body.caller_name.strip()
        if not name or any(ord(ch) < 32 or ord(ch) == 127 for ch in name):
            raise HTTPException(422, "Invalid caller name")
        with dbstore().write() as db:
            if idempotency_key:
                existing = db.execute("SELECT * FROM calls WHERE idempotency_key=?", (idempotency_key,)).fetchone()
                if existing:
                    if (existing["scheduled_at"], existing["caller_name"]) != (start, name):
                        raise HTTPException(409, "Idempotency key in use for a different request")
                    return public(existing)
            if not now - 5 <= start <= now + MAX_HORIZON:
                raise HTTPException(422, "Schedule within the next 7 days")
            reap(db, now)
            if not db.execute("SELECT 1 FROM device").fetchone():
                raise HTTPException(409, "No device is enrolled")
            if db.execute("SELECT COUNT(*) FROM calls WHERE state='scheduled'").fetchone()[0] >= MAX_SCHEDULED:
                raise HTTPException(409, "Schedule is full")
            id = str(uuid4())
            db.execute("INSERT INTO calls(id,idempotency_key,scheduled_at,caller_name,state) VALUES(?,?,?,?,'scheduled')",
                       (id, idempotency_key, start, name))
            return public(get(db, id))

    @app.get("/v1/calls/{id}", dependencies=[Depends(admin)])
    def state(id: UUID):
        with dbstore().write() as db:
            reap(db, int(clock()))
            return public(get(db, id))

    @app.post("/v1/calls/{id}/cancel", dependencies=[Depends(admin)])
    def cancel(id: UUID):
        with dbstore().write() as db:
            db.execute("UPDATE calls SET state='cancelled',reason='admin_cancelled',voice_nonce=NULL WHERE id=? AND state IN ('scheduled','ringing','answered')", (str(id),))
            return public(get(db, id))

    @app.post("/v1/calls/{id}/answer", dependencies=[Depends(client)])
    def answer(id: UUID):
        now = int(clock())
        with dbstore().write() as db:
            row = get(db, id)
            if row["state"] == "ringing" and row["ring_expires"] > now:
                db.execute("UPDATE calls SET state='answered', voice_expires=?, voice_nonce=? WHERE id=?",
                           (now + ACTIVE_SECONDS, secrets.token_hex(16), str(id)))
                row = get(db, id)
            if row["state"] != "answered" or row["voice_expires"] <= now:
                raise HTTPException(409, "Call is not answerable")
            return {"id": str(id), "voice_token": voice_token(row),
                    "voice_url": f"{settings.base_url.rstrip('/')}/voice/{id}"}

    @app.post("/v1/calls/{id}/end", dependencies=[Depends(client)])
    def end(id: UUID):
        with dbstore().write() as db:
            row = get(db, id)
            if row["state"] in {"ringing", "answered"}:
                db.execute("UPDATE calls SET state='ended', reason='device_ended', voice_nonce=NULL WHERE id=?", (str(id),))
            return public(get(db, id))

    if live:
        try:
            routes = import_module("live.routes")
        except ModuleNotFoundError as exc:
            if exc.name not in {"live", "live.routes"}:
                raise
        else:
            routes.install(app, verify_voice)
    return app


app = create_app()
