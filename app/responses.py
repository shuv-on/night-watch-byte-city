"""Response builders (spec section 11)."""

from __future__ import annotations


def ack() -> dict:
    """The plain ACK used for every non-money event and a successful
    SESSION_START / RULES_UPDATE."""
    return {
        "decision": "ACK",
        "reason_codes": ["NONE"],
        "matched_rules": [],
        "actions": [],
    }


def error(code: str) -> dict:
    """An error body."""
    return {"error": code}


def money_response(
    decision: str,
    reason_codes: list[str],
    matched_rules: list[str],
    actions: list[dict],
    balance_after: int,
    explanation: str,
    facts: dict | None = None,
) -> dict:
    """A money-event response.

    ``facts`` is only included when the event actually reached the rule engine
    (spec 7, steps 2/3 may omit it).
    """
    body = {
        "decision": decision,
        "reason_codes": reason_codes,
        "matched_rules": matched_rules,
        "actions": actions,
        "balance_after": balance_after,
        "explanation": explanation,
    }
    if facts is not None:
        body["facts"] = facts
    return body


def freeze_action(account_id: str) -> dict:
    return {"type": "FREEZE", "account_id": account_id}
