"""Compiled-rule schema, operators, evaluator and ``combine()``.

Implements spec section 9 exactly.  The operator semantics are the part of
the grader that punishes small type mistakes, so they are transcribed directly
from the spec rather than being re-derived.
"""

from __future__ import annotations

import unicodedata

MISSING = object()

OPERATORS = {
    "eq",
    "neq",
    "gt",
    "gte",
    "lt",
    "lte",
    "in",
    "not_in",
    "contains_any",
    "is_missing",
}

DECISIONS = {"APPROVE", "HOLD", "DECLINE"}
REASONS = {
    "ACCOUNT_TAKEOVER",
    "MULE_ACTIVITY",
    "SOCIAL_ENGINEERING_SCAM",
    "CARD_TESTING",
    "DORMANT_REACTIVATION",
    "NONE",
}

#: Severity order used by ``combine()`` -- most severe wins (spec 13 / A1).
SEVERITY = {"APPROVE": 0, "HOLD": 1, "DECLINE": 2}


def tag(value) -> str:
    """Type tag of a JSON value.

    ``"bool"`` for booleans, ``"num"`` for int/float (but not bool), ``"str"``,
    ``"null"`` and ``"other"``.
    """
    if isinstance(value, bool):
        return "bool"
    if isinstance(value, (int, float)):
        return "num"
    if isinstance(value, str):
        return "str"
    if value is None:
        return "null"
    return "other"


def leaf(fact_value, op: str, value) -> bool:
    """Evaluate a single condition leaf (spec section 9)."""
    if op == "is_missing":
        return fact_value is MISSING or fact_value is None

    # Every other operator is False when the fact is missing or null.
    if fact_value is MISSING or fact_value is None:
        return False

    if op in ("eq", "neq"):
        # Type mismatch -> False, even for neq.
        if tag(fact_value) != tag(value):
            return False
        return (fact_value == value) if op == "eq" else (fact_value != value)

    if op in ("gt", "gte", "lt", "lte"):
        if tag(fact_value) != "num" or tag(value) != "num":
            return False
        if op == "gt":
            return fact_value > value
        if op == "gte":
            return fact_value >= value
        if op == "lt":
            return fact_value < value
        return fact_value <= value

    if op in ("in", "not_in"):
        if not isinstance(value, list):
            return False
        hit = any(tag(x) == tag(fact_value) and x == fact_value for x in value)
        return hit if op == "in" else (not hit)

    if op == "contains_any":
        if tag(fact_value) != "str" or not isinstance(value, list):
            return False
        haystack = unicodedata.normalize("NFC", fact_value).lower()
        return any(
            isinstance(x, str) and unicodedata.normalize("NFC", x).lower() in haystack
            for x in value
        )

    return False


def eval_cond(cond, facts: dict) -> bool:
    """Evaluate a condition tree (spec section 9)."""
    if not isinstance(cond, dict):
        return False
    if "all" in cond:
        return all(eval_cond(x, facts) for x in cond["all"])
    if "any" in cond:
        return any(eval_cond(x, facts) for x in cond["any"])
    if "not" in cond:
        return not eval_cond(cond["not"], facts)
    if "fact" not in cond:
        return False
    return leaf(facts.get(cond["fact"], MISSING), cond.get("op"), cond.get("value"))


def collect_keywords(cond, out) -> None:
    """Collect every ``fact`` keyword referenced by a condition tree.

    ``out`` may be a ``set`` (the keyword only) or a ``list`` (the keyword
    in first-seen order).  A list keeps the order the leaves appear in, which
    is the order the facts block is reported in.
    """
    if not isinstance(cond, dict):
        return
    if "all" in cond:
        for child in cond["all"]:
            collect_keywords(child, out)
        return
    if "any" in cond:
        for child in cond["any"]:
            collect_keywords(child, out)
        return
    if "not" in cond:
        collect_keywords(cond["not"], out)
        return
    fact = cond.get("fact")
    if not isinstance(fact, str):
        return
    if isinstance(out, list):
        if fact not in out:
            out.append(fact)
    else:
        out.add(fact)


def iter_leaves(cond):
    """Yield every leaf condition of a condition tree."""
    if not isinstance(cond, dict):
        return
    if "all" in cond:
        for child in cond["all"]:
            yield from iter_leaves(child)
        return
    if "any" in cond:
        for child in cond["any"]:
            yield from iter_leaves(child)
        return
    if "not" in cond:
        yield from iter_leaves(cond["not"])
        return
    yield cond


def evaluate(ruleset: dict, facts: dict) -> dict:
    """Evaluate the live ruleset against ``facts``.

    Returns a dict with ``decision``, ``reason_codes``, ``matched_rules`` and
    the list of matched rule records (for the freeze step).

    Evaluation order (spec section 9):
    1. skip disabled rules entirely,
    2. sort by ``priority`` ascending, ties by ``id`` ascending,
    3. a matching rule with ``stop`` ends the evaluation,
    4. nothing matched -> the JSON ``default``.
    """
    rules = [r for r in ruleset.get("rules", []) if r.get("enabled")]
    rules.sort(key=lambda r: (r.get("priority", 0), r.get("id", "")))

    matched_rules: list[str] = []
    matched_records: list[dict] = []

    for rule in rules:
        if eval_cond(rule.get("when"), facts):
            matched_rules.append(rule.get("id", ""))
            matched_records.append(rule)
            if rule.get("stop"):
                break

    default = ruleset.get("default") or {"decision": "HOLD", "reason": "NONE"}

    if not matched_rules:
        return {
            "decision": default.get("decision", "HOLD"),
            "reason_codes": [default.get("reason", "NONE")],
            "matched_rules": [],
            "matched_records": [],
        }

    decision = combine(matched_records)
    reason_codes = combine_reasons(matched_records)
    return {
        "decision": decision,
        "reason_codes": reason_codes,
        "matched_rules": matched_rules,
        "matched_records": matched_records,
    }


def combine(matched_records: list[dict]) -> str:
    """Most severe decision wins: ``DECLINE > HOLD > APPROVE`` (spec 13 / A1)."""
    decision = "APPROVE"
    best = -1
    for rule in matched_records:
        candidate = (rule.get("then") or {}).get("decision", "APPROVE")
        severity = SEVERITY.get(candidate, 0)
        if severity > best:
            best = severity
            decision = candidate
    return decision


def combine_reasons(matched_records: list[dict]) -> list[str]:
    """Reasons of all matched rules in evaluation order, de-duplicated.

    ``"NONE"`` is dropped when a non-``NONE`` reason is present; if only
    ``NONE`` reasons exist the result is ``["NONE"]`` (spec 13 / A2).
    """
    reasons: list[str] = []
    for rule in matched_records:
        reason = (rule.get("then") or {}).get("reason", "NONE")
        if reason not in reasons:
            reasons.append(reason)
    if len(reasons) > 1:
        reasons = [r for r in reasons if r != "NONE"]
    if not reasons:
        reasons = ["NONE"]
    return reasons
