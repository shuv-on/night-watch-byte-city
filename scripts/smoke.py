"""End-to-end smoke test against a running Night Watch server.

Checks the paths that matter, in order, and prints one line per check:

    .venv/bin/python scripts/smoke.py
    .venv/bin/python scripts/smoke.py --base http://127.0.0.1:8000

Exit code is 0 when every check passes, 1 otherwise.
"""

from __future__ import annotations

import argparse
import json
import sys
import time
import urllib.error
import urllib.request
import uuid

BASE = "http://127.0.0.1:8000"

GREEN = "\033[32m"
RED = "\033[31m"
DIM = "\033[2m"
RESET = "\033[0m"

results: list[tuple[bool, str, str]] = []


def check(name: str, ok: bool, detail: str = "") -> bool:
    results.append((ok, name, detail))
    mark = f"{GREEN}PASS{RESET}" if ok else f"{RED}FAIL{RESET}"
    line = f"  {mark}  {name}"
    if detail:
        line += f"  {DIM}{detail}{RESET}"
    print(line)
    return ok


def post(base: str, event: dict, timeout: float = 60.0):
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


def customer(cid: str = "C-1") -> dict:
    return {
        "id": cid,
        "segment": "GENERAL",
        "age_band": "26-35",
        "account_age_days": 400,
        "last_active_days": 1,
        "avg_monthly_out": 50000,
        "home_geo": "Dhaka",
    }


def transfer(session_id: str, seq: int, amount: int, ts: str, first_seen=None,
             account_id: str = "A-1", cust: dict | None = None, **extra) -> dict:
    event = {
        "session_id": session_id,
        "seq": seq,
        "type": "TRANSFER",
        "ts": ts,
        "received_at": ts,
        "customer": cust or customer(),
        "account_id": account_id,
        "amount": amount,
        "rail": "NPSB",
        "device_id": "DEV-1",
        "geo": "Dhaka",
        "counterparty": {
            "account_id": "X-771",
            "bank": "Bank",
            "name": "Payee",
            "first_seen": first_seen,
        },
    }
    event.update(extra)
    return event


def start_session(base: str, session_id: str, accounts=None, rules=None,
                  hold_capacity: int = 5, ts: str = "2026-03-01T22:00:00+06:00"):
    event = {
        "session_id": session_id,
        "seq": 1,
        "type": "SESSION_START",
        "ts": ts,
        "received_at": ts,
        "config": {
            "night_start": ts,
            "night_end": "2026-03-02T06:00:00+06:00",
            "hold_capacity_per_hour": hold_capacity,
            "gap_timeout_ms": 1500,
            "accounts": accounts or [
                {"account_id": "A-1", "customer_id": "C-1", "balance": 80000},
            ],
            "rules": rules or {
                "version": "R-1",
                "default": {"decision": "APPROVE", "reason": "NONE"},
                "rules": [],
            },
        },
    }
    return post(base, event)


# --- the checks -------------------------------------------------------------


def check_health(base: str) -> None:
    print("\n1. Health")
    try:
        with urllib.request.urlopen(f"{base.rstrip('/')}/health", timeout=10) as response:
            body = json.loads(response.read())
        check("GET /health -> 200 {status: ok}",
              response.status == 200 and body == {"status": "ok"},
              json.dumps(body))
    except Exception as exc:
        check("GET /health", False, f"{type(exc).__name__}: {exc}")


def check_wrong_method(base: str) -> None:
    print("\n2. Wrong method")
    try:
        urllib.request.urlopen(f"{base.rstrip('/')}/decide", timeout=10)
        check("GET /decide -> 405", False, "it answered 200")
    except urllib.error.HTTPError as exc:
        check("GET /decide -> 405 Method Not Allowed",
              exc.code == 405, f"HTTP {exc.code}")
    except Exception as exc:
        check("GET /decide -> 405", False, f"{type(exc).__name__}: {exc}")


def check_bad_json(base: str) -> None:
    print("\n3. Malformed input")
    request = urllib.request.Request(
        f"{base.rstrip('/')}/decide",
        data=b"{not json",
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(request, timeout=10) as response:
            check("malformed body -> 400 MALFORMED_JSON", False, f"HTTP {response.status}")
    except urllib.error.HTTPError as exc:
        body = json.loads(exc.read())
        check("malformed body -> 400 MALFORMED_JSON",
              exc.code == 400 and body.get("error") == "MALFORMED_JSON",
              f"HTTP {exc.code} {body.get('error')}")
    except Exception as exc:
        check("malformed body", False, f"{type(exc).__name__}: {exc}")

    # A missing required field.
    status, body = post(base, {"session_id": "S-X", "seq": 1, "type": "TRANSFER"})
    check("missing fields -> 400 MISSING_FIELD/INVALID_FIELD",
          status == 400 and "error" in body, f"HTTP {status} {body.get('error')}")

    # An unknown event type.
    status, body = post(base, {
        "session_id": "S-X", "seq": 1, "type": "NOT_A_TYPE",
        "ts": "2026-03-01T22:00:00+06:00", "received_at": "2026-03-01T22:00:00+06:00",
    })
    check("unknown type -> 400 UNKNOWN_TYPE",
          status == 400 and body.get("error") == "UNKNOWN_TYPE",
          f"HTTP {status} {body.get('error')}")

    # An unknown session.
    status, body = post(base, {
        "session_id": "S-NEVER-STARTED", "seq": 1, "type": "TRANSFER",
        "ts": "2026-03-01T22:00:00+06:00", "received_at": "2026-03-01T22:00:00+06:00",
        "customer": customer(), "account_id": "A-1", "amount": 100, "rail": "NPSB",
        "device_id": "DEV-1", "geo": "Dhaka",
        "counterparty": {"account_id": "X-1", "bank": "B", "name": "P", "first_seen": None},
    })
    check("unknown session -> 400 UNKNOWN_SESSION",
          status == 400 and body.get("error") == "UNKNOWN_SESSION",
          f"HTTP {status} {body.get('error')}")


def check_happy_path(base: str) -> None:
    print("\n4. A normal night")
    sid = f"S-SMOKE-{uuid.uuid4().hex[:6]}"
    status, body = start_session(base, sid)
    check("SESSION_START -> 200 ACK",
          status == 200 and body.get("decision") == "ACK",
          f"HTTP {status} {body.get('decision')}")

    status, body = post(base, transfer(sid, 2, 1000, "2026-03-01T22:10:00+06:00"))
    check("TRANSFER -> APPROVE",
          status == 200 and body.get("decision") == "APPROVE",
          f"HTTP {status} {body.get('decision')}")
    check("balance_after is 79000",
          body.get("balance_after") == 79000,
          f"balance_after={body.get('balance_after')}")
    check("the response has the contest's shape",
          set(body.keys()) >= {"decision", "reason_codes", "matched_rules", "actions"},
          f"keys={sorted(body.keys())}")


def check_insufficient_funds(base: str) -> None:
    print("\n5. Insufficient funds")
    sid = f"S-SMOKE-{uuid.uuid4().hex[:6]}"
    start_session(base, sid, accounts=[
        {"account_id": "A-1", "customer_id": "C-1", "balance": 100},
    ])
    status, body = post(base, transfer(sid, 2, 500, "2026-03-01T22:10:00+06:00"))
    check("TRANSFER -> DECLINE INSUFFICIENT_FUNDS",
          status == 200 and body.get("decision") == "DECLINE"
          and "INSUFFICIENT_FUNDS" in body.get("reason_codes", []),
          f"{body.get('decision')} {body.get('reason_codes')}")
    check("the balance did not move",
          body.get("balance_after") == 100,
          f"balance_after={body.get('balance_after')}")


def check_idempotency(base: str) -> None:
    print("\n6. Idempotency")
    sid = f"S-SMOKE-{uuid.uuid4().hex[:6]}"
    start_session(base, sid)
    event = transfer(sid, 2, 1000, "2026-03-01T22:10:00+06:00")

    status_a, body_a = post(base, event)
    status_b, body_b = post(base, event)
    check("the same event twice -> the identical response",
          status_a == status_b == 200 and body_a == body_b,
          f"{status_a}/{status_b}")

    # The same seq with a different payload.
    changed = dict(event)
    changed["amount"] = 9999
    status, body = post(base, changed)
    check("the same seq, different payload -> 409 PAYLOAD_MISMATCH",
          status == 409 and body.get("error") == "PAYLOAD_MISMATCH",
          f"HTTP {status} {body.get('error')}")


def check_out_of_order(base: str) -> None:
    print("\n7. Out-of-order delivery")
    import threading

    sid = f"S-SMOKE-{uuid.uuid4().hex[:6]}"
    start_session(base, sid)

    # seq 4 arrives before seq 3.  Both must land inside the gap timeout
    # (1500 ms) -- otherwise the gap timer gives up on seq 2, moves next_seq
    # past 3, and seq 3 is legitimately stale.
    results: dict[str, tuple] = {}

    def send_late():
        results["seq4"] = post(base, transfer(sid, 4, 400, "2026-03-01T22:30:00+06:00"))

    thread = threading.Thread(target=send_late)
    thread.start()
    time.sleep(0.1)
    status, body = post(base, transfer(sid, 3, 400, "2026-03-01T22:25:00+06:00"))
    thread.join()

    late = results.get("seq4", (None, {}))
    check("seq 3 (sent second) -> 200 APPROVE",
          status == 200 and body.get("decision") == "APPROVE",
          f"HTTP {status} {body.get('decision')}")
    check("seq 4 (sent first) -> 200 APPROVE",
          late[0] == 200 and late[1].get("decision") == "APPROVE",
          f"HTTP {late[0]} {late[1].get('decision')}")
    check("both settled in seq order",
          body.get("balance_after") == 79600 and late[1].get("balance_after") == 79200,
          f"seq3={body.get('balance_after')} seq4={late[1].get('balance_after')}")


def check_duplicate_rules(base: str) -> None:
    print("\n8. A rule compiled by the LLM")
    sid = f"S-SMOKE-{uuid.uuid4().hex[:6]}"
    text = ("If the amount is 25000 Taka or more, decline it as mule activity "
            "and don't check any further rules.")
    rules = {
        "version": "R-1",
        "default": {"decision": "APPROVE", "reason": "NONE"},
        "rules": [{"id": "R-MULE", "priority": 10, "enabled": True, "text": text}],
    }
    start_session(base, sid, accounts=[
        {"account_id": "A-1", "customer_id": "C-1", "balance": 100000},
    ], rules=rules)

    start = time.monotonic()
    status, body = post(base, transfer(sid, 2, 30000, "2026-03-01T22:30:00+06:00"))
    elapsed = time.monotonic() - start
    check("a new rule text compiles and fires",
          status == 200 and body.get("decision") == "DECLINE"
          and "MULE_ACTIVITY" in body.get("reason_codes", [])
          and body.get("matched_rules") == ["R-MULE"],
          f"{body.get('decision')} {body.get('reason_codes')} {body.get('matched_rules')}")
    check("it answered inside the 7 s budget",
          elapsed < 7.0, f"{elapsed:.2f}s")


def check_hold_capacity(base: str) -> None:
    print("\n9. Hold capacity")
    sid = f"S-SMOKE-{uuid.uuid4().hex[:6]}"
    text = ("If the amount is 100 Taka or more, hold it for the analysts as card "
            "testing, and keep checking the rest.")
    rules = {
        "version": "R-1",
        "default": {"decision": "APPROVE", "reason": "NONE"},
        "rules": [{"id": "R-HOLD", "priority": 10, "enabled": True, "text": text}],
    }
    start_session(base, sid, accounts=[
        {"account_id": "A-1", "customer_id": "C-1", "balance": 100000},
    ], rules=rules, hold_capacity=1)

    status, body = post(base, transfer(sid, 2, 500, "2026-03-01T22:30:00+06:00"))
    first = body.get("decision")
    status, body = post(base, transfer(sid, 3, 500, "2026-03-01T22:45:00+06:00"))
    second = body.get("decision")
    check("the first hold fits the bucket",
          first == "HOLD", f"{first}")
    check("the second one overflows -> HOLD_CAPACITY_EXCEEDED",
          second == "APPROVE"
          and "HOLD_CAPACITY_EXCEEDED" in body.get("reason_codes", []),
          f"{second} {body.get('reason_codes')}")


def check_freeze(base: str) -> None:
    print("\n10. Freeze")
    sid = f"S-SMOKE-{uuid.uuid4().hex[:6]}"
    text = ("If the amount is 100 Taka or more, decline it as card testing, freeze "
            "the account, and don't check any further rules.")
    rules = {
        "version": "R-1",
        "default": {"decision": "APPROVE", "reason": "NONE"},
        "rules": [{"id": "R-FRZ", "priority": 10, "enabled": True, "text": text}],
    }
    start_session(base, sid, accounts=[
        {"account_id": "A-1", "customer_id": "C-1", "balance": 1000},
    ], rules=rules)

    status, body = post(base, transfer(sid, 2, 500, "2026-03-01T22:30:00+06:00"))
    check("the freeze action is returned",
          body.get("actions") == [{"type": "FREEZE", "account_id": "A-1"}],
          json.dumps(body.get("actions")))

    # A money-in is still credited on a frozen account.
    status, body = post(base, {
        "session_id": sid, "seq": 3, "type": "SALARY_CREDIT",
        "ts": "2026-03-01T22:35:00+06:00", "received_at": "2026-03-01T22:35:00+06:00",
        "customer": customer(), "account_id": "A-1", "amount": 700,
        "source": "EMPLOYER",
    })
    check("a money-in is still credited on a frozen account",
          status == 200 and body.get("decision") == "APPROVE"
          and body.get("balance_after") == 1700,
          f"{body.get('decision')} balance_after={body.get('balance_after')}")


def check_concurrency(base: str) -> None:
    print("\n11. Concurrency")
    import threading

    sids = [f"S-SMOKE-C-{i}" for i in range(8)]
    for sid in sids:
        start_session(base, sid, accounts=[
            {"account_id": "A-1", "customer_id": "C-1", "balance": 100000},
        ])

    errors: list[str] = []

    def run_night(sid: str) -> None:
        for seq in range(2, 8):
            status, body = post(base, transfer(sid, seq, 100, f"2026-03-01T23:0{seq}:00+06:00"))
            if status != 200 or body.get("decision") != "APPROVE":
                errors.append(f"{sid} seq{seq}: HTTP {status} {body.get('decision')}")

    threads = [threading.Thread(target=run_night, args=(sid,)) for sid in sids]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    check("8 concurrent nights all succeed",
          not errors, "; ".join(errors[:3]) or "48 events, no errors")


def check_timing(base: str) -> None:
    print("\n12. Timing")
    start = time.monotonic()
    for _ in range(10):
        post(base, transfer(f"S-TIMING-{uuid.uuid4().hex[:6]}", 2, 100,
                            "2026-03-01T22:10:00+06:00"))
    elapsed = time.monotonic() - start
    per_call = elapsed / 10
    check("10 requests each answer well inside 7 s",
          per_call < 7.0, f"{per_call * 1000:.0f} ms per request")


def main() -> int:
    parser = argparse.ArgumentParser(description="Night Watch smoke test")
    parser.add_argument("--base", default=BASE, help=f"server URL (default {BASE})")
    args = parser.parse_args()
    base = args.base.rstrip("/")

    print(f"Night Watch smoke test against {base}")

    check_health(base)
    check_wrong_method(base)
    check_bad_json(base)
    check_happy_path(base)
    check_insufficient_funds(base)
    check_idempotency(base)
    check_out_of_order(base)
    check_duplicate_rules(base)
    check_hold_capacity(base)
    check_freeze(base)
    check_concurrency(base)
    check_timing(base)

    failed = [name for ok, name, _ in results if not ok]
    total = len(results)
    print(f"\n{'=' * 60}")
    if failed:
        print(f"{RED}{len(failed)} of {total} checks FAILED{RESET}")
        for name in failed:
            print(f"  - {name}")
        return 1
    print(f"{GREEN}all {total} checks passed{RESET}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
