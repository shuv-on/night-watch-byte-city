"""The OpenAPI request-body schema for ``POST /decide``.

The schema here is **documentation only**.  The endpoint deliberately parses
the raw request body itself, because FastAPI's own body validation would
answer 422 with its own error shape -- and the contest requires the error
codes in ``app/validation.py`` (``MALFORMED_JSON``, ``MISSING_FIELD``, ...).

So the route keeps reading ``await request.body()`` and the hand-written
validation stays the single authority on what is valid.  This module only
describes the same contract to Swagger UI.

Everything is derived from ``app.validation`` -- the event types, the
segments, the age bands, the rails, the entry modes and the verdicts are
imported, not retyped -- so the documentation cannot drift away from the
validator.
"""

from __future__ import annotations

from .validation import (
    AGE_BANDS,
    ENTRY_MODES,
    EVENT_TYPES,
    RAILS,
    SEGMENTS,
    VERDICTS,
)

# --- reusable pieces --------------------------------------------------------


def _obj(properties: dict, required: list[str] | None = None, title: str = "") -> dict:
    schema: dict = {"type": "object", "properties": properties}
    if required:
        schema["required"] = required
    if title:
        schema["title"] = title
    return schema


def _string(**kwargs) -> dict:
    return {"type": "string", **kwargs}


def _integer(**kwargs) -> dict:
    return {"type": "integer", **kwargs}


def _boolean(**kwargs) -> dict:
    return {"type": "boolean", **kwargs}


def _enum(values) -> dict:
    return {"type": "string", "enum": sorted(values)}


def _nullable(schema: dict, **kwargs) -> dict:
    """A schema that also accepts ``null``."""
    return {"anyOf": [schema, {"type": "null"}], **kwargs}


# --- blocks -----------------------------------------------------------------

CUSTOMER_SCHEMA = _obj(
    {
        "id": _string(description="The customer id."),
        "segment": _enum(SEGMENTS),
        "age_band": _enum(AGE_BANDS),
        "account_age_days": _integer(ge=0),
        "last_active_days": _integer(ge=0),
        "avg_monthly_out": _integer(ge=0),
        "home_geo": _string(),
    },
    required=[
        "id",
        "segment",
        "age_band",
        "account_age_days",
        "last_active_days",
        "avg_monthly_out",
        "home_geo",
    ],
    title="Customer",
)

COUNTERPARTY_SCHEMA = _obj(
    {
        "account_id": _string(),
        "bank": _string(),
        "name": _string(),
        "first_seen": _nullable(
            _string(pattern=r"^\d{4}-\d{2}-\d{2}$"),
            description=(
                "The date the payee was first seen, or null when the payee is "
                "new. The key itself must be present."
            ),
        ),
    },
    required=["account_id", "bank", "name", "first_seen"],
    title="Counterparty",
)

BENEFICIARY_SCHEMA = _obj(
    {"account_id": _string(), "bank": _string(), "name": _string()},
    required=["account_id", "bank", "name"],
    title="Beneficiary",
)

MERCHANT_SCHEMA = _obj(
    {"id": _string(), "category": _string(), "country": _string()},
    required=["id", "category", "country"],
    title="Merchant",
)

RULE_SCHEMA = _obj(
    {
        "id": _string(),
        "priority": _integer(),
        "enabled": _boolean(),
        "text": _string(description="The rule in English; it is compiled at runtime."),
    },
    required=["id", "priority", "enabled", "text"],
    title="Rule",
)

RULESET_SCHEMA = _obj(
    {
        "version": _string(),
        "default": _obj(
            {"decision": _string(), "reason": _string()},
            required=["decision", "reason"],
        ),
        "rules": {"type": "array", "items": RULE_SCHEMA},
    },
    required=["version", "default", "rules"],
    title="Ruleset",
)

ACCOUNT_SCHEMA = _obj(
    {"account_id": _string(), "customer_id": _string(), "balance": _integer(ge=0)},
    required=["account_id", "customer_id", "balance"],
    title="Account",
)

CONFIG_SCHEMA = _obj(
    {
        "night_start": _string(description="ISO 8601 timestamp, e.g. 2026-03-01T22:00:00+06:00."),
        "night_end": _string(description="ISO 8601 timestamp."),
        "hold_capacity_per_hour": _integer(ge=0),
        "gap_timeout_ms": _integer(gt=0),
        "accounts": {"type": "array", "items": ACCOUNT_SCHEMA},
        "rules": RULESET_SCHEMA,
    },
    required=[
        "night_start",
        "night_end",
        "hold_capacity_per_hour",
        "gap_timeout_ms",
        "accounts",
        "rules",
    ],
    title="SessionConfig",
)

# --- the envelope -----------------------------------------------------------

_ENVELOPE_PROPERTIES = {
    "session_id": _string(description="The night this event belongs to."),
    "seq": _integer(ge=1, description="The event's position in the night, from 1."),
    "type": _enum(EVENT_TYPES),
    "ts": _string(description="When the event happened (ISO 8601)."),
    "received_at": _string(description="When the event was received (ISO 8601)."),
}

_ENVELOPE_REQUIRED = ["session_id", "seq", "type", "ts", "received_at"]

#: The fields each event type adds to the envelope.
TYPE_PROPERTIES: dict[str, dict] = {
    "SESSION_START": {"config": CONFIG_SCHEMA},
    "SESSION_END": {},
    "RULES_UPDATE": {"rules": RULESET_SCHEMA},
    "LOGIN": {
        "customer": CUSTOMER_SCHEMA,
        "device_id": _string(),
        "geo": _string(),
        "success": _boolean(),
    },
    "SIM_SWAP": {"customer": CUSTOMER_SCHEMA},
    "DEVICE_CHANGE": {
        "customer": CUSTOMER_SCHEMA,
        "old_device_id": _string(),
        "new_device_id": _string(),
    },
    "PASSWORD_RESET": {
        "customer": CUSTOMER_SCHEMA,
        "device_id": _string(),
        "method": _string(),
    },
    "BENEFICIARY_ADD": {
        "customer": CUSTOMER_SCHEMA,
        "beneficiary": BENEFICIARY_SCHEMA,
    },
    "TRANSFER": {
        "customer": CUSTOMER_SCHEMA,
        "account_id": _string(),
        "amount": _integer(gt=0),
        "rail": _enum(RAILS),
        "device_id": _string(),
        "geo": _string(),
        "counterparty": COUNTERPARTY_SCHEMA,
        "memo": _nullable(_string()),
    },
    "MFS_CASHOUT": {
        "customer": CUSTOMER_SCHEMA,
        "account_id": _string(),
        "amount": _integer(gt=0),
        "agent_id": _string(),
        "geo": _string(),
        "memo": _nullable(_string()),
    },
    "CARD_TXN": {
        "customer": CUSTOMER_SCHEMA,
        "account_id": _string(),
        "amount": _integer(gt=0),
        "card_id": _string(),
        "merchant": MERCHANT_SCHEMA,
        "entry_mode": _enum(ENTRY_MODES),
    },
    "BILL_PAY": {
        "customer": CUSTOMER_SCHEMA,
        "account_id": _string(),
        "amount": _integer(gt=0),
        "biller_category": _string(),
    },
    "SALARY_CREDIT": {
        "customer": CUSTOMER_SCHEMA,
        "account_id": _string(),
        "amount": _integer(gt=0),
        "source": _string(),
    },
    "REMITTANCE_IN": {
        "customer": CUSTOMER_SCHEMA,
        "account_id": _string(),
        "amount": _integer(gt=0),
        "source_country": _string(),
    },
    "ANALYST_VERDICT": {
        "ref_seq": _integer(ge=1),
        "verdict": _enum(VERDICTS),
    },
}


def event_schema(etype: str) -> dict:
    """The schema for one event type: the envelope plus its own fields."""
    properties = dict(_ENVELOPE_PROPERTIES)
    properties.update(TYPE_PROPERTIES[etype])
    required = list(_ENVELOPE_REQUIRED) + list(TYPE_PROPERTIES[etype].keys())
    return _obj(properties, required, title=f"{etype} event")


#: The schema used for the request body: every event type is allowed.
#:
#: The ``example`` is what Swagger UI pre-fills the Request body editor with.
#: Without one the UI generates a skeleton from the schema, which mixes the
#: fields of several event types and does not answer.  It is filled in below,
#: once the examples exist.
EVENT_SCHEMA = _obj(
    {
        **_ENVELOPE_PROPERTIES,
        # Every type's own fields, as optional.  The validator still enforces
        # which ones each type needs.
        **{
            key: value
            for fields in TYPE_PROPERTIES.values()
            for key, value in fields.items()
        },
    },
    required=_ENVELOPE_REQUIRED,
    title="Night Watch event",
)


# --- examples ---------------------------------------------------------------

#: The four examples are one night, in order: the SESSION_START opens it and
#: the other three arrive at seq 2, 3 and 4.  A night is one session, so they
#: share a session id -- send them in this order and each one answers.
#:
#: Sending one on its own answers ``UNKNOWN_SESSION``, which is what the spec
#: requires of a session id that has had no SESSION_START.  Start with the
#: SESSION_START example.

CUSTOMER_EXAMPLE = {
    "id": "C-1",
    "segment": "GENERAL",
    "age_band": "26-35",
    "account_age_days": 400,
    "last_active_days": 1,
    "avg_monthly_out": 50000,
    "home_geo": "Dhaka",
}

SESSION_START_EXAMPLE = {
    "session_id": "S-1",
    "seq": 1,
    "type": "SESSION_START",
    "ts": "2026-03-01T22:00:00+06:00",
    "received_at": "2026-03-01T22:00:00+06:00",
    "config": {
        "night_start": "2026-03-01T22:00:00+06:00",
        "night_end": "2026-03-02T06:00:00+06:00",
        "hold_capacity_per_hour": 5,
        "gap_timeout_ms": 1500,
        "accounts": [
            {"account_id": "A-113", "customer_id": "C-1", "balance": 80000},
        ],
        "rules": {
            "version": "R-1",
            "default": {"decision": "APPROVE", "reason": "NONE"},
            "rules": [],
        },
    },
}

TRANSFER_EXAMPLE = {
    "session_id": "S-1",
    "seq": 2,
    "type": "TRANSFER",
    "ts": "2026-03-01T22:30:00+06:00",
    "received_at": "2026-03-01T22:30:00+06:00",
    "customer": CUSTOMER_EXAMPLE,
    "account_id": "A-113",
    "amount": 15000,
    "rail": "NPSB",
    "device_id": "DEV-1",
    "geo": "Dhaka",
    "counterparty": {
        "account_id": "X-771",
        "bank": "Bank",
        "name": "Payee",
        "first_seen": None,
    },
}

LOGIN_EXAMPLE = {
    "session_id": "S-1",
    "seq": 3,
    "type": "LOGIN",
    "ts": "2026-03-01T22:10:00+06:00",
    "received_at": "2026-03-01T22:10:00+06:00",
    "customer": CUSTOMER_EXAMPLE,
    "device_id": "DEV-1",
    "geo": "Dhaka",
    "success": False,
}

SIM_SWAP_EXAMPLE = {
    "session_id": "S-1",
    "seq": 4,
    "type": "SIM_SWAP",
    "ts": "2026-03-01T22:20:00+06:00",
    "received_at": "2026-03-01T22:20:00+06:00",
    "customer": CUSTOMER_EXAMPLE,
}

#: The examples Swagger UI offers in the Request body dropdown.
REQUEST_BODY_EXAMPLES = {
    "session_start": {"summary": "SESSION_START (open the night)", "value": SESSION_START_EXAMPLE},
    "transfer": {"summary": "TRANSFER (money out)", "value": TRANSFER_EXAMPLE},
    "login": {"summary": "LOGIN (a failed sign-in)", "value": LOGIN_EXAMPLE},
    "sim_swap": {"summary": "SIM_SWAP", "value": SIM_SWAP_EXAMPLE},
}

#: What Swagger UI pre-fills the Request body editor with.
#:
#: ``SESSION_START`` is the first event of a night, so it is the one example
#: that works on a fresh server: it opens the session and answers ``ACK``.
#: The other events need that session to exist first.
EVENT_SCHEMA["example"] = SESSION_START_EXAMPLE
