#!/usr/bin/env python3
"""Private operator CLI; never prints caller credentials or voice tokens."""
import argparse
import datetime as dt
import json
import os
import sys
import urllib.error
import urllib.parse
import urllib.request
import uuid


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--url", default=os.environ.get("HERMES_CALLS_URL", "http://127.0.0.1:8877"))
    subs = p.add_subparsers(dest="command", required=True)
    plan = subs.add_parser("schedule")
    time = plan.add_mutually_exclusive_group(required=True)
    time.add_argument("--in-seconds", type=int)
    time.add_argument("--at", help="ISO 8601 timestamp with explicit timezone offset")
    plan.add_argument("--key", default=None, help="Optional idempotency key; reuse on any retry")
    for name in ("status", "cancel"):
        subs.add_parser(name).add_argument("id", type=uuid.UUID)
    args = p.parse_args()
    base = urllib.parse.urlsplit(args.url)
    if (base.scheme != "https" and not (base.scheme == "http" and base.hostname in
            {"localhost", "127.0.0.1", "::1"})) or not base.hostname or base.username or base.password or base.query or base.fragment:
        p.error("the service URL must use HTTPS (HTTP is permitted only for loopback)")
    token = os.getenv("HERMES_CALLS_ADMIN_TOKEN")
    if args.command == "schedule":
        token = os.getenv("HERMES_CALLS_SCHEDULE_TOKEN") or token
    if not token:
        p.error("set the appropriate scheduler or administrator token in your shell; do not paste it in chat")
    headers = {"Authorization": "Bearer " + token, "Accept": "application/json"}
    payload = None
    if args.command == "schedule":
        if args.in_seconds is not None:
            if not 1 <= args.in_seconds <= 86400:
                p.error("--in-seconds must be between 1 and 86400")
            when = dt.datetime.now(dt.timezone.utc) + dt.timedelta(seconds=args.in_seconds)
        else:
            try:
                when = dt.datetime.fromisoformat(args.at)
            except ValueError:
                p.error("--at must be an ISO timestamp with timezone offset")
            if when.utcoffset() is None:
                p.error("--at needs an explicit UTC offset")
        path, method = "/v1/calls", "POST"
        payload = json.dumps({"scheduled_at": when.isoformat(), "caller_name": "Hermes"}).encode()
        headers["Content-Type"] = "application/json"
        headers["Idempotency-Key"] = args.key or str(uuid.uuid4())
        print("Scheduled request:", when.isoformat(), "idempotency key:", headers["Idempotency-Key"], file=sys.stderr)
    else:
        path = "/v1/calls/" + str(args.id) + ("/cancel" if args.command == "cancel" else "")
        method = "POST" if args.command == "cancel" else "GET"
    request = urllib.request.Request(args.url.rstrip("/") + path, method=method, data=payload, headers=headers)
    class NoRedirect(urllib.request.HTTPRedirectHandler):
        def redirect_request(self, req, fp, code, msg, hdrs, newurl):
            return None
    try:
        with urllib.request.build_opener(NoRedirect()).open(request, timeout=12) as response:
            result = json.load(response)
        if isinstance(result, dict):
            result = {k: result[k] for k in ("id", "call_id", "status", "state", "reason", "scheduled_at",
                       "caller_name", "error", "detail", "push_mode", "expires_at") if k in result}
        print(json.dumps(result, indent=2))
    except (urllib.error.URLError, TimeoutError, ValueError) as exc:
        print("Request not confirmed:", type(exc).__name__,
              getattr(exc, "code", ""), "Check status before retrying.", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
