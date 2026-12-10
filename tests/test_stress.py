"""Stress and robustness tests: concurrent nights, timing budget, isolation."""

from __future__ import annotations

import asyncio
import time

import pytest

from app.session import sessions
from tests.conftest import (
    MOCK_RULES,
    card_txn,
    customer,
    envelope,
    login,
    rule,
    ruleset,
    salary,
    session_start,
    sim_swap,
    transfer,
)

pytestmark = pytest.mark.asyncio

HOLD_TEXT = (
    "If the customer has failed to log in 2 or more times in the 45 minutes before this "
    "event, and their SIM was swapped 60 minutes ago or less, hold it for the analysts as "
    "an account takeover, and keep checking the rest."
)


async def post(client, event):
    return await client.post("/decide", json=event)


async def test_many_nights_run_concurrently_without_leaking(client):
    """Eight nights run at once; every one of them keeps its own state."""
    session_ids = [f"S-{index}" for index in range(8)]

    for index, session_id in enumerate(session_ids):
        await post(
            client,
            session_start(
                session_id=session_id,
                accounts=[
                    {
                        "account_id": "A-1",
                        "customer_id": "C-1",
                        "balance": 1000 * (index + 1),
                    }
                ],
            ),
        )

    async def run_night(session_id, index):
        await post(client, login(session_id=session_id, seq=2))
        await post(client, sim_swap(session_id=session_id, seq=3))
        responses = await asyncio.gather(
            *(
                post(
                    client,
                    transfer(
                        session_id=session_id,
                        seq=seq,
                        amount=100,
                        account_id="A-1",
                        ts=f"2026-03-01T23:{seq:02d}:00+06:00",
                    ),
                )
                for seq in range(4, 14)
            )
        )
        return responses

    results = await asyncio.gather(*(run_night(sid, i) for i, sid in enumerate(session_ids)))

    for index, (session_id, responses) in enumerate(zip(session_ids, results)):
        session = sessions.get(session_id)
        expected_balance = 1000 * (index + 1) - 1000
        assert session.accounts["A-1"] == expected_balance, session_id
        assert all(r.status_code == 200 for r in responses)


async def test_no_request_exceeds_the_time_budget(client):
    """Every request finishes well inside the 8 s HTTP timeout."""
    await post(client, session_start(session_id="S-T"))

    start = time.monotonic()
    # seq 4 arrives with seq 3 missing: it waits for the gap timeout.
    late = await post(client, transfer(session_id="S-T", seq=4, ts="2026-03-01T23:20:00+06:00"))
    elapsed = time.monotonic() - start

    assert late.status_code == 200
    assert elapsed < 5.0, elapsed


async def test_a_burst_of_mixed_events_keeps_the_ledger_consistent(client):
    """Interleaved money-in and money-out events settle to the right balance."""
    await post(
        client,
        session_start(
            session_id="S-MIX",
            accounts=[{"account_id": "A-1", "customer_id": "C-1", "balance": 0}],
        ),
    )

    events = []
    for seq in range(2, 22):
        if seq % 2 == 0:
            events.append(salary(session_id="S-MIX", seq=seq, amount=1000, account_id="A-1",
                                  ts=f"2026-03-01T22:{seq:02d}:00+06:00"))
        else:
            events.append(transfer(session_id="S-MIX", seq=seq, amount=300, account_id="A-1",
                                   ts=f"2026-03-01T22:{seq:02d}:00+06:00"))

    responses = await asyncio.gather(*(post(client, event) for event in events))
    assert all(r.status_code == 200 for r in responses)

    session = sessions.get("S-MIX")
    # 10 credits of 1000, 10 debits of 300.
    assert session.accounts["A-1"] == 10 * 1000 - 10 * 300
    assert session.next_seq == 22


async def test_the_hold_capacity_bucket_is_the_dhaka_hour(client):
    """Two holds in one Dhaka hour; the bucket resets in the next hour."""
    from app import compiler

    hold_text = (
        "If the amount is 100 Taka or more, hold it for the analysts as card testing, "
        "and keep checking the rest."
    )
    compiler.set_mock_rules(
        {
            **MOCK_RULES,
            hold_text: {
                "when": {"fact": "event.amount", "op": "gte", "value": 100},
                "then": {"decision": "HOLD", "reason": "CARD_TESTING", "freeze": False},
                "stop": False,
            },
        }
    )

    await post(
        client,
        session_start(
            session_id="S-H",
            rs=ruleset(rule("R-CARD-01", hold_text)),
            hold_capacity_per_hour=1,
            accounts=[{"account_id": "A-1", "customer_id": "C-1", "balance": 100000}],
        ),
    )

    first = await post(client, transfer(session_id="S-H", seq=2, amount=500, account_id="A-1",
                                        ts="2026-03-01T22:30:00+06:00"))
    assert first.json()["decision"] == "HOLD"

    second = await post(client, transfer(session_id="S-H", seq=3, amount=500, account_id="A-1",
                                         ts="2026-03-01T22:45:00+06:00"))
    assert second.json()["decision"] == "APPROVE"
    assert second.json()["reason_codes"] == ["HOLD_CAPACITY_EXCEEDED"]

    third = await post(client, transfer(session_id="S-H", seq=4, amount=500, account_id="A-1",
                                        ts="2026-03-01T23:30:00+06:00"))
    assert third.json()["decision"] == "HOLD"

    session = sessions.get("S-H")
    assert len(session.hold_used) == 2


async def test_an_internal_transfer_credits_the_receiver(client):
    await post(
        client,
        session_start(
            session_id="S-INT",
            accounts=[
                {"account_id": "A-1", "customer_id": "C-1", "balance": 5000},
                {"account_id": "A-2", "customer_id": "C-2", "balance": 100},
            ],
        ),
    )

    event = transfer(session_id="S-INT", seq=2, amount=1000, rail="INTERNAL", account_id="A-1",
                     ts="2026-03-01T23:00:00+06:00")
    event["counterparty"]["account_id"] = "A-2"
    response = await post(client, event)

    assert response.json()["decision"] == "APPROVE"
    assert response.json()["balance_after"] == 4000

    session = sessions.get("S-INT")
    assert session.accounts["A-1"] == 4000
    assert session.accounts["A-2"] == 1100


async def test_a_declined_transfer_does_not_move_money(client):
    await post(
        client,
        session_start(
            session_id="S-DEC",
            accounts=[{"account_id": "A-1", "customer_id": "C-1", "balance": 100}],
        ),
    )

    response = await post(client, transfer(session_id="S-DEC", seq=2, amount=500, account_id="A-1",
                                           ts="2026-03-01T23:00:00+06:00"))
    assert response.json()["decision"] == "DECLINE"
    assert response.json()["reason_codes"] == ["INSUFFICIENT_FUNDS"]
    assert response.json()["balance_after"] == 100

    session = sessions.get("S-DEC")
    assert session.accounts["A-1"] == 100


async def test_a_money_in_is_credited_even_on_a_frozen_account(client):
    from app import compiler

    freeze_text = (
        "If the amount is 100 Taka or more, decline it as card testing, freeze the "
        "account, and don't check any further rules."
    )
    compiler.set_mock_rules(
        {
            **MOCK_RULES,
            freeze_text: {
                "when": {"fact": "event.amount", "op": "gte", "value": 100},
                "then": {"decision": "DECLINE", "reason": "CARD_TESTING", "freeze": True},
                "stop": True,
            },
        }
    )

    await post(
        client,
        session_start(
            session_id="S-FROZ",
            rs=ruleset(rule("R-FRZ", freeze_text)),
            accounts=[{"account_id": "A-1", "customer_id": "C-1", "balance": 1000}],
        ),
    )

    declined = await post(client, transfer(session_id="S-FROZ", seq=2, amount=500, account_id="A-1",
                                            ts="2026-03-01T23:00:00+06:00"))
    assert declined.json()["actions"] == [{"type": "FREEZE", "account_id": "A-1"}]

    credited = await post(client, salary(session_id="S-FROZ", seq=3, amount=700, account_id="A-1",
                                         ts="2026-03-01T23:05:00+06:00"))
    assert credited.json()["decision"] == "APPROVE"
    assert credited.json()["balance_after"] == 1700


async def test_a_stale_seq_does_not_change_the_state(client):
    await post(client, session_start(session_id="S-ST"))
    await post(client, login(session_id="S-ST", seq=2))

    # Buffer seq 4 and let the gap timer give up seq 3.
    await post(client, transfer(session_id="S-ST", seq=4, ts="2026-03-01T23:20:00+06:00"))

    session = sessions.get("S-ST")
    before = dict(session.accounts)
    next_seq_before = session.next_seq

    late = await post(client, sim_swap(session_id="S-ST", seq=3, ts="2026-03-01T23:05:00+06:00"))
    assert late.status_code == 409
    assert late.json() == {"error": "STALE_SEQ"}

    assert session.accounts == before
    assert session.next_seq == next_seq_before
    assert session.event_by_seq(3) is None


async def test_a_card_transaction_feeds_the_card_features(client):
    await post(
        client,
        session_start(
            session_id="S-CARD",
            accounts=[{"account_id": "A-1", "customer_id": "C-1", "balance": 10000}],
        ),
    )

    await post(client, card_txn(session_id="S-CARD", seq=2, amount=90, account_id="A-1",
                                ts="2026-03-01T23:00:00+06:00"))
    response = await post(client, card_txn(session_id="S-CARD", seq=3, amount=200, account_id="A-1",
                                            ts="2026-03-01T23:02:00+06:00"))
    assert response.status_code == 200
    assert response.json()["balance_after"] == 9710


# --- the provider deadline --------------------------------------------------
#
# The contest allows 8 s per event.  A provider that hangs must not be able
# to push a request past that: the compile has to give up and answer.


async def test_a_hanging_provider_does_not_outlive_the_budget(monkeypatch):
    """A provider that never answers is cut off, and the night survives."""
    from app import compiler

    async def hanging(text):
        await asyncio.sleep(3600)

    monkeypatch.setattr(compiler, "_llm_compile", hanging)
    monkeypatch.setenv("COMPILER_MODE", "live")
    monkeypatch.setattr(compiler, "COMPILE_DEADLINE_SECONDS", 0.2)

    start = time.monotonic()
    with pytest.raises(compiler.CompileError):
        await compiler.compile_rule("a rule that the provider will never answer")
    elapsed = time.monotonic() - start

    assert elapsed < 2.0, elapsed


async def test_a_hanging_ruleset_is_cut_off(monkeypatch):
    """A ruleset whose rules never compile fails instead of hanging."""
    from app import compiler

    async def hanging(text):
        await asyncio.sleep(3600)

    monkeypatch.setattr(compiler, "_llm_compile", hanging)
    monkeypatch.setenv("COMPILER_MODE", "live")
    monkeypatch.setattr(compiler, "COMPILE_DEADLINE_SECONDS", 0.2)

    start = time.monotonic()
    result = await compiler.compile_ruleset(
        {
            "version": "R-1",
            "default": {"decision": "APPROVE", "reason": "NONE"},
            "rules": [{"id": "R-1", "priority": 1, "enabled": True, "text": "never answered"}],
        }
    )
    elapsed = time.monotonic() - start

    assert result.ok is False
    assert "did not compile" in (result.error or "")
    assert elapsed < 2.0, elapsed


@pytest.mark.asyncio
async def test_the_provider_timeout_cannot_exceed_the_budget(monkeypatch):
    """``LLM_TIMEOUT_SECONDS`` is capped, so a slow provider cannot overrun."""
    from app import llm

    monkeypatch.setenv("LLM_TIMEOUT_SECONDS", "300")
    assert llm._timeout() <= llm.MAX_TIMEOUT_SECONDS
    assert llm._timeout() < 8.0


@pytest.mark.asyncio
async def test_the_provider_timeout_default_is_inside_the_budget(monkeypatch):
    from app import llm

    monkeypatch.delenv("LLM_TIMEOUT_SECONDS", raising=False)
    assert llm._timeout() < 8.0


@pytest.mark.asyncio
async def test_the_compile_deadline_is_inside_the_budget():
    from app import compiler

    assert compiler.COMPILE_DEADLINE_SECONDS < 8.0
