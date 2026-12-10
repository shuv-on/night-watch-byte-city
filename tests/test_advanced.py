"""Tests for features that need extra setup: beneficiary adds, freezes,
payee confirmation and the built-in fact edge cases."""

from __future__ import annotations

import pytest

from app.facts import build_facts, compute_all
from app.rules import MISSING
from app.session import Session
from app.timeutil import ts_epoch
from tests.conftest import (
    MOCK_RULES,
    customer,
    envelope,
    login,
    rule,
    ruleset,
    session_start,
    transfer,
)

pytestmark = pytest.mark.asyncio


def epoch(ts: str) -> int:
    return ts_epoch(ts)


async def post(client, event):
    return await client.post("/decide", json=event)


def beneficiary_add(session_id="S-1", seq=2, ts="2026-03-01T22:10:00+06:00",
                    beneficiary_account="X-771", cust=None):
    return envelope(
        session_id,
        seq,
        "BENEFICIARY_ADD",
        ts,
        customer=cust or customer(),
        beneficiary={"account_id": beneficiary_account, "bank": "Bank", "name": "Payee"},
    )


async def test_beneficiary_add_feeds_the_mins_since_feature(client):
    await post(client, session_start(session_id="S-BEN"))
    await post(client, beneficiary_add("S-BEN", seq=2, ts="2026-03-01T22:10:00+06:00"))

    response = await post(
        client,
        transfer("S-BEN", seq=3, ts="2026-03-01T22:30:00+06:00"),
    )
    assert response.status_code == 200

    session = response and None  # keep the linter quiet
    from app.session import sessions

    state = sessions.get("S-BEN")
    assert state.beneficiary_adds == [("C-1", "X-771", epoch("2026-03-01T22:10:00+06:00"))]


async def test_the_mins_since_beneficiary_add_fact_is_computed(client):
    await post(client, session_start(session_id="S-BEN2"))
    await post(client, beneficiary_add("S-BEN2", seq=2, ts="2026-03-01T22:10:00+06:00"))

    from app.session import sessions

    state = sessions.get("S-BEN2")
    current = transfer("S-BEN2", seq=3, ts="2026-03-01T22:30:00+06:00")
    t = epoch(current["ts"])

    value = build_facts(["counterparty.mins_since_beneficiary_add"], state, current, t)
    assert value["counterparty.mins_since_beneficiary_add"] == 20


async def test_the_mins_since_beneficiary_add_fact_is_missing_without_one(client):
    await post(client, session_start(session_id="S-BEN3"))

    from app.session import sessions

    state = sessions.get("S-BEN3")
    current = transfer(seq=2, ts="2026-03-01T22:30:00+06:00")
    t = epoch(current["ts"])

    value = build_facts(["counterparty.mins_since_beneficiary_add"], state, current, t)
    assert value["counterparty.mins_since_beneficiary_add"] is None


async def test_a_beneficiary_add_for_another_payee_does_not_count(client):
    await post(client, session_start(session_id="S-BEN4"))
    await post(client, beneficiary_add("S-BEN4", seq=2, ts="2026-03-01T22:10:00+06:00",
                                       beneficiary_account="X-OTHER"))

    from app.session import sessions

    state = sessions.get("S-BEN4")
    current = transfer("S-BEN2", seq=3, ts="2026-03-01T22:30:00+06:00")
    t = epoch(current["ts"])

    value = build_facts(["counterparty.mins_since_beneficiary_add"], state, current, t)
    assert value["counterparty.mins_since_beneficiary_add"] is None


async def test_a_beneficiary_add_by_another_customer_does_not_count(client):
    await post(client, session_start(session_id="S-BEN5"))
    await post(client, beneficiary_add("S-BEN5", seq=2, ts="2026-03-01T22:10:00+06:00",
                                       cust=customer("C-OTHER")))

    from app.session import sessions

    state = sessions.get("S-BEN5")
    current = transfer("S-BEN2", seq=3, ts="2026-03-01T22:30:00+06:00")
    t = epoch(current["ts"])

    value = build_facts(["counterparty.mins_since_beneficiary_add"], state, current, t)
    assert value["counterparty.mins_since_beneficiary_add"] is None


async def test_the_geo_is_home_fact_is_missing_without_a_geo(client):
    """CARD_TXN has no geo, so txn.geo_is_home is missing."""
    await post(client, session_start(session_id="S-GEO"))

    from app.session import sessions

    state = sessions.get("S-GEO")
    current = {
        "type": "CARD_TXN",
        "amount": 100,
        "account_id": "A-113",
        "card_id": "C1",
        "customer": customer(home_geo="Dhaka"),
        "ts": "2026-03-01T23:00:00+06:00",
    }
    t = epoch(current["ts"])

    value = build_facts(["txn.geo_is_home"], state, current, t)
    assert value["txn.geo_is_home"] is None


async def test_the_geo_is_home_fact_compares_with_home_geo(client):
    await post(client, session_start(session_id="S-GEO2"))

    from app.session import sessions

    state = sessions.get("S-GEO2")
    current = transfer("S-GEO2", seq=2, geo="Chattogram", ts="2026-03-01T23:00:00+06:00")
    t = epoch(current["ts"])

    value = build_facts(["txn.geo_is_home"], state, current, t)
    assert value["txn.geo_is_home"] is False


async def test_the_amount_pct_fact_floors(client):
    await post(client, session_start(session_id="S-PCT"))

    from app.session import sessions

    state = sessions.get("S-PCT")
    current = transfer("S-PCT", seq=2, amount=333, ts="2026-03-01T23:00:00+06:00")
    current["customer"]["avg_monthly_out"] = 1000
    t = epoch(current["ts"])

    value = build_facts(["txn.amount_pct_of_monthly_avg"], state, current, t)
    assert value["txn.amount_pct_of_monthly_avg"] == 33


async def test_the_amount_pct_fact_uses_a_minimum_of_one(client):
    await post(client, session_start(session_id="S-PCT2"))

    from app.session import sessions

    state = sessions.get("S-PCT2")
    current = transfer("S-PCT2", seq=2, amount=7, ts="2026-03-01T23:00:00+06:00")
    current["customer"]["avg_monthly_out"] = 0
    t = epoch(current["ts"])

    value = build_facts(["txn.amount_pct_of_monthly_avg"], state, current, t)
    assert value["txn.amount_pct_of_monthly_avg"] == 700


async def test_a_confirmed_fraud_payee_is_reported(client):
    """A FRAUD verdict marks the payee; later transfers see it."""
    from app import compiler

    await post(client, session_start(session_id="S-FR"))
    await post(client, transfer("S-FR", seq=2, ts="2026-03-01T23:00:00+06:00"))

    verdict = envelope("S-FR", 3, "ANALYST_VERDICT", "2026-03-01T23:05:00+06:00",
                       ref_seq=2, verdict="FRAUD")
    await post(client, verdict)

    from app.session import sessions

    state = sessions.get("S-FR")
    assert "X-771" in state.fraud_payees

    current = transfer("S-FR", seq=4, ts="2026-03-01T23:10:00+06:00")
    t = epoch(current["ts"])
    value = build_facts(["counterparty.confirmed_fraud"], state, current, t)
    assert value["counterparty.confirmed_fraud"] is True


async def test_the_account_balance_fact_is_the_balance_before_the_event(client):
    """The balance is the available balance just before this event."""
    from app import compiler

    await post(client, session_start(session_id="S-BAL"))
    await post(client, transfer("S-BAL", seq=2, amount=1000, ts="2026-03-01T23:00:00+06:00"))

    from app.session import sessions

    state = sessions.get("S-BAL")
    assert state.accounts["A-113"] == 79000

    current = transfer("S-BAL", seq=3, amount=2000, ts="2026-03-01T23:01:00+06:00")
    t = epoch(current["ts"])
    value = build_facts(["account.balance"], state, current, t)
    assert value["account.balance"] == 79000


async def test_the_facts_block_omits_unknown_keywords(client):
    """A rule that reads an unknown concept reports nothing for it."""
    from app import compiler

    text = (
        "If the risk score is 50 or more, decline it as card testing, and don't check any "
        "further rules."
    )
    compiler.set_mock_rules(
        {
            **MOCK_RULES,
            text: {
                "when": {"fact": "unknown.risk_score", "op": "gte", "value": 50},
                "then": {"decision": "DECLINE", "reason": "CARD_TESTING", "freeze": False},
                "stop": True,
            },
        }
    )

    await post(client, session_start(session_id="S-UNK", rs=ruleset(rule("R-UNK", text))))

    response = await post(client, transfer("S-UNK", seq=2, amount=100, ts="2026-03-01T23:00:00+06:00"))
    body = response.json()
    # The unknown fact is missing, so the rule does not match.
    assert body["decision"] == "APPROVE"
    assert body["matched_rules"] == []
    assert body["facts"] == {}
