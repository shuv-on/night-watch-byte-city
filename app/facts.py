"""Built-in facts and the ``f.*`` feature registry (spec section 10).

Features are computed table-driven from the session history.  The rules that
drive the implementation:

* The current event is **not** in history yet.
* A past event counts only if it has the **same non-null value** as the
  current event at the feature's key; if the current event has no value at
  the key, the feature is MISSING.
* Windows ``[t - W*60, t]`` are **inclusive on both ends**.
* ``INC`` features additionally include the current event.
* Empty result: counts/sums/distinct counts -> 0, max -> MISSING,
  minutes-since -> MISSING, last-value -> MISSING.
* A window the table does not define -> MISSING (never computed).
"""

from __future__ import annotations

from .rules import MISSING
from .timeutil import dhaka_date, parse_date

OUT_TYPES = {"TRANSFER", "MFS_CASHOUT", "CARD_TXN", "BILL_PAY"}

# Keys used for grouping.  ``customer.id`` lives under the customer block.
KEY_PATHS = {
    "account_id": ("account_id",),
    "customer.id": ("customer", "id"),
    "card_id": ("card_id",),
    "device_id": ("device_id",),
    "counterparty.account_id": ("counterparty", "account_id"),
}


def _dig(event: dict, path: tuple[str, ...]):
    """Walk a dotted path in an event.  Returns ``MISSING`` if absent/null."""
    current = event
    for key in path:
        if not isinstance(current, dict) or key not in current:
            return MISSING
        current = current[key]
    if current is None:
        return MISSING
    return current


def _key_value(event: dict, key: str):
    """The grouping value of an event for ``key`` (or MISSING)."""
    return _dig(event, KEY_PATHS[key])


def _in_window(ts: int, t: int, window_minutes: int) -> bool:
    """Window ``[t - W*60, t]``, inclusive on both ends."""
    return (t - window_minutes * 60) <= ts <= t


# --- registry --------------------------------------------------------------

# kind: "count" | "distinct" | "sum" | "max" | "mins_since" | "last"

COUNT_FEATURES: dict[str, dict] = {
    "f.bills_20m": {
        "types": {"BILL_PAY"},
        "key": "account_id",
        "window": 20,
        "filter": None,
        "inc": False,
    },
    "f.card_cnt_5m": {
        "types": {"CARD_TXN"},
        "key": "card_id",
        "window": 5,
        "filter": None,
        "inc": False,
    },
    "f.card_count_10m": {
        "types": {"CARD_TXN"},
        "key": "card_id",
        "window": 10,
        "filter": None,
        "inc": False,
    },
    "f.card_txn_15m": {
        "types": {"CARD_TXN"},
        "key": "card_id",
        "window": 15,
        "filter": None,
        "inc": False,
    },
    "f.card_30m": {
        "types": {"CARD_TXN"},
        "key": "card_id",
        "window": 30,
        "filter": None,
        "inc": False,
    },
    "f.small_card_10m": {
        "types": {"CARD_TXN"},
        "key": "card_id",
        "window": 10,
        "filter": "amount_le_100",
        "inc": False,
    },
    "f.cashouts_10m": {
        "types": {"MFS_CASHOUT"},
        "key": "account_id",
        "window": 10,
        "filter": None,
        "inc": False,
    },
    "f.cash_count_60m": {
        "types": {"MFS_CASHOUT"},
        "key": "customer.id",
        "window": 60,
        "filter": None,
        "inc": False,
    },
    "f.dev_big_60m": {
        "types": {"TRANSFER", "MFS_CASHOUT"},
        "key": "device_id",
        "window": 60,
        "filter": "amount_ge_10000",
        "inc": False,
    },
    "f.dev_fail_30m": {
        "types": {"LOGIN"},
        "key": "device_id",
        "window": 30,
        "filter": "login_failed",
        "inc": False,
    },
    "f.failed_25m": {
        "types": {"LOGIN"},
        "key": "customer.id",
        "window": 25,
        "filter": "login_failed",
        "inc": False,
    },
}

# f.failed_logins_{20,30,45,60}m
for _n in (20, 30, 45, 60):
    COUNT_FEATURES[f"f.failed_logins_{_n}m"] = {
        "types": {"LOGIN"},
        "key": "customer.id",
        "window": _n,
        "filter": "login_failed",
        "inc": False,
    }

# f.out_count_{10,15,20,25,30}m
for _n in (10, 15, 20, 25, 30):
    COUNT_FEATURES[f"f.out_count_{_n}m"] = {
        "types": set(OUT_TYPES),
        "key": "account_id",
        "window": _n,
        "filter": None,
        "inc": False,
    }

COUNT_FEATURES["f.out_cnt_60m"] = {
    "types": set(OUT_TYPES),
    "key": "account_id",
    "window": 60,
    "filter": None,
    "inc": False,
}

DISTINCT_FEATURES: dict[str, dict] = {
    "f.agents_90m": {
        "types": {"MFS_CASHOUT"},
        "key": "account_id",
        "window": 90,
        "distinct": "agent_id",
        "inc": True,
    },
    "f.cp_senders_30m": {
        "types": {"TRANSFER"},
        "key": "counterparty.account_id",
        "window": 30,
        "distinct": "account_id",
        "inc": True,
    },
    "f.senders_15m": {
        "types": {"TRANSFER"},
        "key": "counterparty.account_id",
        "window": 15,
        "distinct": "account_id",
        "inc": True,
    },
    "f.senders_to_cp_60m": {
        "types": {"TRANSFER"},
        "key": "counterparty.account_id",
        "window": 60,
        "distinct": "account_id",
        "inc": True,
    },
    "f.payers_60m": {
        "types": {"TRANSFER"},
        "key": "counterparty.account_id",
        "window": 60,
        "distinct": "account_id",
        "inc": False,
    },
    "f.dev_people_60m": {
        "types": {"LOGIN", "TRANSFER"},
        "key": "device_id",
        "window": 60,
        "distinct": "customer.id",
        "inc": False,
    },
    "f.devices_60m": {
        "types": {"LOGIN"},
        "key": "customer.id",
        "window": 60,
        "distinct": "device_id",
        "inc": False,
    },
}

SUM_FEATURES: dict[str, dict] = {
    "f.cust_amt_60m": {
        "types": {"TRANSFER", "LOGIN"},
        "key": "customer.id",
        "window": 60,
        "filter": None,
        "inc": False,
    },
    "f.out_new_sum_90m": {
        "types": {"TRANSFER"},
        "key": "account_id",
        "window": 90,
        "filter": "first_seen_null",
        "inc": False,
    },
    "f.out_sum_30m_inc": {
        "types": set(OUT_TYPES),
        "key": "account_id",
        "window": 30,
        "filter": None,
        "inc": True,
    },
}

for _n in (15, 30, 60, 90):
    SUM_FEATURES[f"f.out_sum_{_n}m"] = {
        "types": set(OUT_TYPES),
        "key": "account_id",
        "window": _n,
        "filter": None,
        "inc": False,
    }

MAX_FEATURES: dict[str, dict] = {
    "f.card_max_120m": {
        "types": {"CARD_TXN"},
        "key": "card_id",
        "window": 120,
        "inc": True,
    },
    "f.card_max_30m": {
        "types": {"CARD_TXN"},
        "key": "card_id",
        "window": 30,
        "inc": False,
    },
    "f.cash_max_45m": {
        "types": {"MFS_CASHOUT"},
        "key": "account_id",
        "window": 45,
        "inc": False,
    },
    "f.tr_max_60m": {
        "types": {"TRANSFER"},
        "key": "account_id",
        "window": 60,
        "inc": False,
    },
}

# (counted types, extra filter) -> keyword
MINS_SINCE_FEATURES: dict[str, dict] = {
    "f.mins_since_sim_swap": {"types": {"SIM_SWAP"}, "key": "customer.id", "filter": None},
    "f.mins_since_device_change": {
        "types": {"DEVICE_CHANGE"},
        "key": "customer.id",
        "filter": None,
    },
    "f.mins_since_reset": {"types": {"PASSWORD_RESET"}, "key": "customer.id", "filter": None},
    "f.mins_since_fail": {"types": {"LOGIN"}, "key": "customer.id", "filter": "login_failed"},
    "f.mins_since_login": {
        "types": {"LOGIN"},
        "key": "customer.id",
        "filter": "login_succeeded",
    },
    "f.mins_since_out": {
        "types": set(OUT_TYPES),
        "key": "account_id",
        "filter": None,
    },
}

LAST_FEATURES: dict[str, dict] = {
    "f.last_memo": {"types": {"TRANSFER"}, "key": "account_id", "field": "memo"},
    "f.last_out_memo": {
        "types": {"TRANSFER", "MFS_CASHOUT"},
        "key": "account_id",
        "field": "memo",
    },
    "f.last_reset_method": {"types": {"PASSWORD_RESET"}, "key": "customer.id", "field": "method"},
    "f.new_device": {"types": {"DEVICE_CHANGE"}, "key": "customer.id", "field": "new_device_id"},
}

#: The complete set of feature keywords this implementation understands.
ALL_FEATURES = (
    set(COUNT_FEATURES)
    | set(DISTINCT_FEATURES)
    | set(SUM_FEATURES)
    | set(MAX_FEATURES)
    | set(MINS_SINCE_FEATURES)
    | set(LAST_FEATURES)
)

BUILTIN_FACTS = {
    "account.balance",
    "txn.hour",
    "txn.geo_is_home",
    "txn.amount_pct_of_monthly_avg",
    "counterparty.is_new",
    "counterparty.first_seen_days",
    "counterparty.confirmed_fraud",
    "counterparty.mins_since_beneficiary_add",
}


# --- filters ---------------------------------------------------------------


def _passes_filter(event: dict, filter_name) -> bool:
    if filter_name is None:
        return True
    if filter_name == "amount_le_100":
        amount = event.get("amount")
        return isinstance(amount, int) and not isinstance(amount, bool) and amount <= 100
    if filter_name == "amount_ge_10000":
        amount = event.get("amount")
        return isinstance(amount, int) and not isinstance(amount, bool) and amount >= 10000
    if filter_name == "login_failed":
        return event.get("success") is False
    if filter_name == "login_succeeded":
        return event.get("success") is True
    if filter_name == "first_seen_null":
        counterparty = event.get("counterparty")
        if not isinstance(counterparty, dict):
            return False
        return counterparty.get("first_seen") is None
    return True


def _matches_key(event: dict, key: str, current_value) -> bool:
    """A past event counts only if it has the same non-null key value."""
    past_value = _key_value(event, key)
    if past_value is MISSING:
        return False
    return past_value == current_value


# --- feature computation ---------------------------------------------------


def _candidates(history: list[dict], spec: dict, event: dict, t: int):
    """Past (and optionally current) events matching type/key/window/filter."""
    key = spec["key"]
    current_value = _key_value(event, key)
    if current_value is MISSING:
        # The current event has no value at the key -> the feature is MISSING.
        return None

    types = spec["types"]
    window = spec["window"]
    out = []
    for past in history:
        if past.get("type") not in types:
            continue
        if not _matches_key(past, key, current_value):
            continue
        if not _in_window(past["_epoch"], t, window):
            continue
        if not _passes_filter(past, spec.get("filter")):
            continue
        out.append(past)
    if spec.get("inc"):
        if event.get("type") in types and _passes_filter(event, spec.get("filter")):
            out.append(event)
    return out


def _count_feature(history, spec, event, t) -> int:
    candidates = _candidates(history, spec, event, t)
    if candidates is None:
        return MISSING
    return len(candidates)


def _distinct_feature(history, spec, event, t) -> int:
    candidates = _candidates(history, spec, event, t)
    if candidates is None:
        return MISSING
    values = set()
    for item in candidates:
        value = _dig(item, KEY_PATHS.get(spec["distinct"], (spec["distinct"],)))
        if value is MISSING:
            continue
        values.add((type(value).__name__, value))
    return len(values)


def _sum_feature(history, spec, event, t) -> int:
    candidates = _candidates(history, spec, event, t)
    if candidates is None:
        return MISSING
    total = 0
    for item in candidates:
        amount = item.get("amount")
        if isinstance(amount, bool) or not isinstance(amount, (int, float)):
            continue
        total += amount
    return total


def _max_feature(history, spec, event, t):
    candidates = _candidates(history, spec, event, t)
    if candidates is None:
        return MISSING
    best = None
    for item in candidates:
        amount = item.get("amount")
        if isinstance(amount, bool) or not isinstance(amount, (int, float)):
            continue
        if best is None or amount > best:
            best = amount
    if best is None:
        return MISSING
    return best


def _mins_since_feature(history, spec, event, t):
    key = spec["key"]
    current_value = _key_value(event, key)
    if current_value is MISSING:
        return MISSING
    types = spec["types"]
    latest = None
    for past in history:
        if past.get("type") not in types:
            continue
        if not _matches_key(past, key, current_value):
            continue
        if not _passes_filter(past, spec.get("filter")):
            continue
        if latest is None or past["_seq"] > latest["_seq"]:
            latest = past
    if latest is None:
        return MISSING
    return (t - latest["_epoch"]) // 60


def _last_feature(history, spec, event, t):
    key = spec["key"]
    current_value = _key_value(event, key)
    if current_value is MISSING:
        return MISSING
    types = spec["types"]
    latest = None
    for past in history:
        if past.get("type") not in types:
            continue
        if not _matches_key(past, key, current_value):
            continue
        if latest is None or past["_seq"] > latest["_seq"]:
            latest = past
    if latest is None:
        return MISSING
    value = latest.get(spec["field"], MISSING)
    if value is None:
        return MISSING
    return value


_FEATURE_DISPATCH = {
    "count": _count_feature,
    "distinct": _distinct_feature,
    "sum": _sum_feature,
    "max": _max_feature,
    "mins_since": _mins_since_feature,
    "last": _last_feature,
}


def compute_feature(keyword: str, history: list[dict], event: dict, t: int):
    """Compute one ``f.*`` feature.  Returns ``MISSING`` when undefined."""
    if keyword in COUNT_FEATURES:
        return _count_feature(history, COUNT_FEATURES[keyword], event, t)
    if keyword in DISTINCT_FEATURES:
        return _distinct_feature(history, DISTINCT_FEATURES[keyword], event, t)
    if keyword in SUM_FEATURES:
        return _sum_feature(history, SUM_FEATURES[keyword], event, t)
    if keyword in MAX_FEATURES:
        return _max_feature(history, MAX_FEATURES[keyword], event, t)
    if keyword in MINS_SINCE_FEATURES:
        return _mins_since_feature(history, MINS_SINCE_FEATURES[keyword], event, t)
    if keyword in LAST_FEATURES:
        return _last_feature(history, LAST_FEATURES[keyword], event, t)
    return MISSING


# --- built-in facts --------------------------------------------------------


def builtin_fact(keyword: str, session, event: dict, t: int):
    """Compute one built-in fact (spec section 10.1)."""
    etype = event.get("type")
    account_id = event.get("account_id")

    # ``account.balance``, ``txn.hour`` and ``txn.amount_pct_of_monthly_avg``
    # are money-out facts; ``txn.geo_is_home`` is a money-out fact too, but
    # only for the money-out events that carry a geo.
    if keyword in ("account.balance", "txn.hour", "txn.amount_pct_of_monthly_avg"):
        if etype not in OUT_TYPES:
            return MISSING

    if keyword == "account.balance":
        if account_id is None:
            return MISSING
        return session.accounts.get(account_id, MISSING)

    if keyword == "txn.hour":
        from .timeutil import dhaka_hour

        return dhaka_hour(t)

    if keyword == "txn.geo_is_home":
        if etype not in OUT_TYPES:
            return MISSING
        geo = event.get("geo")
        customer = event.get("customer")
        if geo is None or not isinstance(customer, dict):
            return MISSING
        home = customer.get("home_geo")
        if home is None:
            return MISSING
        return geo == home

    if keyword == "txn.amount_pct_of_monthly_avg":
        amount = event.get("amount")
        customer = event.get("customer")
        if isinstance(amount, bool) or not isinstance(amount, int):
            return MISSING
        if not isinstance(customer, dict):
            return MISSING
        avg = customer.get("avg_monthly_out")
        if isinstance(avg, bool) or not isinstance(avg, int):
            return MISSING
        return (amount * 100) // max(1, avg)

    if etype != "TRANSFER":
        return MISSING

    counterparty = event.get("counterparty") or {}

    if keyword == "counterparty.is_new":
        if not isinstance(counterparty, dict) or "first_seen" not in counterparty:
            return MISSING
        return counterparty.get("first_seen") is None

    if keyword == "counterparty.first_seen_days":
        first_seen = counterparty.get("first_seen")
        if first_seen is None:
            return MISSING
        first_date = parse_date(first_seen)
        if first_date is None:
            return MISSING
        return (dhaka_date(t) - first_date).days

    if keyword == "counterparty.confirmed_fraud":
        cp_account = counterparty.get("account_id")
        if cp_account is None:
            return MISSING
        return cp_account in session.fraud_payees

    if keyword == "counterparty.mins_since_beneficiary_add":
        cp_account = counterparty.get("account_id")
        customer = event.get("customer") or {}
        customer_id = customer.get("id")
        if cp_account is None or customer_id is None:
            return MISSING
        latest = None
        for customer_id_, beneficiary_account, ts in session.beneficiary_adds:
            if customer_id_ != customer_id or beneficiary_account != cp_account:
                continue
            if latest is None or ts > latest:
                latest = ts
        if latest is None:
            return MISSING
        return (t - latest) // 60

    return MISSING


def compute_all(keywords, session, event: dict, t: int) -> dict:
    """Compute every requested keyword.

    The result contains only built-in facts and ``f.*`` features (never
    ``event.*`` keys).  Missing values are ``None`` in the JSON output.
    """
    out: dict = {}
    for keyword in keywords:
        if keyword in BUILTIN_FACTS:
            value = builtin_fact(keyword, session, event, t)
        elif keyword in ALL_FEATURES:
            value = compute_feature(keyword, session.history, event, t)
        else:
            # Unknown keywords (e.g. "unknown.risk_score") are omitted.
            continue
        out[keyword] = None if value is MISSING else value
    return out


def event_fact(fact: str, event: dict):
    """Resolve an ``event.<dotted.path>`` fact against the current event.

    Absent or null -> MISSING.  ``""`` is present.  No array indexing.
    """
    if not fact.startswith("event."):
        return MISSING
    path = fact[len("event.") :].split(".")
    return _dig(event, tuple(path))


def build_facts(keywords, session, event: dict, t: int) -> dict:
    """The facts dict used by the rule evaluator.

    This includes ``event.*`` keys (the evaluator needs them) -- but the
    *reported* facts block omits them (see ``compute_all``).
    """
    out = compute_all(keywords, session, event, t)
    for keyword in keywords:
        if keyword in out:
            continue
        if keyword.startswith("event."):
            value = event_fact(keyword, event)
            out[keyword] = None if value is MISSING else value
    return out
