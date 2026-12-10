"""Send one event to a running Night Watch server and print the response.

Usage:

    # a built-in example
    .venv/bin/python scripts/send.py session_start
    .venv/bin/python scripts/send.py transfer
    .venv/bin/python scripts/send.py login
    .venv/bin/python scripts/send.py sim_swap
    .venv/bin/python scripts/send.py health

    # chain events into one session
    .venv/bin/python scripts/send.py session_start --session S-1
    .venv/bin/python scripts/send.py transfer --session S-1

    # your own JSON (from a file or a heredoc)
    .venv/bin/python scripts/send.py --file event.json
    cat event.json | .venv/bin/python scripts/send.py --stdin

    # against another host
    .venv/bin/python scripts/send.py transfer --base http://127.0.0.1:9000
"""

from __future__ import annotations

import argparse
import json
import sys
import urllib.error
import urllib.request
import uuid

DEFAULT_BASE = "http://127.0.0.1:8000"

#: Ready-made events, so a first request needs no JSON at all.
EXAMPLES: dict[str, dict] = {
    "session_start": {
        "session_id": "S-DEMO",
        "seq": 1,
        "type": "SESSION_START",
        "ts": "2026-03-01T22:00:00+06:00",
        "received_at": "2026-03-01T22:00:00+06:00",
        "config": {
            "night_start": "2026-03-01T22:00:00+06:00",
            "night_end": "2026-03-02T06:00:00+06:00",
            "hold_capacity_per_hour": 5,
            "gap_timeout_ms": 1500,
            "accounts": [
                {"account_id": "A-1", "customer_id": "C-1", "balance": 80000},
            ],
            "rules": {
                "version": "R-1",
                "default": {"decision": "APPROVE", "reason": "NONE"},
                "rules": [],
            },
        },
    },
    "transfer": {
        "session_id": "S-DEMO",
        "seq": 2,
        "type": "TRANSFER",
        "ts": "2026-03-01T22:30:00+06:00",
        "received_at": "2026-03-01T22:30:00+06:00",
        "customer": {
            "id": "C-1",
            "segment": "GENERAL",
            "age_band": "26-35",
            "account_age_days": 400,
            "last_active_days": 1,
            "avg_monthly_out": 50000,
            "home_geo": "Dhaka",
        },
        "account_id": "A-1",
        "amount": 30000,
        "rail": "NPSB",
        "device_id": "DEV-1",
        "geo": "Dhaka",
        "counterparty": {
            "account_id": "X-771",
            "bank": "Bank",
            "name": "Payee",
            "first_seen": None,
        },
    },
    "login": {
        "session_id": "S-DEMO",
        "seq": 3,
        "type": "LOGIN",
        "ts": "2026-03-01T22:10:00+06:00",
        "received_at": "2026-03-01T22:10:00+06:00",
        "customer": {
            "id": "C-1",
            "segment": "GENERAL",
            "age_band": "26-35",
            "account_age_days": 400,
            "last_active_days": 1,
            "avg_monthly_out": 50000,
            "home_geo": "Dhaka",
        },
        "device_id": "DEV-1",
        "geo": "Dhaka",
        "success": False,
    },
    "sim_swap": {
        "session_id": "S-DEMO",
        "seq": 4,
        "type": "SIM_SWAP",
        "ts": "2026-03-01T22:20:00+06:00",
        "received_at": "2026-03-01T22:20:00+06:00",
        "customer": {
            "id": "C-1",
            "segment": "GENERAL",
            "age_band": "26-35",
            "account_age_days": 400,
            "last_active_days": 1,
            "avg_monthly_out": 50000,
            "home_geo": "Dhaka",
        },
    },
    "health": {
        "_health": True,
    },
}


def post_event(base: str, event: dict, timeout: float = 60.0) -> tuple[int, object]:
    """POST one event and return the status code and the parsed body."""
    request = urllib.request.Request(
        f"{base.rstrip('/')}/decide",
        data=json.dumps(event).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            return response.status, json.loads(response.read())
    except urllib.error.HTTPError as exc:
        body = exc.read()
        try:
            return exc.code, json.loads(body)
        except ValueError:
            return exc.code, body.decode("utf-8", "replace")


def get_health(base: str, timeout: float = 10.0) -> tuple[int, object]:
    request = urllib.request.Request(f"{base.rstrip('/')}/health", method="GET")
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            return response.status, json.loads(response.read())
    except urllib.error.HTTPError as exc:
        return exc.code, exc.read().decode("utf-8", "replace")


def load_event(args) -> dict:
    if args.file:
        return json.loads(open(args.file, encoding="utf-8").read())
    if args.stdin:
        raw = sys.stdin.read().strip()
        if raw:
            return json.loads(raw)
        raise SystemExit("--stdin was given but nothing was piped in")
    if args.example:
        if args.example not in EXAMPLES:
            names = ", ".join(sorted(n for n in EXAMPLES if n != "health"))
            raise SystemExit(f"unknown example {args.example!r}; try one of: {names}")
        return EXAMPLES[args.example]
    raise SystemExit("give an example name, --file PATH, or pipe JSON on stdin")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "example",
        nargs="?",
        help="session_start | transfer | login | sim_swap | health",
    )
    parser.add_argument("--base", default=DEFAULT_BASE, help=f"server URL (default {DEFAULT_BASE})")
    parser.add_argument("--file", help="read the event JSON from a file")
    parser.add_argument("--stdin", action="store_true", help="read the event JSON from stdin")
    parser.add_argument("--raw", action="store_true", help="print the raw response body")
    parser.add_argument(
        "--session",
        help="the session id to use (default: a fresh one for each run)",
    )
    args = parser.parse_args()

    if args.example == "health" and not (args.file or args.stdin):
        status, body = get_health(args.base)
        print(f"HTTP {status}")
        print(body if args.raw else json.dumps(body, indent=2))
        return 0 if status == 200 else 1

    event = load_event(args)
    if args.session:
        event["session_id"] = args.session
    elif args.example and not (args.file or args.stdin):
        # A fresh session id, so the example can be run again and again.
        event["session_id"] = f"S-{uuid.uuid4().hex[:8]}"
    status, body = post_event(args.base, event)
    print(f"HTTP {status}")
    print(body if args.raw else json.dumps(body, indent=2, sort_keys=True))
    return 0 if 200 <= status < 300 else 1


if __name__ == "__main__":
    raise SystemExit(main())
