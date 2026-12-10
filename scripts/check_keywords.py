"""Check ``app/facts.py`` against the contest's keyword table.

The keyword table lives in ``problem_set/Night_Watch_Rule_Language.pdf``,
section 2.  This script transcribes it -- independently of ``app/facts.py`` --
and diffs it against the implementation's registry.

    .venv/bin/python scripts/check_keywords.py

Exit code 0 when the registry matches the table, 1 otherwise.
"""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from app.facts import (  # noqa: E402
    ALL_FEATURES,
    BUILTIN_FACTS,
    COUNT_FEATURES,
    DISTINCT_FEATURES,
    LAST_FEATURES,
    MAX_FEATURES,
    MINS_SINCE_FEATURES,
    SUM_FEATURES,
)

OUT_TYPES = {"TRANSFER", "MFS_CASHOUT", "CARD_TXN", "BILL_PAY"}

#: The keyword table, transcribed from the PDF.
#: (types, key, window, filter, inc) for the counted kinds;
#: (types, key, filter) for minutes-since;
#: (types, key, field) for last-value.
TABLE: dict[str, tuple] = {
    # --- counts ------------------------------------------------------------
    "f.agents_90m": ({"MFS_CASHOUT"}, "account_id", 90, None, True),
    "f.bills_20m": ({"BILL_PAY"}, "account_id", 20, None, False),
    "f.card_30m": ({"CARD_TXN"}, "card_id", 30, None, False),
    "f.card_cnt_5m": ({"CARD_TXN"}, "card_id", 5, None, False),
    "f.card_count_10m": ({"CARD_TXN"}, "card_id", 10, None, False),
    "f.card_txn_15m": ({"CARD_TXN"}, "card_id", 15, None, False),
    "f.cash_count_60m": ({"MFS_CASHOUT"}, "customer.id", 60, None, False),
    "f.cashouts_10m": ({"MFS_CASHOUT"}, "account_id", 10, None, False),
    "f.dev_big_60m": ({"TRANSFER", "MFS_CASHOUT"}, "device_id", 60, "amount_ge_10000", False),
    "f.dev_fail_30m": ({"LOGIN"}, "device_id", 30, "login_failed", False),
    "f.dev_people_60m": ({"LOGIN", "TRANSFER"}, "device_id", 60, None, False),
    "f.devices_60m": ({"LOGIN"}, "customer.id", 60, None, False),
    "f.failed_25m": ({"LOGIN"}, "customer.id", 25, "login_failed", False),
    "f.out_cnt_60m": (OUT_TYPES, "account_id", 60, None, False),
    "f.payers_60m": ({"TRANSFER"}, "counterparty.account_id", 60, None, False),
    "f.small_card_10m": ({"CARD_TXN"}, "card_id", 10, "amount_le_100", False),
    # --- distinct counts --------------------------------------------------
    "f.cp_senders_30m": ({"TRANSFER"}, "counterparty.account_id", 30, None, True),
    "f.senders_15m": ({"TRANSFER"}, "counterparty.account_id", 15, None, True),
    "f.senders_to_cp_60m": ({"TRANSFER"}, "counterparty.account_id", 60, None, True),
    # --- sums --------------------------------------------------------------
    "f.cust_amt_60m": ({"TRANSFER", "LOGIN"}, "customer.id", 60, None, False),
    "f.out_new_sum_90m": ({"TRANSFER"}, "account_id", 90, "first_seen_null", False),
    "f.out_sum_30m_inc": (OUT_TYPES, "account_id", 30, None, True),
    # --- maxima ------------------------------------------------------------
    "f.card_max_120m": ({"CARD_TXN"}, "card_id", 120, None, True),
    "f.card_max_30m": ({"CARD_TXN"}, "card_id", 30, None, False),
    "f.cash_max_45m": ({"MFS_CASHOUT"}, "account_id", 45, None, False),
    "f.tr_max_60m": ({"TRANSFER"}, "account_id", 60, None, False),
}

#: Families the table defines for several windows.
for _n in (20, 30, 45, 60):
    TABLE[f"f.failed_logins_{_n}m"] = ({"LOGIN"}, "customer.id", _n, "login_failed", False)
for _n in (10, 15, 20, 25, 30):
    TABLE[f"f.out_count_{_n}m"] = (OUT_TYPES, "account_id", _n, None, False)
for _n in (15, 30, 60, 90):
    TABLE[f"f.out_sum_{_n}m"] = (OUT_TYPES, "account_id", _n, None, False)

#: The minutes-since and last-value features.
MINS_TABLE = {
    "f.mins_since_sim_swap": ({"SIM_SWAP"}, "customer.id", None),
    "f.mins_since_device_change": ({"DEVICE_CHANGE"}, "customer.id", None),
    "f.mins_since_reset": ({"PASSWORD_RESET"}, "customer.id", None),
    "f.mins_since_fail": ({"LOGIN"}, "customer.id", "login_failed"),
    "f.mins_since_login": ({"LOGIN"}, "customer.id", "login_succeeded"),
    "f.mins_since_out": (OUT_TYPES, "account_id", None),
}

LAST_TABLE = {
    "f.last_memo": ({"TRANSFER"}, "account_id", "memo"),
    "f.last_out_memo": ({"TRANSFER", "MFS_CASHOUT"}, "account_id", "memo"),
    "f.last_reset_method": ({"PASSWORD_RESET"}, "customer.id", "method"),
    "f.new_device": ({"DEVICE_CHANGE"}, "customer.id", "new_device_id"),
}

BUILTIN_TABLE = {
    "account.balance",
    "txn.hour",
    "txn.geo_is_home",
    "txn.amount_pct_of_monthly_avg",
    "counterparty.is_new",
    "counterparty.first_seen_days",
    "counterparty.confirmed_fraud",
    "counterparty.mins_since_beneficiary_add",
}


def _norm(types) -> set[str]:
    return set(types)


def main() -> int:
    problems: list[str] = []

    # 1. The keyword sets.
    wanted = set(TABLE) | set(MINS_TABLE) | set(LAST_TABLE)
    if wanted != set(ALL_FEATURES):
        for missing in sorted(wanted - set(ALL_FEATURES)):
            problems.append(f"missing feature: {missing}")
        for extra in sorted(set(ALL_FEATURES) - wanted):
            problems.append(f"unknown feature: {extra}")

    if BUILTIN_TABLE != set(BUILTIN_FACTS):
        for missing in sorted(BUILTIN_TABLE - set(BUILTIN_FACTS)):
            problems.append(f"missing built-in fact: {missing}")
        for extra in sorted(set(BUILTIN_FACTS) - BUILTIN_TABLE):
            problems.append(f"unknown built-in fact: {extra}")

    # 2. The counted kinds (count / distinct / sum / max).
    counted = {**COUNT_FEATURES, **SUM_FEATURES, **MAX_FEATURES}
    distinct = DISTINCT_FEATURES
    for name, (types, key, window, filt, inc) in sorted(TABLE.items()):
        spec = counted.get(name) or distinct.get(name)
        if spec is None:
            continue
        if _norm(spec["types"]) != _norm(types):
            problems.append(
                f"{name}: types {sorted(spec['types'])} != {sorted(types)}"
            )
        if spec["key"] != key:
            problems.append(f"{name}: key {spec['key']!r} != {key!r}")
        if spec.get("window") != window:
            problems.append(f"{name}: window {spec.get('window')} != {window}")
        if spec.get("filter") != filt:
            problems.append(f"{name}: filter {spec.get('filter')!r} != {filt!r}")
        if bool(spec.get("inc")) != bool(inc):
            problems.append(f"{name}: inc {spec.get('inc')} != {inc}")

    # 3. The distinct-count source column.
    distinct_sources = {
        "f.agents_90m": "agent_id",
        "f.cp_senders_30m": "account_id",
        "f.senders_15m": "account_id",
        "f.senders_to_cp_60m": "account_id",
        "f.payers_60m": "account_id",
        "f.dev_people_60m": "customer.id",
        "f.devices_60m": "device_id",
    }
    for name, source in sorted(distinct_sources.items()):
        spec = distinct.get(name)
        if spec and spec.get("distinct") != source:
            problems.append(
                f"{name}: distinct source {spec.get('distinct')!r} != {source!r}"
            )

    # 4. The minutes-since and last-value features.
    for name, (types, key, filt) in sorted(MINS_TABLE.items()):
        spec = MINS_SINCE_FEATURES.get(name)
        if spec is None:
            continue
        if _norm(spec["types"]) != _norm(types):
            problems.append(f"{name}: types {sorted(spec['types'])} != {sorted(types)}")
        if spec["key"] != key:
            problems.append(f"{name}: key {spec['key']!r} != {key!r}")
        if spec.get("filter") != filt:
            problems.append(f"{name}: filter {spec.get('filter')!r} != {filt!r}")

    for name, (types, key, field) in sorted(LAST_TABLE.items()):
        spec = LAST_FEATURES.get(name)
        if spec is None:
            continue
        if _norm(spec["types"]) != _norm(types):
            problems.append(f"{name}: types {sorted(spec['types'])} != {sorted(types)}")
        if spec["key"] != key:
            problems.append(f"{name}: key {spec['key']!r} != {key!r}")
        if spec.get("field") != field:
            problems.append(f"{name}: field {spec.get('field')!r} != {field!r}")

    if problems:
        print(f"{len(problems)} problem(s):")
        for problem in problems:
            print(f"  - {problem}")
        return 1

    print(f"the registry matches the keyword table: {len(ALL_FEATURES)} features, "
          f"{len(BUILTIN_FACTS)} built-in facts")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
