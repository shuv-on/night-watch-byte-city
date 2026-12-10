"""The money pipeline and analyst verdicts (spec sections 7 and 8).

Exact order of the pipeline for a money event:

1. money coming in  -> APPROVE, credit, no rules;
2. frozen account   -> DECLINE ``ACCOUNT_FROZEN``;
3. insufficient funds -> DECLINE ``INSUFFICIENT_FUNDS``;
4. rule engine      -> decision / reason_codes / matched_rules / facts;
5. hold capacity    -> HOLD may become APPROVE ``HOLD_CAPACITY_EXCEEDED``;
6. freeze           -> DECLINE + a freeze rule -> FREEZE action;
7. apply & store    -> debit / reserve / credit.
"""

from __future__ import annotations

from .facts import build_facts, compute_all
from .responses import ack, freeze_action, money_response
from .rules import collect_keywords, evaluate
from .session import Hold, Session, event_epoch
from .timeutil import dhaka_hour_key
from .validation import MONEY_IN_TYPES, MONEY_OUT_TYPES, MONEY_TYPES

#: System reason codes that replace the rule reasons.
FROZEN_REASON = "ACCOUNT_FROZEN"
INSUFFICIENT_REASON = "INSUFFICIENT_FUNDS"
CAPACITY_REASON = "HOLD_CAPACITY_EXCEEDED"


def ruleset_keywords(ruleset: dict | None) -> list[str]:
    """Every keyword read by an enabled rule of the live ruleset.

    Includes keywords of rules that were skipped by an earlier ``stop``
    (spec 11).

    The order is the order the keywords are first read: rule by rule in
    priority order, and within a rule in the order its leaves appear.  The
    facts block is reported in that order.
    """
    keywords: list[str] = []
    if not ruleset:
        return keywords
    for rule in ruleset.get("rules", []):
        if not rule.get("enabled"):
            continue
        collect_keywords(rule.get("when"), keywords)
    return keywords


def apply_verdict(session: Session, event: dict) -> None:
    """Apply an ``ANALYST_VERDICT`` to the session state (spec section 8).

    Always a plain ACK; the money effect depends on the referenced hold.
    """
    ref_seq = event.get("ref_seq")
    verdict = event.get("verdict")
    if not isinstance(ref_seq, int) or isinstance(ref_seq, bool):
        return

    hold = session.holds.get(ref_seq)

    # A FRAUD verdict on a processed TRANSFER confirms the payee as fraud.
    if verdict == "FRAUD":
        record = session.event_by_seq(ref_seq)
        if record is not None and record.get("type") == "TRANSFER":
            counterparty = record.get("counterparty") or {}
            cp_account = counterparty.get("account_id")
            if cp_account is not None:
                session.fraud_payees.add(cp_account)

    if hold is None or hold.status != "open":
        return

    if verdict == "FRAUD":
        # Release the reservation.
        session.accounts[hold.account] = session.accounts.get(hold.account, 0) + hold.amount
        hold.status = "released"
    elif verdict == "LEGIT":
        # Capture: the debit is already taken, only the receiver is credited.
        hold.status = "captured"
        if hold.rail == "INTERNAL" and hold.cp_account is not None:
            session.accounts[hold.cp_account] = session.accounts.get(hold.cp_account, 0) + hold.amount


def record_beneficiary_add(session: Session, event: dict, epoch: int) -> None:
    """Remember a beneficiary addition (used by
    ``counterparty.mins_since_beneficiary_add``)."""
    customer = event.get("customer") or {}
    beneficiary = event.get("beneficiary") or {}
    customer_id = customer.get("id")
    account_id = beneficiary.get("account_id")
    if customer_id is None or account_id is None:
        return
    session.beneficiary_adds.append((customer_id, account_id, epoch))


def process_money_event(session: Session, event: dict, epoch: int) -> dict:
    """Run the money pipeline for a money event and return the response body."""
    etype = event.get("type")
    account_id = event.get("account_id")
    amount = event.get("amount")

    # --- 1. money coming in -------------------------------------------------
    if etype in MONEY_IN_TYPES:
        session.accounts[account_id] = session.accounts.get(account_id, 0) + amount
        balance_after = session.accounts[account_id]
        return money_response(
            "APPROVE",
            ["NONE"],
            [],
            [],
            balance_after,
            f"APPROVE: credited {amount} to {account_id}; balance {balance_after}",
            facts=None,
        )

    # --- 2. frozen ----------------------------------------------------------
    if account_id in session.frozen:
        balance_after = session.accounts.get(account_id, 0)
        return money_response(
            "DECLINE",
            [FROZEN_REASON],
            [],
            [],
            balance_after,
            f"DECLINE: account {account_id} is frozen",
            facts=None,
        )

    # --- 3. insufficient funds ---------------------------------------------
    balance = session.accounts.get(account_id, 0)
    if balance < amount:
        return money_response(
            "DECLINE",
            [INSUFFICIENT_REASON],
            [],
            [],
            balance,
            f"DECLINE: insufficient funds (balance {balance} < {amount})",
            facts=None,
        )

    # --- 4. rule engine -----------------------------------------------------
    keywords = ruleset_keywords(session.ruleset)
    # The evaluator also needs the event.* keys; the reported facts block does
    # not contain them.
    eval_facts = build_facts(keywords, session, event, epoch)
    facts = compute_all(keywords, session, event, epoch)

    if session.ruleset is None or not session.ruleset.get("rules"):
        # A ruleset whose SESSION_START failed to compile has no rules: the
        # JSON default decides, matched_rules is empty and facts is empty.
        result = {
            "decision": (session.ruleset or {}).get("default", {}).get("decision", "HOLD"),
            "reason_codes": [(session.ruleset or {}).get("default", {}).get("reason", "NONE")],
            "matched_rules": [],
            "matched_records": [],
        }
    else:
        result = evaluate(session.ruleset, eval_facts)

    decision = result["decision"]
    reason_codes = result["reason_codes"]
    matched_rules = result["matched_rules"]
    matched_records = result["matched_records"]

    # --- 5. hold capacity ---------------------------------------------------
    if decision == "HOLD":
        bucket = dhaka_hour_key(epoch)
        if session.hold_used.get(bucket, 0) >= session.hold_capacity_per_hour:
            decision = "APPROVE"
            reason_codes = [CAPACITY_REASON]
        else:
            session.hold_used[bucket] = session.hold_used.get(bucket, 0) + 1

    # --- 6. freeze ----------------------------------------------------------
    actions: list[dict] = []
    if decision == "DECLINE":
        for rule in matched_records:
            then = rule.get("then") or {}
            if then.get("decision") == "DECLINE" and then.get("freeze"):
                actions.append(freeze_action(account_id))
                session.frozen.add(account_id)
                break

    # --- 7. apply & store ---------------------------------------------------
    if decision == "APPROVE":
        session.accounts[account_id] = session.accounts.get(account_id, 0) - amount
        if etype == "TRANSFER" and event.get("rail") == "INTERNAL":
            cp_account = (event.get("counterparty") or {}).get("account_id")
            if cp_account is not None:
                session.accounts[cp_account] = session.accounts.get(cp_account, 0) + amount
    elif decision == "HOLD":
        session.accounts[account_id] = session.accounts.get(account_id, 0) - amount
        cp_account = None
        if etype == "TRANSFER":
            cp_account = (event.get("counterparty") or {}).get("account_id")
        session.holds[event.get("seq")] = Hold(
            account=account_id,
            amount=amount,
            status="open",
            rail=event.get("rail") if etype == "TRANSFER" else None,
            cp_account=cp_account,
        )

    balance_after = session.accounts.get(account_id, 0)

    explanation = _explain(decision, reason_codes, matched_rules, facts, session, event)

    return money_response(
        decision,
        reason_codes,
        matched_rules,
        actions,
        balance_after,
        explanation,
        facts=facts,
    )


def _explain(decision, reason_codes, matched_rules, facts, session: Session, event: dict) -> str:
    """A human-readable explanation.  Not graded, but must be present."""
    if matched_rules:
        head = f"{decision} by {', '.join(matched_rules)} ({', '.join(reason_codes)})"
    else:
        head = f"{decision} ({', '.join(reason_codes)})"
    if facts:
        detail = ", ".join(f"{k}={_render_value(v)}" for k, v in facts.items())
        return f"{head}; facts: {detail}."
    return head


def _render_value(value) -> str:
    """Render a fact value the way the reference implementation does.

    Booleans are lower-case, so a fact reads ``true`` and not ``True``.
    """
    if isinstance(value, bool):
        return "true" if value else "false"
    if value is None:
        return "null"
    return str(value)


def process_event(session: Session, event: dict) -> tuple[int, dict]:
    """Process one event in seq order and return ``(status, body)``.

    Every valid, non-duplicate processed event is appended to the session
    history (spec 5, HISTORY RULE).
    """
    etype = event.get("type")
    epoch = event_epoch(event)
    seq = event.get("seq")

    if etype == "SESSION_START":
        config = event.get("config") or {}
        session.config = config
        session.accounts = {
            account["account_id"]: account["balance"]
            for account in config.get("accounts", [])
            if isinstance(account, dict) and "account_id" in account
        }
        session.ruleset = session.compiled_ruleset
        session.ruleset_ok = session.compiled_ruleset is not None
        session.append_history(event, epoch)
        return 200, ack()

    if etype == "RULES_UPDATE":
        if session.compiled_ruleset is not None:
            session.ruleset = session.compiled_ruleset
            session.ruleset_ok = True
        session.append_history(event, epoch)
        return 200, ack()

    if etype == "ANALYST_VERDICT":
        apply_verdict(session, event)
        session.append_history(event, epoch)
        return 200, ack()

    if etype == "BENEFICIARY_ADD":
        record_beneficiary_add(session, event, epoch)
        session.append_history(event, epoch)
        return 200, ack()

    if etype in MONEY_TYPES:
        body = process_money_event(session, event, epoch)
        session.append_history(event, epoch)
        return 200, body

    # Every other non-money event.
    session.append_history(event, epoch)
    return 200, ack()
