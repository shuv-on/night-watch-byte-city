"""T1 -- replay Night 0 through the ASGI app (spec section 14.2).

The night file is ``data/Night_Watch_Night_0.json`` -- the real contest
file.  Every graded field of every response must match exactly.

The file's shape:

* ``night`` / ``path`` / ``waves`` -- metadata;
* ``deliveries`` -- one entry per event, with the event under ``event``,
  the expected HTTP status under ``status`` and the expected response body
  under ``body``;
* ``wave`` -- ``"seq"`` for an in-order delivery, ``"ooo"`` for an
  out-of-order wave.  Consecutive ``"ooo"`` deliveries that share a
  ``block`` belong to one wave; ``order`` gives the seqs in which they are
  put on the wire.
"""

from __future__ import annotations

import asyncio
import copy
import json
from pathlib import Path

import pytest

from app import compiler
from app.session import sessions
from tests.conftest import MOCK_RULES

pytestmark = pytest.mark.asyncio

ROOT = Path(__file__).resolve().parent.parent
NIGHT_FILE = ROOT / "data" / "Night_Watch_Night_0.json"

#: The rule texts of Night 0, compiled by the mock compiler.
NIGHT_0_TEXTS = [
    "If the customer's SIM was swapped 60 minutes ago or less, and it's a transfer to a "
    "payee they have never paid before, and on top of both of those either the amount is "
    "50000 Taka or more or the account has already sent 1 or more outgoing payments "
    "(transfers, MFS cash-outs, card payments or bill payments) in the 10 minutes before "
    "this one, then decline it as an account takeover, freeze the account, and don't check "
    "any further rules.",
    "If the customer has failed to log in 2 or more times in the 45 minutes before this "
    "event, and their SIM was swapped 60 minutes ago or less, hold it for the analysts as "
    "an account takeover, and keep checking the rest.",
]

ATO_02_COMPILED = {
    "when": {
        "all": [
            {"fact": "f.mins_since_sim_swap", "op": "lte", "value": 60},
            {"fact": "counterparty.is_new", "op": "eq", "value": True},
            {
                "any": [
                    {"fact": "event.amount", "op": "gte", "value": 50000},
                    {"fact": "f.out_count_10m", "op": "gte", "value": 1},
                ]
            },
        ]
    },
    "then": {"decision": "DECLINE", "reason": "ACCOUNT_TAKEOVER", "freeze": True},
    "stop": True,
}

ATO_03_COMPILED = {
    "when": {
        "all": [
            {"fact": "f.failed_logins_45m", "op": "gte", "value": 2},
            {"fact": "f.mins_since_sim_swap", "op": "lte", "value": 60},
        ]
    },
    "then": {"decision": "HOLD", "reason": "ACCOUNT_TAKEOVER", "freeze": False},
    "stop": False,
}


def load_night() -> dict:
    with NIGHT_FILE.open("r", encoding="utf-8") as handle:
        return json.load(handle)


def install_night_0_rules() -> None:
    """Install the compiled versions of the Night 0 rule texts."""
    compiler.set_mock_rules(
        {
            **MOCK_RULES,
            NIGHT_0_TEXTS[0]: ATO_02_COMPILED,
            NIGHT_0_TEXTS[1]: ATO_03_COMPILED,
        }
    )


def compare(expected: dict, body: dict) -> list[str]:
    """Compare the graded fields of a response with the expectation."""
    problems: list[str] = []
    for field in ("decision", "reason_codes", "matched_rules", "actions"):
        if field in expected and body.get(field) != expected[field]:
            problems.append(f"{field}: expected {expected[field]!r}, got {body.get(field)!r}")
    if "balance_after" in expected and body.get("balance_after") != expected["balance_after"]:
        problems.append(
            f"balance_after: expected {expected['balance_after']!r}, "
            f"got {body.get('balance_after')!r}"
        )
    for key, value in (expected.get("facts") or {}).items():
        actual = (body.get("facts") or {}).get(key)
        if actual != value:
            problems.append(f"facts.{key}: expected {value!r}, got {actual!r}")
    if "explanation" in expected and body.get("explanation") != expected["explanation"]:
        problems.append(
            f"explanation: expected {expected['explanation']!r}, "
            f"got {body.get('explanation')!r}"
        )
    return problems


def _wave_groups(deliveries: list[dict]) -> list[list[dict]]:
    """Split the deliveries into waves.

    Consecutive ``"ooo"`` deliveries sharing a ``block`` form one wave; the
    ``order`` key gives the seqs in which they are put on the wire.
    """
    groups: list[list[dict]] = []
    index = 0
    while index < len(deliveries):
        delivery = deliveries[index]
        if delivery.get("wave") != "ooo":
            groups.append([delivery])
            index += 1
            continue

        block = delivery.get("block")
        group = [delivery]
        look = index + 1
        while look < len(deliveries) and deliveries[look].get("wave") == "ooo" and deliveries[look].get("block") == block:
            group.append(deliveries[look])
            look += 1

        order = delivery.get("order") or [d["event"]["seq"] for d in group]
        by_seq = {d["event"]["seq"]: d for d in group}
        ordered = [by_seq[s] for s in order if s in by_seq]
        ordered.extend(d for d in group if d not in ordered)
        groups.append(ordered)
        index = look
    return groups


async def deliver_night_0(client) -> list[tuple[int, dict]]:
    """Deliver Night 0 in its wave order and return the (seq, body) answers."""
    answers: list[tuple[int, dict]] = []

    for group in _wave_groups(load_night()["deliveries"]):
        if len(group) == 1:
            response = await client.post("/decide", json=group[0]["event"])
            answers.append((group[0]["event"]["seq"], response.json()))
            continue

        async def fire(item):
            return item, await client.post("/decide", json=item["event"])

        tasks = []
        for position, item in enumerate(group):
            if position:
                await asyncio.sleep(0.05)
            tasks.append(asyncio.create_task(fire(item)))

        for item, response in await asyncio.gather(*tasks):
            answers.append((item["event"]["seq"], response.json()))

    return answers


async def test_t1_replay_night_0(client):
    """Replay Night 0 and check every graded field."""
    install_night_0_rules()
    deliveries = load_night()["deliveries"]

    problems: list[str] = []
    checked = 0

    for group in _wave_groups(deliveries):
        if len(group) == 1:
            response = await client.post("/decide", json=group[0]["event"])
            checked += 1
            delivery = group[0]
            assert response.status_code == delivery["status"], (
                delivery["event"]["seq"],
                response.status_code,
                response.text,
            )
            problems.extend(compare(delivery["body"], response.json()))
            continue

        async def fire(item):
            return item, await client.post("/decide", json=item["event"])

        tasks = []
        for position, item in enumerate(group):
            if position:
                await asyncio.sleep(0.05)
            tasks.append(asyncio.create_task(fire(item)))

        for item, response in await asyncio.gather(*tasks):
            checked += 1
            assert response.status_code == item["status"], (
                item["event"]["seq"],
                response.status_code,
                response.text,
            )
            problems.extend(compare(item["body"], response.json()))

    assert not problems, "\n".join(problems)
    assert checked == len(deliveries)


async def test_t1_night_0_end_state(client):
    """After Night 0 the balance is 65000 and the hold is open."""
    install_night_0_rules()
    night = load_night()
    await deliver_night_0(client)

    session_id = night["deliveries"][0]["event"]["session_id"]
    session = sessions.get(session_id)
    assert session is not None
    assert session.accounts["A-113"] == 65000
    hold = session.holds[6]
    assert hold.status == "open"
    assert hold.amount == 15000
    assert session.next_seq == 8


async def test_t1_night_0_resend_of_seq_6_is_identical(client):
    """T2 -- resending seq 6 verbatim returns the identical response."""
    install_night_0_rules()
    night = load_night()
    await deliver_night_0(client)

    seq6 = copy.deepcopy(next(d for d in night["deliveries"] if d["event"]["seq"] == 6)["event"])
    seq6["received_at"] = "2026-12-10T23:25:30+06:00"
    response = await client.post("/decide", json=seq6)

    assert response.status_code == 200
    body = response.json()
    assert body["decision"] == "HOLD"
    assert body["reason_codes"] == ["ACCOUNT_TAKEOVER"]
    assert body["matched_rules"] == ["R-ATO-03"]
    assert body["balance_after"] == 65000
    assert body["facts"]["f.failed_logins_45m"] == 2
