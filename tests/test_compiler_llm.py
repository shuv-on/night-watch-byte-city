"""T19 -- golden compiler tests against a live LLM.

Skipped unless ``LLM_API_KEY`` is set.  These are the only tests that may
call a live LLM.

The compiler mode is forced to ``live`` for these tests, because the rest of
the suite runs in ``mock`` mode and the mock table holds these very
sentences.  Without the override these three tests would pass against the
mock in milliseconds and would never touch the provider.
"""

from __future__ import annotations

import json
import os

import pytest

from app import compiler

pytestmark = [
    pytest.mark.llm,
    pytest.mark.skipif(
        not os.environ.get("LLM_API_KEY"),
        reason="LLM_API_KEY is not set",
    ),
]


@pytest.fixture(autouse=True)
def _live_compiler():
    """Compile these three sentences with the real provider."""
    previous = os.environ.get("COMPILER_MODE")
    os.environ["COMPILER_MODE"] = "live"
    try:
        yield
    finally:
        if previous is None:
            os.environ.pop("COMPILER_MODE", None)
        else:
            os.environ["COMPILER_MODE"] = previous

R_ATO_02_A = (
    "If the customer's SIM was swapped 60 minutes ago or less, and it's a transfer to a "
    "payee they have never paid before, and on top of both of those either the amount is "
    "50000 Taka or more or the account has already sent 1 or more outgoing payments "
    "(transfers, MFS cash-outs, card payments or bill payments) in the 10 minutes before "
    "this one, then decline it as an account takeover, freeze the account, and don't check "
    "any further rules."
)

R_ATO_02_B = (
    "Decline it as an account takeover and freeze the account when three things come "
    "together: the customer's latest SIM swap was 60 minutes ago or less, it's a transfer "
    "to a payee this customer has never paid before, and either the amount is at least "
    "50000 Taka or this account already made at least 1 outgoing payment (a transfer, "
    "MFS cash-out, card payment or bill payment) in the 10 minutes before this one. Once "
    "that matches, don't check any further rules."
)

R_ATO_03 = (
    "If the customer has failed to log in 2 or more times in the 45 minutes before this "
    "event, and their SIM was swapped 60 minutes ago or less, hold it for the analysts as "
    "an account takeover, and keep checking the rest."
)

EXPECTED_ATO_02 = {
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

EXPECTED_ATO_03 = {
    "when": {
        "all": [
            {"fact": "f.failed_logins_45m", "op": "gte", "value": 2},
            {"fact": "f.mins_since_sim_swap", "op": "lte", "value": 60},
        ]
    },
    "then": {"decision": "HOLD", "reason": "ACCOUNT_TAKEOVER", "freeze": False},
    "stop": False,
}


def canonical(value) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"))


async def test_t19_ato_02_phrasing_a():
    compiled = await compiler.compile_rule(R_ATO_02_A)
    assert canonical(compiled) == canonical(EXPECTED_ATO_02)


async def test_t19_ato_02_phrasing_b():
    compiled = await compiler.compile_rule(R_ATO_02_B)
    assert canonical(compiled) == canonical(EXPECTED_ATO_02)


async def test_t19_ato_03():
    compiled = await compiler.compile_rule(R_ATO_03)
    assert canonical(compiled) == canonical(EXPECTED_ATO_03)
