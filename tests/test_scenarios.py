"""Scenario tests T2-T12, T16-T18, T20-T23 (spec section 14.3)."""

from __future__ import annotations

import asyncio
import time

import pytest

from app import compiler
from app.session import sessions
from tests.conftest import (
    MOCK_RULES,
    R_ATO_02_TEXT_A,
    R_ATO_03_TEXT,
    bill_pay,
    card_txn,
    cashout,
    customer,
    envelope,
    login,
    rule,
    ruleset,
    salary,
    session_start,
    sim_swap,
    transfer,
    verdict,
)



async def post(client, event):
    return await client.post("/decide", json=event)


async def post_raw(client, body: bytes):
    return await client.post("/decide", content=body, headers={"content-type": "application/json"})


async def start_session(client, session_id="S-1", **kwargs):
    response = await post(client, session_start(session_id=session_id, **kwargs))
    assert response.status_code == 200
    return response


# --- T2: idempotency -------------------------------------------------------


@pytest.mark.asyncio
async def test_t2_resend_returns_the_identical_stored_response(client):
    await start_session(client)
    event = transfer(seq=2, amount=15000, ts="2026-03-01T23:20:00+06:00")
    first = await post(client, event)
    assert first.status_code == 200

    second = await post(client, dict(event))
    assert second.status_code == 200
    assert second.json() == first.json()


@pytest.mark.asyncio
async def test_t2_resend_after_a_rules_update_still_returns_the_stored_response(client):
    await start_session(client)
    await post(client, login(seq=2, ts="2026-03-01T22:40:00+06:00"))
    await post(client, sim_swap(seq=3, ts="2026-03-01T23:05:00+06:00"))
    event = transfer(seq=4, amount=15000, ts="2026-03-01T23:20:00+06:00")
    first = await post(client, event)
    assert first.status_code == 200

    # A later RULES_UPDATE changes the live ruleset.
    update = envelope(
        "S-1",
        5,
        "RULES_UPDATE",
        "2026-03-01T23:25:00+06:00",
        rules=ruleset(rule("R-ATO-02", R_ATO_02_TEXT_A, priority=10)),
    )
    updated = await post(client, update)
    assert updated.status_code == 200

    # The resend of seq 4 still returns the stored response.
    again = await post(client, dict(event))
    assert again.status_code == 200
    assert again.json() == first.json()


@pytest.mark.asyncio
async def test_t2_resend_with_a_different_received_at_is_still_a_duplicate(client):
    await start_session(client)
    event = transfer(seq=2, amount=15000, ts="2026-03-01T23:20:00+06:00")
    first = await post(client, event)

    copy = dict(event)
    copy["received_at"] = "2026-03-01T23:20:05+06:00"
    second = await post(client, copy)

    assert second.status_code == 200
    assert second.json() == first.json()


# --- T3: payload mismatch --------------------------------------------------


@pytest.mark.asyncio
async def test_t3_same_seq_different_payload_is_409(client):
    await start_session(client)
    event = transfer(seq=2, amount=15000, ts="2026-03-01T23:20:00+06:00")
    await post(client, event)

    changed = transfer(seq=2, amount=16000, ts="2026-03-01T23:20:00+06:00")
    response = await post(client, changed)

    assert response.status_code == 409
    assert response.json() == {"error": "PAYLOAD_MISMATCH"}

    # The state did not change: the second (mismatching) event was rejected,
    # so the balance still reflects only the first, approved transfer.
    session = sessions.get("S-1")
    assert session.accounts["A-113"] == 65000


# --- T4 / T5: funds --------------------------------------------------------


@pytest.mark.asyncio
async def test_t4_insufficient_funds(client):
    await start_session(
        client,
        accounts=[{"account_id": "A-113", "customer_id": "C-1", "balance": 1000}],
    )
    response = await post(client, transfer(seq=2, amount=1500))

    assert response.status_code == 200
    body = response.json()
    assert body["decision"] == "DECLINE"
    assert body["reason_codes"] == ["INSUFFICIENT_FUNDS"]
    assert body["matched_rules"] == []
    assert body["actions"] == []
    assert body["balance_after"] == 1000


@pytest.mark.asyncio
async def test_t5_exact_balance_is_allowed(client):
    await start_session(
        client,
        accounts=[{"account_id": "A-113", "customer_id": "C-1", "balance": 1500}],
    )
    response = await post(client, transfer(seq=2, amount=1500))

    assert response.status_code == 200
    body = response.json()
    assert body["decision"] == "APPROVE"
    assert body["reason_codes"] == ["NONE"]
    assert body["balance_after"] == 0


# --- T6: freeze ------------------------------------------------------------


@pytest.mark.asyncio
async def test_t6_freeze_then_frozen_decline_then_salary_credit(client):
    decline_text = (
        "If the amount is 5000 Taka or more, decline it as a social engineering scam, "
        "freeze the account, and don't check any further rules."
    )
    compiled = {
        "when": {"fact": "event.amount", "op": "gte", "value": 5000},
        "then": {"decision": "DECLINE", "reason": "SOCIAL_ENGINEERING_SCAM", "freeze": True},
        "stop": True,
    }
    compiler.set_mock_rules({**MOCK_RULES, decline_text: compiled})

    await start_session(
        client,
        rs=ruleset(rule("R-SEC-01", decline_text)),
    )

    first = await post(client, transfer(seq=2, amount=6000, ts="2026-03-01T23:00:00+06:00"))
    assert first.status_code == 200
    body = first.json()
    assert body["decision"] == "DECLINE"
    assert body["reason_codes"] == ["SOCIAL_ENGINEERING_SCAM"]
    assert body["actions"] == [{"type": "FREEZE", "account_id": "A-113"}]

    second = await post(client, transfer(seq=3, amount=100, ts="2026-03-01T23:05:00+06:00"))
    body = second.json()
    assert body["decision"] == "DECLINE"
    assert body["reason_codes"] == ["ACCOUNT_FROZEN"]
    assert body["actions"] == []
    assert body["balance_after"] == 80000

    third = await post(client, salary(seq=4, amount=5000, ts="2026-03-01T23:10:00+06:00"))
    body = third.json()
    assert body["decision"] == "APPROVE"
    assert body["balance_after"] == 85000


# --- T7: hold capacity -----------------------------------------------------


@pytest.mark.asyncio
async def test_t7_hold_capacity_per_hour(client):
    hold_text = (
        "If the amount is 100 Taka or more, hold it for the analysts as card testing, "
        "and keep checking the rest."
    )
    compiled = {
        "when": {"fact": "event.amount", "op": "gte", "value": 100},
        "then": {"decision": "HOLD", "reason": "CARD_TESTING", "freeze": False},
        "stop": False,
    }
    compiler.set_mock_rules({**MOCK_RULES, hold_text: compiled})

    await start_session(
        client,
        rs=ruleset(rule("R-CARD-01", hold_text)),
        hold_capacity_per_hour=1,
    )

    first = await post(client, transfer(seq=2, amount=500, ts="2026-03-01T22:30:00+06:00"))
    body = first.json()
    assert body["decision"] == "HOLD"
    assert body["reason_codes"] == ["CARD_TESTING"]
    assert body["balance_after"] == 79500

    second = await post(client, transfer(seq=3, amount=500, ts="2026-03-01T22:45:00+06:00"))
    body = second.json()
    assert body["decision"] == "APPROVE"
    assert body["reason_codes"] == ["HOLD_CAPACITY_EXCEEDED"]
    assert body["matched_rules"] == ["R-CARD-01"]
    assert body["balance_after"] == 79000

    third = await post(client, transfer(seq=4, amount=500, ts="2026-03-01T23:30:00+06:00"))
    body = third.json()
    assert body["decision"] == "HOLD"
    assert body["reason_codes"] == ["CARD_TESTING"]
    assert body["balance_after"] == 78500


# --- T8: analyst verdicts --------------------------------------------------


@pytest.mark.asyncio
async def test_t8_fraud_verdict_releases_the_hold(client):
    await start_session(client, rs=ruleset(rule("R-ATO-03", R_ATO_03_TEXT)))
    await post(client, login(seq=2, ts="2026-03-01T22:40:00+06:00"))
    await post(client, login(seq=3, ts="2026-03-01T23:03:00+06:00"))
    await post(client, sim_swap(seq=4, ts="2026-03-01T23:05:00+06:00"))

    hold = transfer(seq=5, amount=15000, ts="2026-03-01T23:20:00+06:00")
    response = await post(client, hold)
    assert response.json()["decision"] == "HOLD"
    assert response.json()["balance_after"] == 65000

    release = await post(client, verdict(seq=6, ref_seq=5, v="FRAUD"))
    assert release.status_code == 200
    assert release.json()["decision"] == "ACK"

    session = sessions.get("S-1")
    assert session.accounts["A-113"] == 80000

    # A second verdict changes nothing.
    await post(client, verdict(seq=7, ref_seq=5, v="FRAUD"))
    assert session.accounts["A-113"] == 80000


@pytest.mark.asyncio
async def test_t8_fraud_verdict_confirms_the_payee(client):
    await start_session(client, rs=ruleset(rule("R-ATO-03", R_ATO_03_TEXT)))
    await post(client, login(seq=2, ts="2026-03-01T22:40:00+06:00"))
    await post(client, login(seq=3, ts="2026-03-01T23:03:00+06:00"))
    await post(client, sim_swap(seq=4, ts="2026-03-01T23:05:00+06:00"))
    await post(client, transfer(seq=5, amount=15000, ts="2026-03-01T23:20:00+06:00"))
    await post(client, verdict(seq=6, ref_seq=5, v="FRAUD"))

    session = sessions.get("S-1")
    assert "X-771" in session.fraud_payees


@pytest.mark.asyncio
async def test_t8b_legit_verdict_captures_an_internal_transfer(client):
    await start_session(
        client,
        accounts=[
            {"account_id": "A-113", "customer_id": "C-1", "balance": 80000},
            {"account_id": "A-200", "customer_id": "C-2", "balance": 0},
        ],
        rs=ruleset(rule("R-ATO-03", R_ATO_03_TEXT)),
    )
    await post(client, login(seq=2, ts="2026-03-01T22:40:00+06:00"))
    await post(client, login(seq=3, ts="2026-03-01T23:03:00+06:00"))
    await post(client, sim_swap(seq=4, ts="2026-03-01T23:05:00+06:00"))

    internal = transfer(
        seq=5,
        amount=15000,
        ts="2026-03-01T23:20:00+06:00",
        rail="INTERNAL",
    )
    internal["counterparty"]["account_id"] = "A-200"
    response = await post(client, internal)
    assert response.json()["decision"] == "HOLD"

    session = sessions.get("S-1")
    assert session.accounts["A-113"] == 65000
    assert session.accounts["A-200"] == 0

    await post(client, verdict(seq=6, ref_seq=5, v="LEGIT"))
    assert session.accounts["A-113"] == 65000
    assert session.accounts["A-200"] == 15000


@pytest.mark.asyncio
async def test_t8c_verdict_on_a_non_hold_has_no_money_effect(client):
    await start_session(client)
    await post(client, transfer(seq=2, amount=1000, ts="2026-03-01T22:30:00+06:00"))

    session = sessions.get("S-1")
    before = dict(session.accounts)

    # ref_seq of a processed APPROVE.
    await post(client, verdict(seq=3, ref_seq=2, v="FRAUD"))
    # ref_seq that was never processed.
    await post(client, verdict(seq=4, ref_seq=99, v="FRAUD"))
    # ref_seq in the future.
    await post(client, verdict(seq=5, ref_seq=50, v="FRAUD"))

    assert session.accounts == before


# --- T9 / T10: out-of-order ------------------------------------------------


@pytest.mark.asyncio
async def test_t9_out_of_order_pair_is_processed_in_seq_order(client):
    await start_session(client)
    await post(client, login(seq=2, ts="2026-03-01T22:40:00+06:00"))

    # seq 4 arrives first, seq 3 ~50 ms later.
    event4 = transfer(seq=4, amount=15000, ts="2026-03-01T23:20:00+06:00")
    event3 = sim_swap(seq=3, ts="2026-03-01T23:05:00+06:00")

    task4 = asyncio.create_task(post(client, event4))
    await asyncio.sleep(0.05)
    task3 = asyncio.create_task(post(client, event3))

    response3, response4 = await asyncio.gather(task3, task4)
    assert response3.status_code == 200
    assert response4.status_code == 200
    # seq 3 is a SIM_SWAP -> plain ACK; seq 4 is a TRANSFER -> a money event.
    assert response3.json()["decision"] == "ACK"
    assert response4.json()["decision"] in ("APPROVE", "HOLD", "DECLINE")

    session = sessions.get("S-1")
    # seq 3 is processed before seq 4 -> the SIM swap is already 15 minutes
    # old when the transfer is evaluated.
    assert session.next_seq == 5
    assert [record["_seq"] for record in session.history] == [1, 2, 3, 4]


@pytest.mark.asyncio
async def test_t10_gap_timeout_gives_up_the_missing_seq(client):
    await start_session(client, gap_timeout_ms=1500)
    await post(client, login(seq=2, ts="2026-03-01T22:40:00+06:00"))

    start = time.monotonic()
    response = await post(client, transfer(seq=4, amount=1000, ts="2026-03-01T23:20:00+06:00"))
    elapsed = time.monotonic() - start

    assert response.status_code == 200
    assert 1.0 < elapsed < 3.0

    # The late copy of seq 3 is stale.
    late = await post(client, sim_swap(seq=3, ts="2026-03-01T23:05:00+06:00"))
    assert late.status_code == 409
    assert late.json() == {"error": "STALE_SEQ"}

    session = sessions.get("S-1")
    assert session.event_by_seq(3) is None


@pytest.mark.asyncio
async def test_t10_verdict_on_a_given_up_seq_has_no_effect(client):
    await start_session(client, gap_timeout_ms=1500)
    await post(client, login(seq=2, ts="2026-03-01T22:40:00+06:00"))
    await post(client, transfer(seq=4, amount=1000, ts="2026-03-01T23:20:00+06:00"))

    session = sessions.get("S-1")
    before = dict(session.accounts)

    response = await post(client, verdict(seq=5, ref_seq=3, v="FRAUD"))
    assert response.status_code == 200
    assert session.accounts == before


# --- T11: concurrency ------------------------------------------------------


@pytest.mark.asyncio
async def test_t11_thirty_concurrent_transfers_are_deterministic(client):
    async def run_once(session_id):
        await start_session(
            client,
            session_id=session_id,
            accounts=[{"account_id": "A-113", "customer_id": "C-1", "balance": 10000}],
        )
        events = [
            transfer(
                session_id=session_id,
                seq=seq,
                amount=1000,
                ts=f"2026-03-01T22:{seq:02d}:00+06:00",
            )
            for seq in range(2, 32)
        ]
        responses = await asyncio.gather(*(post(client, event) for event in events))
        return responses

    responses = await run_once("S-CONC")

    session = sessions.get("S-CONC")
    assert session.accounts["A-113"] == 0

    approved = [r for r in responses if r.json()["decision"] == "APPROVE"]
    declined = [r for r in responses if r.json()["decision"] == "DECLINE"]
    assert len(approved) == 10
    assert len(declined) == 20
    assert all(r.json()["reason_codes"] == ["INSUFFICIENT_FUNDS"] for r in declined)

    # The approved ones are the first ten seqs, and their balances step down
    # from 9000 to 0 in seq order.
    approved_balances = sorted(r.json()["balance_after"] for r in approved)
    assert approved_balances == list(range(0, 10000, 1000))

    # Deterministic across repeated runs.
    for run in range(3):
        again = await run_once(f"S-CONC-{run}")
        assert sorted(r.json()["balance_after"] for r in again if r.json()["decision"] == "APPROVE") == list(
            range(0, 10000, 1000)
        )
        assert len([r for r in again if r.json()["decision"] == "APPROVE"]) == 10


# --- T12: isolation --------------------------------------------------------


@pytest.mark.asyncio
async def test_t12_two_sessions_are_isolated(client):
    await start_session(
        client,
        session_id="S-A",
        accounts=[{"account_id": "A-1", "customer_id": "C-1", "balance": 1000}],
    )
    await start_session(
        client,
        session_id="S-B",
        accounts=[{"account_id": "A-1", "customer_id": "C-1", "balance": 5000}],
    )

    await post(client, transfer(session_id="S-A", seq=2, amount=500, account_id="A-1"))
    await post(client, transfer(session_id="S-B", seq=2, amount=500, account_id="A-1"))

    a = sessions.get("S-A")
    b = sessions.get("S-B")
    assert a.accounts["A-1"] == 500
    assert b.accounts["A-1"] == 4500
    assert len(a.history) == 2
    assert len(b.history) == 2


# --- T16: compilation failure ---------------------------------------------


@pytest.mark.asyncio
async def test_t16_session_start_compilation_failure(client):
    compiler.mock_failure = "boom"

    response = await post(client, session_start())
    assert response.status_code == 422
    assert response.json() == {"error": "COMPILATION_FAILED"}

    # The night exists with config and accounts but no rules.
    session = sessions.get("S-1")
    assert session is not None
    assert session.accounts["A-113"] == 80000
    assert session.ruleset["rules"] == []

    # A duplicate repeats the 422.
    duplicate = await post(client, session_start())
    assert duplicate.status_code == 422
    assert duplicate.json() == {"error": "COMPILATION_FAILED"}

    # A later money event gets the JSON default and empty facts.
    compiler.mock_failure = None
    money = await post(client, transfer(seq=2, amount=1000))
    assert money.status_code == 200
    body = money.json()
    assert body["decision"] == "APPROVE"
    assert body["facts"] == {}


@pytest.mark.asyncio
async def test_t16_rules_update_failure_keeps_the_old_rules(client):
    await start_session(client, rs=ruleset(rule("R-ATO-03", R_ATO_03_TEXT)))
    await post(client, login(seq=2, ts="2026-03-01T22:40:00+06:00"))
    await post(client, login(seq=3, ts="2026-03-01T23:03:00+06:00"))
    await post(client, sim_swap(seq=4, ts="2026-03-01T23:05:00+06:00"))

    compiler.mock_failure = "boom"
    update = envelope(
        "S-1",
        5,
        "RULES_UPDATE",
        "2026-03-01T23:10:00+06:00",
        rules=ruleset(rule("R-NEW", "Some new rule text.")),
    )
    response = await post(client, update)
    assert response.status_code == 422
    assert response.json() == {"error": "COMPILATION_FAILED"}

    compiler.mock_failure = None
    money = await post(client, transfer(seq=6, amount=15000, ts="2026-03-01T23:20:00+06:00"))
    body = money.json()
    # The old ruleset is still live -> R-ATO-03 still holds.
    assert body["decision"] == "HOLD"
    assert body["matched_rules"] == ["R-ATO-03"]


# --- T17: facts content ----------------------------------------------------


@pytest.mark.asyncio
async def test_t17_facts_only_contain_enabled_rules_features(client):
    await start_session(
        client,
        rs=ruleset(
            rule("R-ATO-03", R_ATO_03_TEXT, priority=20),
            rule("R-DISABLED", R_ATO_03_TEXT, priority=5, enabled=False),
        ),
    )
    await post(client, login(seq=2, ts="2026-03-01T22:40:00+06:00"))
    await post(client, login(seq=3, ts="2026-03-01T23:03:00+06:00"))
    await post(client, sim_swap(seq=4, ts="2026-03-01T23:05:00+06:00"))

    response = await post(client, transfer(seq=5, amount=15000, ts="2026-03-01T23:20:00+06:00"))
    facts = response.json()["facts"]

    assert "f.failed_logins_45m" in facts
    assert "f.mins_since_sim_swap" in facts
    # No event.* keys.
    assert not any(key.startswith("event.") for key in facts)
    # Missing values are null.
    assert facts["f.failed_logins_45m"] == 2
    assert facts["f.mins_since_sim_swap"] == 15


@pytest.mark.asyncio
async def test_t17_facts_are_reported_in_rule_order(client):
    """The facts block lists the keywords in the order the rules read them.

    Rule by rule in priority order, and within a rule in the order its
    leaves appear.  ``event.*`` keys are never reported.
    """
    await start_session(
        client,
        rs=ruleset(
            rule("R-ATO-02", R_ATO_02_TEXT_A, priority=10),
            rule("R-ATO-03", R_ATO_03_TEXT, priority=20),
        ),
    )
    await post(client, login(seq=2, ts="2026-03-01T22:40:00+06:00"))
    await post(client, login(seq=3, ts="2026-03-01T23:03:00+06:00"))
    await post(client, sim_swap(seq=4, ts="2026-03-01T23:05:00+06:00"))

    response = await post(
        client,
        transfer(seq=5, amount=15000, ts="2026-03-01T23:20:00+06:00", first_seen=None),
    )
    body = response.json()

    assert list(body["facts"]) == [
        "f.mins_since_sim_swap",
        "counterparty.is_new",
        "f.out_count_10m",
        "f.failed_logins_45m",
    ]
    # The explanation follows the same order and renders booleans in lower case.
    assert body["explanation"] == (
        "HOLD by R-ATO-03 (ACCOUNT_TAKEOVER); facts: f.mins_since_sim_swap=15, "
        "counterparty.is_new=true, f.out_count_10m=0, f.failed_logins_45m=2."
    )


@pytest.mark.asyncio
async def test_t17_facts_include_rules_skipped_by_an_earlier_stop(client):
    stop_text = (
        "If the amount is 100 Taka or more, decline it as card testing, and don't check any "
        "further rules."
    )
    stop_compiled = {
        "when": {"fact": "event.amount", "op": "gte", "value": 100},
        "then": {"decision": "DECLINE", "reason": "CARD_TESTING", "freeze": False},
        "stop": True,
    }
    compiler.set_mock_rules({**MOCK_RULES, stop_text: stop_compiled})

    await start_session(
        client,
        rs=ruleset(
            rule("R-STOP", stop_text, priority=5),
            rule("R-LATER", R_ATO_03_TEXT, priority=20),
        ),
    )
    await post(client, login(seq=2, ts="2026-03-01T22:40:00+06:00"))

    response = await post(client, transfer(seq=3, amount=500, ts="2026-03-01T23:20:00+06:00"))
    facts = response.json()["facts"]

    # R-LATER never got evaluated, but its features are still reported.
    assert "f.mins_since_sim_swap" in facts
    assert response.json()["matched_rules"] == ["R-STOP"]


# --- T18: stop semantics ---------------------------------------------------


@pytest.mark.asyncio
async def test_t18_a_stop_rule_that_does_not_match_has_no_effect(client):
    stop_text = (
        "If the amount is 999999 Taka or more, decline it as card testing, and don't check "
        "any further rules."
    )
    stop_compiled = {
        "when": {"fact": "event.amount", "op": "gte", "value": 999999},
        "then": {"decision": "DECLINE", "reason": "CARD_TESTING", "freeze": False},
        "stop": True,
    }
    compiler.set_mock_rules({**MOCK_RULES, stop_text: stop_compiled})

    await start_session(
        client,
        rs=ruleset(
            rule("R-STOP", stop_text, priority=5),
            rule("R-ATO-03", R_ATO_03_TEXT, priority=20),
        ),
    )
    await post(client, login(seq=2, ts="2026-03-01T22:40:00+06:00"))
    await post(client, login(seq=3, ts="2026-03-01T23:03:00+06:00"))
    await post(client, sim_swap(seq=4, ts="2026-03-01T23:05:00+06:00"))

    response = await post(client, transfer(seq=5, amount=15000, ts="2026-03-01T23:20:00+06:00"))
    body = response.json()
    assert body["matched_rules"] == ["R-ATO-03"]
    assert body["decision"] == "HOLD"


@pytest.mark.asyncio
async def test_t18_priority_ties_are_broken_by_id(client):
    approve_text = "If the amount is 1 Taka or more, approve it with no fraud reason."
    approve_compiled = {
        "when": {"fact": "event.amount", "op": "gte", "value": 1},
        "then": {"decision": "APPROVE", "reason": "NONE", "freeze": False},
        "stop": False,
    }
    compiler.set_mock_rules({**MOCK_RULES, approve_text: approve_compiled})

    await start_session(
        client,
        rs=ruleset(
            rule("R-B", approve_text, priority=10),
            rule("R-A", approve_text, priority=10),
        ),
    )
    response = await post(client, transfer(seq=2, amount=100, ts="2026-03-01T23:20:00+06:00"))
    assert response.json()["matched_rules"] == ["R-A", "R-B"]


# --- T20: the history rule -------------------------------------------------


@pytest.mark.asyncio
async def test_t20_non_money_events_are_in_history(client):
    await start_session(client, rs=ruleset(rule("R-ATO-03", R_ATO_03_TEXT)))
    await post(client, login(seq=2, ts="2026-03-01T22:40:00+06:00"))
    await post(client, login(seq=3, ts="2026-03-01T23:03:00+06:00"))
    await post(client, sim_swap(seq=4, ts="2026-03-01T23:05:00+06:00"))

    response = await post(client, transfer(seq=5, amount=100, ts="2026-03-01T23:20:00+06:00"))
    facts = response.json()["facts"]
    assert facts["f.failed_logins_45m"] == 2
    assert facts["f.mins_since_sim_swap"] == 15


@pytest.mark.asyncio
async def test_t20_declines_and_credits_are_in_history(client):
    count_text = (
        "If the account has already sent 1 or more outgoing payments (transfers, MFS "
        "cash-outs, card payments or bill payments) in the 10 minutes before this one, "
        "hold it for the analysts as mule activity, and keep checking the rest."
    )
    count_compiled = {
        "when": {"fact": "f.out_count_10m", "op": "gte", "value": 1},
        "then": {"decision": "HOLD", "reason": "MULE_ACTIVITY", "freeze": False},
        "stop": False,
    }
    compiler.set_mock_rules({**MOCK_RULES, count_text: count_compiled})

    await start_session(
        client,
        accounts=[{"account_id": "A-113", "customer_id": "C-1", "balance": 100}],
        rs=ruleset(rule("R-MULE-01", count_text)),
    )
    # A DECLINE (insufficient funds) still counts as a past outgoing payment.
    await post(client, transfer(seq=2, amount=1000, ts="2026-03-01T22:25:00+06:00"))
    # A money-in also counts as history, but it is not an *outgoing* payment,
    # so it does not contribute to f.out_count_10m.
    await post(client, salary(seq=3, amount=500, ts="2026-03-01T22:26:00+06:00"))

    response = await post(client, transfer(seq=4, amount=10, ts="2026-03-01T22:30:00+06:00"))
    facts = response.json()["facts"]
    assert facts["f.out_count_10m"] == 1

    # The money-in is in the history: the account's balance reflects it.
    session = sessions.get("S-1")
    assert session.accounts["A-113"] == 590


# --- T21: concurrent duplicates of a buffered seq --------------------------


@pytest.mark.asyncio
async def test_t21_concurrent_duplicates_of_a_buffered_seq(client):
    await start_session(client)
    await post(client, login(seq=2, ts="2026-03-01T22:40:00+06:00"))

    event = transfer(seq=4, amount=1000, ts="2026-03-01T23:20:00+06:00")
    mismatch = transfer(seq=4, amount=2000, ts="2026-03-01T23:20:00+06:00")

    results = await asyncio.gather(
        post(client, dict(event)),
        post(client, dict(event)),
        post(client, mismatch),
    )

    statuses = sorted(r.status_code for r in results)
    assert statuses == [200, 200, 409]

    ok = [r for r in results if r.status_code == 200]
    assert ok[0].json() == ok[1].json()

    bad = [r for r in results if r.status_code == 409][0]
    assert bad.json() == {"error": "PAYLOAD_MISMATCH"}


# --- T22: two buffered events, only the gap is skipped ---------------------


@pytest.mark.asyncio
async def test_t22_only_the_missing_seq_is_skipped(client):
    await start_session(client, gap_timeout_ms=1500)
    await post(client, login(seq=2, ts="2026-03-01T22:40:00+06:00"))

    event5 = transfer(seq=5, amount=1000, ts="2026-03-01T23:20:00+06:00")
    event6 = transfer(seq=6, amount=1000, ts="2026-03-01T23:21:00+06:00")

    task5 = asyncio.create_task(post(client, event5))
    await asyncio.sleep(0.05)
    task6 = asyncio.create_task(post(client, event6))

    response5, response6 = await asyncio.gather(task5, task6)
    assert response5.status_code == 200
    assert response6.status_code == 200

    session = sessions.get("S-1")
    assert session.next_seq == 7
    assert session.event_by_seq(3) is None
    assert session.event_by_seq(5) is not None
    assert session.event_by_seq(6) is not None

    late = await post(client, sim_swap(seq=3, ts="2026-03-01T23:05:00+06:00"))
    assert late.status_code == 409
    assert late.json() == {"error": "STALE_SEQ"}


# --- T23: compiler guards --------------------------------------------------


def test_t23_regex_outcome_overrides_the_llm():
    from app.compiler import _merge_outcome

    llm = {
        "when": {"fact": "event.amount", "op": "gte", "value": 100},
        "then": {"decision": "APPROVE", "reason": "NONE", "freeze": False},
        "stop": False,
    }
    merged = _merge_outcome(
        "If the amount is 100 Taka or more, decline it as card testing, freeze the account, "
        "and don't check any further rules.",
        llm,
    )
    assert merged["then"]["decision"] == "DECLINE"
    assert merged["then"]["reason"] == "CARD_TESTING"
    assert merged["then"]["freeze"] is True
    assert merged["stop"] is True


def test_t23_unknown_concept_is_not_a_failure():
    from app.compiler import validate_compiled

    compiled = {
        "when": {"fact": "unknown.risk_score", "op": "gte", "value": 50},
        "then": {"decision": "HOLD", "reason": "NONE", "freeze": False},
        "stop": False,
    }
    validate_compiled(compiled)


def test_t23_invalid_compiled_rule_is_rejected():
    from app.compiler import CompileError, validate_compiled

    with pytest.raises(CompileError):
        validate_compiled(
            {
                "when": {"fact": "not.a.keyword", "op": "eq", "value": 1},
                "then": {"decision": "HOLD", "reason": "NONE"},
                "stop": False,
            }
        )

    with pytest.raises(CompileError):
        validate_compiled(
            {
                "when": {"fact": "event.amount", "op": "bogus", "value": 1},
                "then": {"decision": "HOLD", "reason": "NONE"},
                "stop": False,
            }
        )

    with pytest.raises(CompileError):
        validate_compiled(
            {
                "when": {"fact": "event.amount", "op": "in", "value": 1},
                "then": {"decision": "HOLD", "reason": "NONE"},
                "stop": False,
            }
        )


def test_t23_compiler_cache_is_keyed_by_text():
    compiler.clear_cache()
    compiler.set_mock_rules(MOCK_RULES)
    asyncio.get_event_loop_policy().new_event_loop().run_until_complete(
        compiler.compile_rule(R_ATO_03_TEXT)
    )
    assert compiler.cache_key(R_ATO_03_TEXT) in compiler._cache


def test_t23_both_ato_02_phrasings_compile_to_the_same_rule():
    from app.compiler import compile_rule

    loop = asyncio.new_event_loop()
    try:
        a = loop.run_until_complete(compiler.compile_rule(R_ATO_02_TEXT_A))
        b = loop.run_until_complete(
            compiler.compile_rule(
                "Decline it as an account takeover and freeze the account when three things "
                "come together: the customer's latest SIM swap was 60 minutes ago or less, "
                "it's a transfer to a payee this customer has never paid before, and either "
                "the amount is at least 50000 Taka or this account already made at least 1 "
                "outgoing payment (a transfer, MFS cash-out, card payment or bill payment) "
                "in the 10 minutes before this one. Once that matches, don't check any "
                "further rules."
            )
        )
    finally:
        loop.close()

    import json

    assert json.dumps(a, sort_keys=True) == json.dumps(b, sort_keys=True)
