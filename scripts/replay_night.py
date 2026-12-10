#!/usr/bin/env python3
"""Replay a night file against a running Night Watch instance.

Usage::

    python scripts/replay_night.py data/Night_Watch_Night_0.json --base http://localhost:8000
    python scripts/replay_night.py data/Night_Watch_Night_0.json --base https://my-host --session-suffix 2

The night file contains ``deliveries``: the events in the order the grader
sends them.  Each delivery has an ``event``, a ``wave`` and the expected
``status`` / ``body``.

Wave kinds:

* ``seq``  -- send one at a time, in order, and wait for the answer.
* ``ooo``  -- send the consecutive deliveries of the same ``block``
  concurrently, in the order given by ``waves[i].order`` (a list of seqs;
  ``[4, 3]`` means send seq 4 first, then seq 3 ~50 ms later), then await all.

Any other wave kind is sent sequentially with a warning.
"""

from __future__ import annotations

import argparse
import asyncio
import copy
import json
import sys
import time
from pathlib import Path

import httpx

#: Graded fields of a successful response.
GRADED_FIELDS = ("decision", "reason_codes", "matched_rules", "actions")


def load_night(path: Path) -> dict:
    with path.open("r", encoding="utf-8") as handle:
        return json.load(handle)


def rewrite_session_ids(event: dict, suffix: str) -> dict:
    """Rewrite the session id of an event (the service is stateful)."""
    event = copy.deepcopy(event)
    session_id = event.get("session_id")
    if isinstance(session_id, str):
        event["session_id"] = f"{session_id}-{suffix}"
    return event


def compare(expected: dict, actual: dict) -> list[str]:
    """Compare an expected body with the actual one, field by field."""
    problems: list[str] = []

    for field in GRADED_FIELDS:
        if field not in expected:
            continue
        if actual.get(field) != expected[field]:
            problems.append(
                f"{field}: expected {expected[field]!r}, got {actual.get(field)!r}"
            )

    if "balance_after" in expected and actual.get("balance_after") != expected["balance_after"]:
        problems.append(
            f"balance_after: expected {expected['balance_after']!r}, "
            f"got {actual.get('balance_after')!r}"
        )

    expected_facts = expected.get("facts")
    if expected_facts is not None:
        actual_facts = actual.get("facts")
        if actual_facts is None:
            problems.append("facts: missing from the response")
        else:
            for key, value in expected_facts.items():
                if key not in actual_facts:
                    problems.append(f"facts.{key}: missing (expected {value!r})")
                elif actual_facts[key] != value:
                    problems.append(
                        f"facts.{key}: expected {value!r}, got {actual_facts[key]!r}"
                    )

    return problems


async def send(
    client: httpx.AsyncClient, event: dict, expected: dict, seq: int
) -> tuple[int, list[str]]:
    """Send one event and compare the answer with the expectation."""
    response = await client.post("/decide", json=event)
    status = response.status_code
    body = response.json()

    problems: list[str] = []
    expected_status = expected.get("status", 200)
    if status != expected_status:
        problems.append(f"status: expected {expected_status}, got {status} (body {body!r})")
        return status, problems

    expected_body = expected.get("body") or {}
    if expected_body.get("error") is not None:
        if body.get("error") != expected_body["error"]:
            problems.append(
                f"error: expected {expected_body['error']!r}, got {body.get('error')!r}"
            )
        return status, problems

    problems.extend(compare(expected_body, body))
    return status, problems


async def run(night: dict, base: str, suffix: str, verbose: bool) -> int:
    deliveries = night.get("deliveries", [])
    failures = 0
    checked = 0

    async with httpx.AsyncClient(base_url=base, timeout=20.0) as client:
        index = 0
        while index < len(deliveries):
            delivery = deliveries[index]
            wave = delivery.get("wave", "seq")
            event = rewrite_session_ids(delivery["event"], suffix)
            expected = delivery.get("expected", {"status": 200, "body": {}})
            seq = event.get("seq")

            if wave == "ooo":
                # Take all consecutive deliveries of the same block.
                block = delivery.get("block")
                group = [delivery]
                look = index + 1
                while look < len(deliveries) and deliveries[look].get("block") == block:
                    group.append(deliveries[look])
                    look += 1

                order = delivery.get("order") or [d["event"]["seq"] for d in group]
                by_seq = {d["event"]["seq"]: d for d in group}
                ordered = [by_seq[s] for s in order if s in by_seq]

                async def fire(item):
                    item_event = rewrite_session_ids(item["event"], suffix)
                    item_expected = item.get("expected", {"status": 200, "body": {}})
                    return item, item_event, item_expected, await send(
                        client, item_event, item_expected, item_event.get("seq")
                    )

                tasks = []
                for position, item in enumerate(ordered):
                    if position:
                        await asyncio.sleep(0.05)
                    tasks.append(asyncio.create_task(fire(item)))

                results = await asyncio.gather(*tasks)
                for item, item_event, item_expected, (status, problems) in results:
                    checked += 1
                    if problems:
                        failures += 1
                        print(f"FAIL seq={item_event.get('seq')} ({item.get('wave')})")
                        for problem in problems:
                            print(f"     {problem}")
                    elif verbose:
                        print(f"ok   seq={item_event.get('seq')} status={status}")

                index = look
                continue

            if wave != "seq":
                print(f"WARNING: unknown wave kind {wave!r} at seq {seq}; sending sequentially")

            status, problems = await send(client, event, expected, seq)
            checked += 1
            if problems:
                failures += 1
                print(f"FAIL seq={seq} (wave={wave})")
                for problem in problems:
                    print(f"     {problem}")
            elif verbose:
                print(f"ok   seq={seq} status={status}")

            index += 1

    print()
    print(f"checked {checked} deliveries, {failures} failed")
    return 1 if failures else 0


def main() -> int:
    parser = argparse.ArgumentParser(description="Replay a Night Watch night file.")
    parser.add_argument("night", type=Path, help="path to the night JSON file")
    parser.add_argument("--base", default="http://localhost:8000", help="base URL of the service")
    parser.add_argument(
        "--session-suffix",
        default=None,
        help="suffix appended to every session_id (default: a fresh timestamp)",
    )
    parser.add_argument("--verbose", action="store_true", help="print every delivery")
    args = parser.parse_args()

    if not args.night.exists():
        print(f"night file not found: {args.night}", file=sys.stderr)
        return 2

    suffix = args.session_suffix
    if suffix is None:
        suffix = str(int(time.time() * 1000))

    night = load_night(args.night)
    return asyncio.run(run(night, args.base, suffix, args.verbose))


if __name__ == "__main__":
    raise SystemExit(main())
