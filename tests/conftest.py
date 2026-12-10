"""Shared pytest fixtures and event builders."""

from __future__ import annotations

import os
import sys
from pathlib import Path

import pytest

os.environ.setdefault("COMPILER_MODE", "mock")

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import httpx  # noqa: E402
from httpx import ASGITransport  # noqa: E402

from app import compiler  # noqa: E402
from app.main import app  # noqa: E402
from app.session import sessions  # noqa: E402


# --- the mock compiled rules ------------------------------------------------

R_ATO_02_TEXT_A = (
    "If the customer's SIM was swapped 60 minutes ago or less, and it's a transfer to a "
    "payee they have never paid before, and on top of both of those either the amount is "
    "50000 Taka or more or the account has already sent 1 or more outgoing payments "
    "(transfers, MFS cash-outs, card payments or bill payments) in the 10 minutes before "
    "this one, then decline it as an account takeover, freeze the account, and don't check "
    "any further rules."
)

R_ATO_02_TEXT_B = (
    "Decline it as an account takeover and freeze the account when three things come "
    "together: the customer's latest SIM swap was 60 minutes ago or less, it's a transfer "
    "to a payee this customer has never paid before, and either the amount is at least "
    "50000 Taka or this account already made at least 1 outgoing payment (a transfer, "
    "MFS cash-out, card payment or bill payment) in the 10 minutes before this one. Once "
    "that matches, don't check any further rules."
)

R_ATO_03_TEXT = (
    "If the customer has failed to log in 2 or more times in the 45 minutes before this "
    "event, and their SIM was swapped 60 minutes ago or less, hold it for the analysts as "
    "an account takeover, and keep checking the rest."
)

R_ATO_02_COMPILED = {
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

R_ATO_03_COMPILED = {
    "when": {
        "all": [
            {"fact": "f.failed_logins_45m", "op": "gte", "value": 2},
            {"fact": "f.mins_since_sim_swap", "op": "lte", "value": 60},
        ]
    },
    "then": {"decision": "HOLD", "reason": "ACCOUNT_TAKEOVER", "freeze": False},
    "stop": False,
}

MOCK_RULES = {
    R_ATO_02_TEXT_A: R_ATO_02_COMPILED,
    R_ATO_02_TEXT_B: R_ATO_02_COMPILED,
    R_ATO_03_TEXT: R_ATO_03_COMPILED,
}


@pytest.fixture(autouse=True)
def _reset_state():
    """Every test starts with a clean registry and compiler state."""
    sessions.clear()
    compiler.clear_cache()
    compiler.set_mock_rules(MOCK_RULES)
    compiler.mock_failure = None
    yield
    sessions.clear()


@pytest.fixture
async def client():
    """An httpx client bound to the ASGI app."""
    transport = ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as c:
        yield c


# --- event builders ---------------------------------------------------------


def customer(cid: str = "C-1", **overrides) -> dict:
    block = {
        "id": cid,
        "segment": "GENERAL",
        "age_band": "26-35",
        "account_age_days": 400,
        "last_active_days": 1,
        "avg_monthly_out": 50000,
        "home_geo": "Dhaka",
    }
    block.update(overrides)
    return block


def ruleset(*rules: dict, default_decision: str = "APPROVE", default_reason: str = "NONE") -> dict:
    return {
        "version": "R-1",
        "default": {"decision": default_decision, "reason": default_reason},
        "rules": list(rules),
    }


def rule(rid: str, text: str, priority: int = 10, enabled: bool = True) -> dict:
    return {"id": rid, "priority": priority, "enabled": enabled, "text": text}


def session_start(
    session_id: str = "S-1",
    seq: int = 1,
    accounts: list[dict] | None = None,
    rs: dict | None = None,
    ts: str = "2026-03-01T22:00:00+06:00",
    hold_capacity_per_hour: int = 5,
    gap_timeout_ms: int = 1500,
) -> dict:
    if accounts is None:
        accounts = [{"account_id": "A-113", "customer_id": "C-1", "balance": 80000}]
    if rs is None:
        rs = ruleset()
    return {
        "session_id": session_id,
        "seq": seq,
        "type": "SESSION_START",
        "ts": ts,
        "received_at": ts,
        "config": {
            "night_start": ts,
            "night_end": "2026-03-02T06:00:00+06:00",
            "hold_capacity_per_hour": hold_capacity_per_hour,
            "gap_timeout_ms": gap_timeout_ms,
            "accounts": accounts,
            "rules": rs,
        },
    }


def envelope(session_id: str, seq: int, etype: str, ts: str, **extra) -> dict:
    event = {
        "session_id": session_id,
        "seq": seq,
        "type": etype,
        "ts": ts,
        "received_at": ts,
    }
    event.update(extra)
    return event


def transfer(
    session_id: str = "S-1",
    seq: int = 2,
    amount: int = 1000,
    account_id: str = "A-113",
    ts: str = "2026-03-01T22:30:00+06:00",
    rail: str = "NPSB",
    first_seen: str | None = "2025-01-01",
    cust: dict | None = None,
    geo: str = "Dhaka",
    device_id: str = "DEV-1",
    **extra,
) -> dict:
    return envelope(
        session_id,
        seq,
        "TRANSFER",
        ts,
        customer=cust or customer(),
        account_id=account_id,
        amount=amount,
        rail=rail,
        device_id=device_id,
        geo=geo,
        counterparty={
            "account_id": "X-771",
            "bank": "Bank",
            "name": "Payee",
            "first_seen": first_seen,
        },
        **extra,
    )


def login(
    session_id: str = "S-1",
    seq: int = 2,
    success: bool = False,
    ts: str = "2026-03-01T22:40:00+06:00",
    device_id: str = "DEV-1",
    cust: dict | None = None,
) -> dict:
    return envelope(
        session_id,
        seq,
        "LOGIN",
        ts,
        customer=cust or customer(),
        device_id=device_id,
        geo="Dhaka",
        success=success,
    )


def sim_swap(
    session_id: str = "S-1",
    seq: int = 3,
    ts: str = "2026-03-01T23:05:00+06:00",
    cust: dict | None = None,
) -> dict:
    return envelope(session_id, seq, "SIM_SWAP", ts, customer=cust or customer())


def card_txn(
    session_id: str = "S-1",
    seq: int = 2,
    amount: int = 500,
    account_id: str = "A-113",
    ts: str = "2026-03-01T22:30:00+06:00",
    card_id: str = "CARD-1",
    cust: dict | None = None,
    **extra,
) -> dict:
    return envelope(
        session_id,
        seq,
        "CARD_TXN",
        ts,
        customer=cust or customer(),
        account_id=account_id,
        amount=amount,
        card_id=card_id,
        merchant={"id": "M-1", "category": "GROCERY", "country": "BD"},
        entry_mode="POS",
        **extra,
    )


def cashout(
    session_id: str = "S-1",
    seq: int = 2,
    amount: int = 5000,
    account_id: str = "A-113",
    ts: str = "2026-03-01T22:30:00+06:00",
    agent_id: str = "AG-1",
    cust: dict | None = None,
    **extra,
) -> dict:
    return envelope(
        session_id,
        seq,
        "MFS_CASHOUT",
        ts,
        customer=cust or customer(),
        account_id=account_id,
        amount=amount,
        agent_id=agent_id,
        geo="Dhaka",
        **extra,
    )


def bill_pay(
    session_id: str = "S-1",
    seq: int = 2,
    amount: int = 900,
    account_id: str = "A-113",
    ts: str = "2026-03-01T22:30:00+06:00",
    cust: dict | None = None,
) -> dict:
    return envelope(
        session_id,
        seq,
        "BILL_PAY",
        ts,
        customer=cust or customer(),
        account_id=account_id,
        amount=amount,
        biller_category="UTILITY",
    )


def salary(
    session_id: str = "S-1",
    seq: int = 2,
    amount: int = 5000,
    account_id: str = "A-113",
    ts: str = "2026-03-01T22:30:00+06:00",
    cust: dict | None = None,
) -> dict:
    return envelope(
        session_id,
        seq,
        "SALARY_CREDIT",
        ts,
        customer=cust or customer(),
        account_id=account_id,
        amount=amount,
        source="EMPLOYER",
    )


def verdict(
    session_id: str = "S-1",
    seq: int = 3,
    ref_seq: int = 2,
    v: str = "FRAUD",
    ts: str = "2026-03-01T23:00:00+06:00",
) -> dict:
    return envelope(session_id, seq, "ANALYST_VERDICT", ts, ref_seq=ref_seq, verdict=v)
