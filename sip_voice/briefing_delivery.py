"""Durable at-most-once attempt ledger. No provider or phone access."""
import contextlib
import fcntl
import json
import os
import re
from pathlib import Path

from errors import Shown

VALID_ID = re.compile(r"[A-Za-z0-9_-]{1,64}\Z")


@contextlib.contextmanager
def available_voice(state):
    # Same lock as conversation.active_call(). A persistent inbound listener may own
    # it while listening. Do not disable it or retry automatically.
    with state.with_name("sonia-active-call.lock").open("a") as state_lock:
        try:
            fcntl.flock(state_lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise Shown("Sonia is already listening or on a call. Nothing was dialed.") from None
        yield


def reserve(state, attempt_id):
    if not VALID_ID.fullmatch(attempt_id or ""):
        raise Shown("Use a valid briefing attempt ID.")
    root = state.with_name("sonia-briefing-attempts")
    root.mkdir(mode=0o700, exist_ok=True)
    if root.is_symlink() or root.stat().st_mode & 0o077:
        raise Shown("Briefing attempt directory must be private.")
    entry = root / (attempt_id + ".json")
    try:
        fd = os.open(entry, os.O_WRONLY | os.O_NOFOLLOW | os.O_CREAT | os.O_EXCL, 0o600)
    except FileExistsError:
        raise Shown("Briefing attempt already exists. No automatic retry.") from None
    with os.fdopen(fd, "w") as file:
        json.dump({"outcome":"started_unconfirmed"}, file)
        file.flush()
        os.fsync(file.fileno())
    dir_fd = os.open(root, os.O_RDONLY)
    try:
        os.fsync(dir_fd)
    finally:
        os.close(dir_fd)
    return entry


def finalize(entry: Path, *, returncode, stdout):
    records = [line for line in stdout.splitlines() if line.startswith("Playback result=")]
    complete = returncode == 0 and len(records) == 1 and records[0].startswith("Playback result=complete ") and " eof=1 " in records[0]
    outcome = "local_playback_complete_remote_unverified" if complete else "attempt_ended_remote_unverified"
    return record(entry, outcome)


def record(entry: Path, outcome):
    temp = entry.with_suffix(".pending")
    # The original reservation survives process interruption and continues to block retries.
    fd = os.open(temp, os.O_WRONLY | os.O_NOFOLLOW | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "w") as file:
        json.dump({"outcome":outcome}, file)
        file.flush()
        os.fsync(file.fileno())
    os.replace(temp, entry)
    return outcome
