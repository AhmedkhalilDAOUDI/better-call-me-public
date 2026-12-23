"""A narrow slash command, not an agent terminal or an arbitrary dialer."""
from pathlib import Path
import re
import subprocess
import sys

PROFILE = Path(__file__).resolve().parents[2]

def owner_id():
    allowed = {}
    with (PROFILE / ".env").open(encoding="utf-8") as f:
        for line in f:
            m = re.fullmatch(r"\s*(?:export\s+)?(TELEGRAM_HOME_CHANNEL|TELEGRAM_ALLOWED_USERS)\s*=\s*(['\"]?)(\d+)\2\s*", line.strip())
            if m:
                allowed.setdefault(m[1], set()).add(m[3])
    ids = allowed.get("TELEGRAM_HOME_CHANNEL", set())
    if len(ids) == 1 and ids == allowed.get("TELEGRAM_ALLOWED_USERS", set()):
        return next(iter(ids))
    return None

def ringme(raw_args, *, source=None, platform=None):
    try:
        owner = owner_id()
    except OSError:
        owner = None
    if not (owner and platform == "telegram" and source
            and getattr(getattr(source, "platform", None), "value", None) == "telegram"
            and getattr(source, "chat_type", None) == "dm"
            and str(getattr(source, "chat_id", "")) == owner
            and str(getattr(source, "user_id", "")) == owner
            and getattr(source, "profile", None) in (None, "sonia")
            and not getattr(source, "is_bot", False)
            and not getattr(source, "shared_session", False)):
        return "This command is only available in the owner’s private Sonia chat."
    arg = raw_args.strip()
    if arg not in ("", "check"):
        return "Use /ringme to call or /ringme check to check without dialing."
    mode = "--check" if arg == "check" else "--call-now"
    script = PROFILE / "bin" / "sonia-linphone-call"
    try:
        response = subprocess.run([sys.executable, str(script), mode],
                                  capture_output=True, text=True, timeout=30, check=False)
    except (OSError, subprocess.TimeoutExpired):
        return "I couldn’t verify the handoff to Linphone. I won’t retry automatically."
    if response.returncode == 0:
        if mode == "--check":
            return "Ready on the Mac. No call placed."
        return "I sent one call to Linphone. I can’t confirm your iPhone rang from here."
    if "last two minutes" in response.stderr:
        return "A call was attempted in the last two minutes. No second call was sent."
    return "Linphone wasn’t ready or the handoff failed. I won’t retry automatically."

def register(ctx):
    ctx.register_command("ringme", ringme, "Place one private Linphone call to the owner")
