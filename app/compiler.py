"""The English -> compiled rule compiler (spec section 12).

Design:

* ``compile_rule`` asks an LLM for the ``when`` tree and extracts the outcome
  (``decision`` / ``reason`` / ``freeze`` / ``stop``) deterministically with
  regexes, so the LLM can never get the outcome wrong (spec 12.2b).
* The result is validated locally (hard guard G1) and cached by SHA-256 of
  the exact text.
* ``COMPILER_MODE=mock`` injects pre-compiled rules from a dict, so the test
  suite never calls a live LLM.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import os
import re
from dataclasses import dataclass

from .env import load_env
from .facts import ALL_FEATURES, BUILTIN_FACTS
from .rules import DECISIONS, OPERATORS, REASONS

# A local .env file fills in anything not already in the environment.
load_env()

# --- keyword vocabulary ----------------------------------------------------

#: The contest allows 8 s per event.  One rule compile is given a deadline
#: well inside that, so a slow provider cannot push a request past the
#: budget.  The compile fails with a 422 instead of hanging.
COMPILE_DEADLINE_SECONDS = 6.0

BUILTIN_KEYWORDS = sorted(BUILTIN_FACTS)
FEATURE_KEYWORDS = sorted(ALL_FEATURES)

EVENT_PATHS = [
    "type",
    "amount",
    "account_id",
    "geo",
    "device_id",
    "rail",
    "memo",
    "agent_id",
    "card_id",
    "entry_mode",
    "biller_category",
    "source",
    "source_country",
    "success",
    "old_device_id",
    "new_device_id",
    "method",
    "ref_seq",
    "verdict",
    "customer.id",
    "customer.segment",
    "customer.age_band",
    "customer.account_age_days",
    "customer.last_active_days",
    "customer.avg_monthly_out",
    "customer.home_geo",
    "counterparty.account_id",
    "counterparty.bank",
    "counterparty.name",
    "counterparty.first_seen",
    "merchant.id",
    "merchant.category",
    "merchant.country",
    "beneficiary.account_id",
    "beneficiary.bank",
    "beneficiary.name",
]

#: The event paths as they are written in a compiled rule.
EVENT_KEYWORD_LIST = [f"event.{path}" for path in EVENT_PATHS]

ALL_KEYWORDS = set(BUILTIN_KEYWORDS) | set(FEATURE_KEYWORDS) | set(EVENT_PATHS)

#: Event fields are addressed as ``event.<dotted.path>`` (spec section 9).
EVENT_KEYWORDS = {f"event.{path}" for path in EVENT_PATHS}
assert EVENT_KEYWORDS == set(EVENT_KEYWORD_LIST)


def is_known_keyword(fact: str) -> bool:
    """Is ``fact`` a keyword the engine knows?

    Accepts the built-in facts, the ``f.*`` features, the ``event.<path>``
    fields and any ``unknown.*`` placeholder for an undefined concept.
    """
    return fact in ALL_KEYWORDS or fact in EVENT_KEYWORDS or fact.startswith("unknown.")


# --- deterministic outcome extraction (spec 12.2b) -------------------------

_NORMALISE = str.maketrans({"’": "'", "‘": "'", "“": '"', "”": '"'})

DECISION_PATTERNS = [
    ("APPROVE", r"\bapprove it\b"),
    ("HOLD", r"\bhold it\b"),
    ("DECLINE", r"\bdecline it\b"),
]

REASON_PATTERNS = [
    ("ACCOUNT_TAKEOVER", r"\bas an account takeover\b"),
    ("MULE_ACTIVITY", r"\bas mule activity\b"),
    ("SOCIAL_ENGINEERING_SCAM", r"\bas a social engineering scam\b"),
    ("CARD_TESTING", r"\bas card testing\b"),
    ("DORMANT_REACTIVATION", r"\bas a dormant reactivation\b"),
    ("NONE", r"\bwith no fraud reason\b"),
]

FREEZE_PATTERN = r"\bfreeze the account\b"
STOP_TRUE_PATTERN = r"\bdon'?t check any further rules\b"
STOP_FALSE_PATTERN = r"\bkeep checking the rest\b"


def normalise_text(text: str) -> str:
    """Lower-case the text and normalise curly quotes/dashes."""
    lowered = text.translate(_NORMALISE).lower()
    return lowered.replace("—", "-").replace("–", "-")


def _extract_pattern(text: str, patterns) -> tuple[str | None, int]:
    """Return the unique match of ``patterns`` and how many matched."""
    matches = []
    for value, pattern in patterns:
        if re.search(pattern, text):
            matches.append(value)
    if len(matches) == 1:
        return matches[0], 1
    if not matches:
        return None, 0
    return None, len(matches)


def extract_outcome(text: str) -> dict:
    """Extract decision / reason / freeze / stop from the rule text.

    A part with exactly one regex match wins over the LLM's value; 0 or more
    than one match falls back to the LLM (spec 12.2b).
    """
    norm = normalise_text(text)

    decision, decision_hits = _extract_pattern(norm, DECISION_PATTERNS)
    reason, reason_hits = _extract_pattern(norm, REASON_PATTERNS)

    freeze = bool(re.search(FREEZE_PATTERN, norm))
    stop_true = bool(re.search(STOP_TRUE_PATTERN, norm))
    stop_false = bool(re.search(STOP_FALSE_PATTERN, norm))

    return {
        "decision": decision,
        "decision_hits": decision_hits,
        "reason": reason,
        "reason_hits": reason_hits,
        "freeze": freeze,
        "stop": True if stop_true else (False if stop_false else None),
    }


# --- validation of the compiled tree (spec 12.2) ---------------------------


class CompileError(Exception):
    """Raised when a compiled rule is unusable."""


def _valid_leaf(leaf: dict) -> bool:
    if "fact" not in leaf or not isinstance(leaf["fact"], str):
        return False
    op = leaf.get("op")
    if op not in OPERATORS:
        return False
    if op in ("in", "not_in", "contains_any"):
        return isinstance(leaf.get("value"), list)
    if op in ("gt", "gte", "lt", "lte"):
        value = leaf.get("value")
        return isinstance(value, (int, float)) and not isinstance(value, bool)
    if op == "is_missing":
        return True
    # eq / neq: any JSON value is acceptable.
    return "value" in leaf


def _check_cond(cond, depth: int = 0) -> None:
    if depth > 5:
        raise CompileError("nesting too deep")
    if not isinstance(cond, dict):
        raise CompileError("condition is not an object")
    if "all" in cond or "any" in cond:
        key = "all" if "all" in cond else "any"
        children = cond[key]
        if not isinstance(children, list):
            raise CompileError(f"{key} is not a list")
        for child in children:
            _check_cond(child, depth + 1)
        return
    if "not" in cond:
        _check_cond(cond["not"], depth + 1)
        return
    if not _valid_leaf(cond):
        raise CompileError(f"invalid leaf: {json.dumps(cond, default=str)}")
    fact = cond["fact"]
    if not is_known_keyword(fact):
        raise CompileError(f"unknown fact keyword: {fact}")


def validate_compiled(compiled: dict) -> None:
    """Hard guard G1: structure, operators, enums and known keywords."""
    if not isinstance(compiled, dict):
        raise CompileError("compiled rule is not an object")
    if "when" not in compiled:
        raise CompileError("missing when")
    _check_cond(compiled["when"])

    then = compiled.get("then")
    if not isinstance(then, dict):
        raise CompileError("missing then")
    if then.get("decision") not in DECISIONS:
        raise CompileError(f"bad decision: {then.get('decision')}")
    if then.get("reason") not in REASONS:
        raise CompileError(f"bad reason: {then.get('reason')}")
    if not isinstance(then.get("freeze", False), bool):
        raise CompileError("bad freeze")
    if not isinstance(compiled.get("stop", False), bool):
        raise CompileError("bad stop")


# --- soft guards (spec 12.2b) ----------------------------------------------

_QUOTED_RE = re.compile(r'"([^"]*)"')
_NUMBER_RE = re.compile(r"(?<![\w.])-?\d+(?![\w.])")


def _soft_guards(text: str, compiled: dict) -> list[str]:
    """Return a list of soft-guard warnings (empty = no problem)."""
    warnings: list[str] = []
    norm = normalise_text(text)

    quoted = {q for q in _QUOTED_RE.findall(text)}
    compiled_strings = set()

    def walk(cond):
        if not isinstance(cond, dict):
            return
        if "all" in cond:
            for child in cond["all"]:
                walk(child)
            return
        if "any" in cond:
            for child in cond["any"]:
                walk(child)
            return
        if "not" in cond:
            walk(cond["not"])
            return
        value = cond.get("value")
        if isinstance(value, str):
            compiled_strings.add(value)
        if isinstance(value, list):
            for item in value:
                if isinstance(item, str):
                    compiled_strings.add(item)

    walk(compiled.get("when"))

    for value in compiled_strings:
        if value not in quoted:
            warnings.append(f"string value {value!r} not quoted in text")

    return warnings


# --- prompt ----------------------------------------------------------------

SYSTEM_PROMPT = """You convert one bank fraud-rule sentence into JSON. Output ONLY JSON:
{{"when": <cond>, "then": {{"decision": ..., "reason": ..., "freeze": bool}}, "stop": bool}}
cond := {{"fact":K,"op":OP,"value":V}} | {{"all":[cond..]}} | {{"any":[cond..]}} | {{"not":cond}}
OP in eq,neq,gt,gte,lt,lte,in,not_in,contains_any,is_missing
Use ONLY these keywords:
BUILTIN: {builtins}
FEATURES: {features}
EVENT PATHS: {event_paths}

Conventions:
- "X or more", "at least X" -> gte
- "X or less", "no more than X" -> lte
- "more than X" -> gt
- "less than X" -> lt
- "is not equal to", "is something other than" -> neq
- "it is not the case that ..." -> {{"not": ...}} over the whole group it covers
- "is missing or null" -> is_missing
- "is one of" / "is none of" -> in / not_in; elements in order
- "contains any of these, ignoring case: ..." -> contains_any
- "one of an empty list of values, which is never true" -> in with []
- "all of an empty list of conditions are met, which is always true" -> {{"all": []}}
- "both ... and ...", "all of these: ...", "three things: ..." -> all
- "either ... or ...", "any one of these: ..." -> any
- numbers in digits; "Taka"/"minutes" may follow -> integer values
- open-text values in double quotes -> exact string, keep case and spacing
- plain enum words -> enum string value (e.g. "elderly customers" -> ELDERLY segment,
  "aged 60 or more" -> "60+", "online" -> ONLINE, "at a point of sale" -> POS)
- booleans true/false, null; "the number 1" and "the string \\"7000\\" keep their literal type
- "approve it" / "hold it (for the analysts)" / "decline it" -> decision APPROVE / HOLD / DECLINE
- reason words: "as an account takeover" -> ACCOUNT_TAKEOVER, "as mule activity" -> MULE_ACTIVITY,
  "as a social engineering scam" -> SOCIAL_ENGINEERING_SCAM, "as card testing" -> CARD_TESTING,
  "as a dormant reactivation" -> DORMANT_REACTIVATION, "with no fraud reason" -> NONE
- "and freeze the account" -> freeze true
- "and don't check any further rules" -> stop true
- "and keep checking the rest" -> stop false

Numbers are integers. Keep literal types (true is boolean, 1 is a number, "7000" is a string).
If the sentence uses a concept with no keyword, use fact "unknown.<snake_case>".
Never add conditions that are not said. Never drop conditions that are said.

Example 1 sentence:
If the customer's SIM was swapped 60 minutes ago or less, and it's a transfer to a payee they have never paid before, and on top of both of those either the amount is 50000 Taka or more or the account has already sent 1 or more outgoing payments (transfers, MFS cash-outs, card payments or bill payments) in the 10 minutes before this one, then decline it as an account takeover, freeze the account, and don't check any further rules.
Example 1 JSON:
{{"when": {{"all": [
  {{"fact": "f.mins_since_sim_swap", "op": "lte", "value": 60}},
  {{"fact": "counterparty.is_new", "op": "eq", "value": true}},
  {{"any": [ {{"fact": "event.amount", "op": "gte", "value": 50000}},
             {{"fact": "f.out_count_10m", "op": "gte", "value": 1}} ]}} ]}},
 "then": {{"decision": "DECLINE", "reason": "ACCOUNT_TAKEOVER", "freeze": true}},
 "stop": true}}

Example 2 sentence:
If the customer has failed to log in 2 or more times in the 45 minutes before this event, and their SIM was swapped 60 minutes ago or less, hold it for the analysts as an account takeover, and keep checking the rest.
Example 2 JSON:
{{"when": {{"all": [
  {{"fact": "f.failed_logins_45m", "op": "gte", "value": 2}},
  {{"fact": "f.mins_since_sim_swap", "op": "lte", "value": 60}} ]}},
 "then": {{"decision": "HOLD", "reason": "ACCOUNT_TAKEOVER", "freeze": false}},
 "stop": false}}
"""


def build_prompt(text: str) -> str:
    """The user prompt for one rule text."""
    return SYSTEM_PROMPT.format(
        builtins=", ".join(BUILTIN_KEYWORDS),
        features=", ".join(FEATURE_KEYWORDS),
        event_paths=", ".join(EVENT_KEYWORD_LIST),
    ) + f"\nSentence: {text}"


# --- the compiler ----------------------------------------------------------


@dataclass
class CompileResult:
    """The outcome of compiling a whole ruleset."""

    ok: bool
    rules: list[dict] | None = None
    error: str | None = None


#: Cache of compiled rules, keyed by the SHA-256 of the exact rule text.
_cache: dict[str, dict] = {}

#: Mock mode: text -> compiled rule dict.
mock_rules: dict[str, dict] = {}

#: Set to a callable to force a compile failure in tests.
mock_failure: str | None = None


def cache_key(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def compiler_mode() -> str:
    return os.environ.get("COMPILER_MODE", "mock" if not os.environ.get("LLM_API_KEY") else "live")


def set_mock_rules(rules: dict[str, dict]) -> None:
    """Install mock compiled rules (used by the test suite)."""
    global mock_rules
    mock_rules = dict(rules)
    _cache.clear()


def clear_cache() -> None:
    _cache.clear()


async def _llm_compile(text: str) -> dict:
    """Call the configured LLM and return the raw compiled rule."""
    from .llm import complete_json

    system = SYSTEM_PROMPT.format(
        builtins=", ".join(BUILTIN_KEYWORDS),
        features=", ".join(FEATURE_KEYWORDS),
        event_paths=", ".join(EVENT_KEYWORD_LIST),
    )
    return await complete_json(system, f"Sentence: {text}")


def _merge_outcome(text: str, llm_result: dict) -> dict:
    """Overlay the deterministic outcome on top of the LLM result."""
    outcome = extract_outcome(text)
    merged = {
        "when": llm_result.get("when"),
        "then": dict(llm_result.get("then") or {}),
        "stop": bool(llm_result.get("stop", False)),
    }

    then = merged["then"]
    then.setdefault("freeze", False)
    then.setdefault("decision", "APPROVE")
    then.setdefault("reason", "NONE")

    if outcome["decision"] is not None and outcome["decision_hits"] == 1:
        then["decision"] = outcome["decision"]
    elif outcome["decision_hits"] != 1:
        pass  # 0 or >1 matches -> keep the LLM's value

    if outcome["reason"] is not None and outcome["reason_hits"] == 1:
        then["reason"] = outcome["reason"]

    # "freeze the account" -> true; absence -> false unless the LLM found a
    # different wording we do not recognise.
    if re.search(FREEZE_PATTERN, normalise_text(text)):
        then["freeze"] = True
    elif outcome["decision_hits"] == 1 and "freeze the account" not in normalise_text(text):
        then["freeze"] = bool(then.get("freeze", False))

    if outcome["stop"] is not None:
        merged["stop"] = outcome["stop"]

    return merged


async def compile_rule(text: str) -> dict:
    """Compile one rule text into ``{when, then, stop}``.

    Raises ``CompileError`` when the rule cannot be compiled.
    """
    key = cache_key(text)
    cached = _cache.get(key)
    if cached is not None:
        return cached

    if compiler_mode() == "mock":
        if mock_failure is not None:
            raise CompileError(mock_failure)
        if text not in mock_rules:
            raise CompileError(f"no mock rule for text: {text[:60]!r}")
        compiled = mock_rules[text]
    else:
        last_error: Exception | None = None
        compiled = None
        for attempt in range(2):
            try:
                # The whole compile is on a deadline: the contest allows 8 s
                # per event, and this must not be able to run past it.
                raw = await asyncio.wait_for(_llm_compile(text), timeout=COMPILE_DEADLINE_SECONDS)
                candidate = _merge_outcome(text, raw)
                validate_compiled(candidate)
                compiled = candidate
                break
            except asyncio.TimeoutError:
                last_error = CompileError(
                    f"the provider did not answer within {COMPILE_DEADLINE_SECONDS:g}s"
                )
                break
            except Exception as exc:  # noqa: BLE001 - retry once, then fail
                last_error = exc
                continue
        if compiled is None:
            raise CompileError(str(last_error) if last_error else "compilation failed")

    try:
        validate_compiled(compiled)
    except CompileError:
        raise

    _soft_guards(text, compiled)
    _cache[key] = compiled
    return compiled


async def compile_ruleset(ruleset: dict) -> CompileResult:
    """Compile all enabled rules of a ruleset, in parallel."""
    if compiler_mode() == "mock" and mock_failure is not None:
        return CompileResult(ok=False, error=mock_failure)

    rules = [rule for rule in ruleset.get("rules", []) if rule.get("enabled")]
    texts = [rule.get("text", "") for rule in rules]

    # The rules compile in parallel, but the whole ruleset is still on the
    # event's deadline: a ruleset of many slow rules must not overrun it.
    try:
        results = await asyncio.wait_for(
            asyncio.gather(
                *(compile_rule(text) for text in texts),
                return_exceptions=True,
            ),
            timeout=COMPILE_DEADLINE_SECONDS,
        )
    except asyncio.TimeoutError:
        return CompileResult(
            ok=False,
            error=f"the ruleset did not compile within {COMPILE_DEADLINE_SECONDS:g}s",
        )

    compiled_rules: list[dict] = []
    for rule, result in zip(rules, results):
        if isinstance(result, BaseException):
            return CompileResult(ok=False, error=str(result))
        compiled_rules.append(
            {
                "id": rule.get("id"),
                "priority": rule.get("priority"),
                "enabled": rule.get("enabled"),
                **result,
            }
        )

    return CompileResult(
        ok=True,
        rules=compiled_rules,
    )


def merge_ruleset(ruleset: dict, compiled_rules: list[dict]) -> dict:
    """Build the live ruleset: the JSON parts plus the compiled parts."""
    live = dict(ruleset)
    live["rules"] = [
        {
            "id": rule.get("id"),
            "priority": rule.get("priority"),
            "enabled": rule.get("enabled"),
            "text": rule.get("text"),
            "when": rule.get("when"),
            "then": rule.get("then"),
            "stop": rule.get("stop"),
        }
        for rule in compiled_rules
    ]
    return live
