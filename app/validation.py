"""Request validation for ``POST /decide``.

Every invalid event has exactly one problem, so validation returns the first
error it finds.  The error taxonomy (spec section 3/4):

* ``MALFORMED_JSON``  -- body is not JSON, or not a JSON object.
* ``MISSING_FIELD``   -- a required field is absent or ``null``.
* ``INVALID_FIELD``   -- wrong type or impossible value.
* ``UNKNOWN_TYPE``    -- ``type`` is not one of the 15 event types.
* ``UNKNOWN_SESSION`` -- the session has had no valid ``SESSION_START``.
* ``UNKNOWN_ACCOUNT`` -- money account (or INTERNAL counterparty) unknown.
"""

from __future__ import annotations

from .timeutil import is_int, parse_date, parse_ts

# --- error codes -----------------------------------------------------------

MALFORMED_JSON = "MALFORMED_JSON"
MISSING_FIELD = "MISSING_FIELD"
INVALID_FIELD = "INVALID_FIELD"
UNKNOWN_TYPE = "UNKNOWN_TYPE"
UNKNOWN_SESSION = "UNKNOWN_SESSION"
UNKNOWN_ACCOUNT = "UNKNOWN_ACCOUNT"


class ValidationError(Exception):
    """Raised with an HTTP status and contest error code."""

    def __init__(self, status: int, code: str):
        super().__init__(code)
        self.status = status
        self.code = code


def malformed() -> ValidationError:
    return ValidationError(400, MALFORMED_JSON)


def missing() -> ValidationError:
    return ValidationError(400, MISSING_FIELD)


def invalid() -> ValidationError:
    return ValidationError(400, INVALID_FIELD)


# --- vocabularies ----------------------------------------------------------

EVENT_TYPES = {
    "SESSION_START",
    "SESSION_END",
    "RULES_UPDATE",
    "LOGIN",
    "DEVICE_CHANGE",
    "SIM_SWAP",
    "PASSWORD_RESET",
    "BENEFICIARY_ADD",
    "TRANSFER",
    "MFS_CASHOUT",
    "CARD_TXN",
    "BILL_PAY",
    "SALARY_CREDIT",
    "REMITTANCE_IN",
    "ANALYST_VERDICT",
}

SEGMENTS = {"STUDENT", "SALARIED", "BUSINESS", "ELDERLY", "EXPAT_FAMILY", "GENERAL"}
AGE_BANDS = {"18-25", "26-35", "36-45", "46-59", "60+"}
RAILS = {"NPSB", "BEFTN", "RTGS", "INTERNAL"}
ENTRY_MODES = {"ONLINE", "POS"}
VERDICTS = {"FRAUD", "LEGIT"}

MONEY_IN_TYPES = {"SALARY_CREDIT", "REMITTANCE_IN"}
MONEY_OUT_TYPES = {"TRANSFER", "MFS_CASHOUT", "CARD_TXN", "BILL_PAY"}
MONEY_TYPES = MONEY_IN_TYPES | MONEY_OUT_TYPES
OUT_TYPES = MONEY_OUT_TYPES

# Types that carry a `customer` block.
CUSTOMER_TYPES = {
    "LOGIN",
    "DEVICE_CHANGE",
    "SIM_SWAP",
    "PASSWORD_RESET",
    "BENEFICIARY_ADD",
    "TRANSFER",
    "MFS_CASHOUT",
    "CARD_TXN",
    "BILL_PAY",
    "SALARY_CREDIT",
    "REMITTANCE_IN",
}

# Fields of each event type besides the envelope.  "customer" is handled
# separately because it is a nested block.
TYPE_FIELDS: dict[str, tuple[str, ...]] = {
    "SESSION_START": ("config",),
    "SESSION_END": (),
    "RULES_UPDATE": ("rules",),
    "LOGIN": ("customer", "device_id", "geo", "success"),
    "SIM_SWAP": ("customer",),
    "DEVICE_CHANGE": ("customer", "old_device_id", "new_device_id"),
    "PASSWORD_RESET": ("customer", "device_id", "method"),
    "BENEFICIARY_ADD": ("customer", "beneficiary"),
    "TRANSFER": (
        "customer",
        "account_id",
        "amount",
        "rail",
        "device_id",
        "geo",
        "counterparty",
    ),
    "MFS_CASHOUT": ("customer", "account_id", "amount", "agent_id", "geo"),
    "CARD_TXN": ("customer", "account_id", "amount", "card_id", "merchant", "entry_mode"),
    "BILL_PAY": ("customer", "account_id", "amount", "biller_category"),
    "SALARY_CREDIT": ("customer", "account_id", "amount", "source"),
    "REMITTANCE_IN": ("customer", "account_id", "amount", "source_country"),
    "ANALYST_VERDICT": ("ref_seq", "verdict"),
}

# Optional fields: absent or null is allowed.
OPTIONAL_FIELDS = {"memo"}


# --- primitive checks ------------------------------------------------------


def _require_present(obj: dict, key: str) -> None:
    """Field must be present and not ``null``."""
    if key not in obj or obj[key] is None:
        raise missing()


def _req_str(obj: dict, key: str) -> str:
    _require_present(obj, key)
    value = obj[key]
    if not isinstance(value, str):
        raise invalid()
    return value


def _req_int(obj: dict, key: str) -> int:
    _require_present(obj, key)
    value = obj[key]
    if not is_int(value):
        raise invalid()
    return value


def _req_bool(obj: dict, key: str) -> bool:
    _require_present(obj, key)
    value = obj[key]
    if not isinstance(value, bool):
        raise invalid()
    return value


def _req_enum(obj: dict, key: str, allowed: set[str]) -> str:
    value = _req_str(obj, key)
    if value not in allowed:
        raise invalid()
    return value


def _req_ts(obj: dict, key: str) -> None:
    _require_present(obj, key)
    if parse_ts(obj[key]) is None:
        raise invalid()


# --- blocks ----------------------------------------------------------------


def validate_customer(block) -> None:
    """Validate the customer block shape (spec section 4, customer block)."""
    if not isinstance(block, dict):
        raise invalid()
    _req_str(block, "id")
    _req_enum(block, "segment", SEGMENTS)
    _req_enum(block, "age_band", AGE_BANDS)
    for key in ("account_age_days", "last_active_days"):
        value = _req_int(block, key)
        if value < 0:
            raise invalid()
    avg = _req_int(block, "avg_monthly_out")
    if avg < 0:
        raise invalid()
    _req_str(block, "home_geo")


def validate_counterparty(block) -> None:
    """Validate the counterparty block.

    Special case: the ``first_seen`` **key** is required, but its value may be
    ``null`` (meaning "never paid").  If it is a string it must be a valid
    ``YYYY-MM-DD`` date.
    """
    if not isinstance(block, dict):
        raise invalid()
    _req_str(block, "account_id")
    _req_str(block, "bank")
    _req_str(block, "name")
    if "first_seen" not in block:
        raise missing()
    first_seen = block["first_seen"]
    if first_seen is not None:
        if not isinstance(first_seen, str) or parse_date(first_seen) is None:
            raise invalid()


def validate_beneficiary(block) -> None:
    if not isinstance(block, dict):
        raise invalid()
    _req_str(block, "account_id")
    _req_str(block, "bank")
    _req_str(block, "name")


def validate_merchant(block) -> None:
    if not isinstance(block, dict):
        raise invalid()
    _req_str(block, "id")
    _req_str(block, "category")
    _req_str(block, "country")


def validate_ruleset(ruleset) -> None:
    """Validate the JSON shape of a ruleset.

    Only the structure is checked here -- the English ``text`` of each rule is
    compiled later (section 12), and a compilation failure is a 422, not a 400.
    """
    if not isinstance(ruleset, dict):
        raise invalid()
    if "version" not in ruleset or ruleset["version"] is None:
        raise missing()
    if not isinstance(ruleset["version"], str):
        raise invalid()

    default = ruleset.get("default")
    if default is None or "default" not in ruleset:
        raise missing()
    if not isinstance(default, dict):
        raise invalid()
    if "decision" not in default or default["decision"] is None:
        raise missing()
    if "reason" not in default or default["reason"] is None:
        raise missing()
    if not isinstance(default["decision"], str) or not isinstance(default["reason"], str):
        raise invalid()

    rules = ruleset.get("rules")
    if rules is None or "rules" not in ruleset:
        raise missing()
    if not isinstance(rules, list):
        raise invalid()
    for rule in rules:
        if not isinstance(rule, dict):
            raise invalid()
        for key in ("id", "priority", "enabled", "text"):
            if key not in rule or rule[key] is None:
                raise missing()
        if not isinstance(rule["id"], str):
            raise invalid()
        if not is_int(rule["priority"]):
            raise invalid()
        if not isinstance(rule["enabled"], bool):
            raise invalid()
        if not isinstance(rule["text"], str):
            raise invalid()


def validate_config(config) -> None:
    """Validate the SESSION_START config block."""
    if not isinstance(config, dict):
        raise invalid()
    _req_ts(config, "night_start")
    _req_ts(config, "night_end")
    capacity = _req_int(config, "hold_capacity_per_hour")
    if capacity < 0:
        raise invalid()
    gap = _req_int(config, "gap_timeout_ms")
    if gap <= 0:
        raise invalid()

    accounts = config.get("accounts")
    if accounts is None or "accounts" not in config:
        raise missing()
    if not isinstance(accounts, list):
        raise invalid()
    for account in accounts:
        if not isinstance(account, dict):
            raise invalid()
        _req_str(account, "account_id")
        _req_str(account, "customer_id")
        balance = _req_int(account, "balance")
        if balance < 0:
            raise invalid()

    validate_ruleset(config.get("rules"))


# --- envelope --------------------------------------------------------------


def validate_envelope(event: dict) -> tuple[str, int]:
    """Validate the common envelope.

    Order (spec section 4): envelope + type fields -> session -> accounts.
    """
    _require_present(event, "type")
    etype = event["type"]
    if not isinstance(etype, str):
        raise invalid()
    if etype not in EVENT_TYPES:
        raise ValidationError(400, UNKNOWN_TYPE)

    _req_str(event, "session_id")
    seq = _req_int(event, "seq")
    if seq < 1:
        raise invalid()
    _req_ts(event, "ts")
    _req_ts(event, "received_at")

    return etype, seq


def validate_type_fields(event: dict, etype: str) -> None:
    """Validate the fields specific to ``etype``."""
    for key in TYPE_FIELDS[etype]:
        _require_present(event, key)

    if etype == "SESSION_START":
        validate_config(event["config"])
    elif etype == "RULES_UPDATE":
        validate_ruleset(event["rules"])
    elif etype == "ANALYST_VERDICT":
        ref_seq = _req_int(event, "ref_seq")
        if ref_seq < 1:
            raise invalid()
        _req_enum(event, "verdict", VERDICTS)
    else:
        if etype in CUSTOMER_TYPES:
            validate_customer(event["customer"])

    if etype == "TRANSFER":
        _req_str(event, "account_id")
        amount = _req_int(event, "amount")
        if amount <= 0:
            raise invalid()
        _req_enum(event, "rail", RAILS)
        _req_str(event, "device_id")
        _req_str(event, "geo")
        validate_counterparty(event["counterparty"])
        if "memo" in event and event["memo"] is not None and not isinstance(event["memo"], str):
            raise invalid()
    elif etype == "MFS_CASHOUT":
        _req_str(event, "account_id")
        amount = _req_int(event, "amount")
        if amount <= 0:
            raise invalid()
        _req_str(event, "agent_id")
        _req_str(event, "geo")
        if "memo" in event and event["memo"] is not None and not isinstance(event["memo"], str):
            raise invalid()
    elif etype == "CARD_TXN":
        _req_str(event, "account_id")
        amount = _req_int(event, "amount")
        if amount <= 0:
            raise invalid()
        _req_str(event, "card_id")
        validate_merchant(event["merchant"])
        _req_enum(event, "entry_mode", ENTRY_MODES)
    elif etype == "BILL_PAY":
        _req_str(event, "account_id")
        amount = _req_int(event, "amount")
        if amount <= 0:
            raise invalid()
        _req_str(event, "biller_category")
    elif etype in ("SALARY_CREDIT", "REMITTANCE_IN"):
        _req_str(event, "account_id")
        amount = _req_int(event, "amount")
        if amount <= 0:
            raise invalid()
        _req_str(event, "source" if etype == "SALARY_CREDIT" else "source_country")
    elif etype == "LOGIN":
        _req_str(event, "device_id")
        _req_str(event, "geo")
        _req_bool(event, "success")
    elif etype == "DEVICE_CHANGE":
        _req_str(event, "old_device_id")
        _req_str(event, "new_device_id")
    elif etype == "PASSWORD_RESET":
        _req_str(event, "device_id")
        _req_str(event, "method")
    elif etype == "BENEFICIARY_ADD":
        validate_beneficiary(event["beneficiary"])


def validate_accounts(event: dict, etype: str, accounts: set[str]) -> None:
    """Money-event account existence checks (spec section 4)."""
    if etype not in MONEY_TYPES:
        return
    account_id = event.get("account_id")
    if account_id not in accounts:
        raise ValidationError(400, UNKNOWN_ACCOUNT)
    if etype == "TRANSFER" and event.get("rail") == "INTERNAL":
        counterparty = event.get("counterparty") or {}
        if counterparty.get("account_id") not in accounts:
            raise ValidationError(400, UNKNOWN_ACCOUNT)
