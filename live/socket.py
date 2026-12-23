"""Native mono PCM16LE transport for iOS. Only the Mac holds the API key."""
import asyncio
import base64
import binascii
from collections import deque
import json
import os
import re
import time
import uuid

from fastapi import HTTPException, WebSocket, WebSocketDisconnect

OPENAI_WS = "wss://api.openai.com/v1/live/sessions"
BYTES_PER_SECOND = 48000
ID = re.compile(r"[A-Za-z0-9_-]{1,128}\Z")


def connector(app):
    mock = getattr(app.state, "live_ws_connect", None)
    if mock is not None:
        return mock
    from websockets.asyncio.client import connect

    class FixedProvider(connect):
        def process_redirect(self, exc):
            return exc  # do not expose credentials to any redirect target

    return FixedProvider


def decode(message):
    if not isinstance(message, str):
        return {}
    try:
        value = json.loads(message)
        return value if isinstance(value, dict) else {}
    except ValueError:
        return {}


def finite_offset(value):
    return type(value) is int and value >= 0


def install_native(app, auth, enabled, reserve, session_config, forward, max_delegations):
    @app.websocket("/v1/voice/{call_id}/socket")
    async def bridge(phone: WebSocket, call_id: str):
        try:
            await auth(call_id, phone)
        except HTTPException:
            await phone.close(code=1008)
            return
        await phone.accept()
        record = None
        error = None
        ending = "Call ended."
        tasks = set()
        delegation_tasks = set()
        try:
            enabled()
            conf = session_config(pcm=True)
            record = reserve(call_id, native=True)
            api_key = os.environ["OPENAI_API_KEY"]
            async with connector(app)(
                OPENAI_WS, additional_headers={"Authorization": "Bearer " + api_key},
                open_timeout=min(8, max(.05, record["expires"] - time.monotonic())),
                close_timeout=1, max_size=131072, max_queue=8, proxy=None,
                compression=None,
            ) as provider:
                write_lock = asyncio.Lock()

                async def send(kind, **fields):
                    async with write_lock:
                        await provider.send(json.dumps({"type": kind, **fields}, ensure_ascii=False))

                transcript = deque(maxlen=160)
                delegated = set()
                last_transcript_end = None
                first_audio_at = None
                total_bytes = 0
                ready_at = None

                async def relay(did, offset):
                    await asyncio.sleep(.3)  # allow late transcript fragments to arrive
                    rows = [row for row in transcript if not finite_offset(offset) or row[0] <= offset]
                    recent = "".join(r[2] for r in rows)[-2400:]
                    cutoff = rows[-1][1] - 12000 if rows else 0
                    latest = "".join(r[2] for r in rows[-25:] if r[1] >= cutoff).strip()[-1200:]
                    if not latest:
                        answer = "Please ask the caller to repeat the request."
                    else:
                        try:
                            await auth(call_id, phone)
                            out = await forward(call_id, did, latest, recent, native=True)
                            answer = out["content"]
                        except HTTPException:
                            answer = "I couldn't check with Hermes. Do not say the requested action was completed."
                    if not record["closed"]:
                        await send("session.commentary.append", event_id=uuid.uuid4().hex,
                                   delegation_id=did, content=answer)

                def forget(task):
                    delegation_tasks.discard(task)
                    if not task.cancelled():
                        task.exception()  # suppress traceback and retain no private request data

                async def from_provider():
                    nonlocal last_transcript_end, ready_at
                    async for raw in provider:
                        event = decode(raw)
                        kind = event.get("type")
                        if kind == "session.started" and not record["ready"]:
                            await auth(call_id, phone)
                            if record["closed"]:
                                return "Call ended."
                            record["ready"] = True
                            ready_at = time.monotonic()
                            await phone.send_json({"type": "ready"})
                        elif kind == "session.closed":
                            return "The voice session ended."
                        elif kind == "error":
                            # A rejected optional context append needn't drop audio. A session-level
                            # error or startup rejection does terminate the call.
                            if not record["ready"] or not event.get("client_event_id"):
                                raise RuntimeError("Provider rejected the live session")
                        elif kind == "session.output_audio.delta" and record["ready"]:
                            delta = event.get("delta")
                            if not isinstance(delta, str):
                                continue
                            try:
                                chunk = base64.b64decode(delta, validate=True)
                            except (ValueError, binascii.Error):
                                continue
                            if chunk and len(chunk) % 2 == 0:
                                await phone.send_bytes(chunk)
                        elif kind == "session.input_transcript.delta":
                            delta, start, end = event.get("delta"), event.get("start_ms"), event.get("end_ms")
                            if not isinstance(delta, str) or not finite_offset(start) or not finite_offset(end) or end < start:
                                continue
                            transcript.append((start, end, delta[:1200]))
                            # GPT-Live's primary WS does not expose a VAD/queue-clear event.
                            # New caller speech detected by the transcript is a conservative
                            # fallback to flush device playback once per speaking segment.
                            if record["ready"] and delta.strip() and (last_transcript_end is None or start - last_transcript_end >= 450):
                                await phone.send_json({"type": "clear"})
                            last_transcript_end = max(last_transcript_end or 0, end)
                        elif kind == "session.delegation.created" and "delegation" in conf:
                            delegation = event.get("delegation")
                            if not isinstance(delegation, dict):
                                continue
                            did = delegation.get("id")
                            if not isinstance(did, str) or not ID.fullmatch(did) or did in delegated:
                                continue
                            if len(delegated) >= max_delegations:
                                continue
                            delegated.add(did)
                            await send("session.thinking.append", event_id=uuid.uuid4().hex, delegation_id=did, content="")
                            task = asyncio.create_task(relay(did, delegation.get("offset_ms")))
                            delegation_tasks.add(task)
                            task.add_done_callback(forget)
                    return "The voice connection closed."

                async def from_phone():
                    nonlocal first_audio_at, total_bytes
                    while True:
                        event = await phone.receive()
                        if event["type"] == "websocket.disconnect":
                            return "Call ended."
                        if event.get("text") is not None:
                            if len(event["text"]) <= 128 and decode(event["text"]).get("type") == "end":
                                return "Call ended."
                            raise RuntimeError("Invalid call control")
                        chunk = event.get("bytes", b"")
                        if not record["ready"] or record["closed"]:
                            continue
                        if not chunk or len(chunk) > 9600 or len(chunk) % 2:
                            raise RuntimeError("Invalid microphone frame")
                        now = time.monotonic()
                        first_audio_at = first_audio_at or now
                        total_bytes += len(chunk)
                        if total_bytes > BYTES_PER_SECOND * (now - first_audio_at + 2):
                            raise RuntimeError("Microphone rate exceeded")
                        await send("session.input_audio.append", audio=base64.b64encode(chunk).decode("ascii"))

                async def guard():
                    while True:
                        now = time.monotonic()
                        if record["closed"]:
                            return "Call ended."
                        if now >= record["expires"]:
                            return "Call reached its time limit."
                        if not ready_at and now - record["started"] > 15:
                            raise RuntimeError("Voice startup timed out")
                        try:
                            await auth(call_id, phone)
                        except HTTPException:
                            return "The call is no longer authorized."
                        await asyncio.sleep(min(1, record["expires"] - now))

                try:
                    await send("session.start", event_id=uuid.uuid4().hex, session=conf)
                    tasks = {asyncio.create_task(coro()) for coro in (from_provider, from_phone, guard)}
                    done, _ = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
                    for task in done:
                        ending = task.result()
                finally:
                    record["closed"] = True
                    for task in (pending := tasks | delegation_tasks):
                        task.cancel()
                    if pending:
                        await asyncio.gather(*pending, return_exceptions=True)
                    if record["ready"]:
                        try:
                            async with asyncio.timeout(.5):
                                await send("session.close", event_id=uuid.uuid4().hex)
                        except Exception:
                            pass
        except HTTPException as exc:
            error = str(exc.detail)
        except WebSocketDisconnect:
            pass
        except Exception:
            error = "The live voice connection could not continue."
        finally:
            if record:
                record["closed"] = True
            try:
                await phone.send_json({"type": "error" if error else "ended", "message": error or ending})
                await phone.close(code=1011 if error else 1000)
            except (RuntimeError, WebSocketDisconnect, OSError):
                pass
