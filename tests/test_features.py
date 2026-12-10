"""T15 -- feature unit tests (spec section 10 and section 14.3 / T15)."""

from __future__ import annotations

from app.facts import compute_feature
from app.rules import MISSING
from app.session import Session
from app.timeutil import ts_epoch
from tests.conftest import bill_pay, card_txn, cashout, customer, login, salary, transfer


def epoch(ts: str) -> int:
    return ts_epoch(ts)


def hist(*events) -> list[dict]:
    """Build a history list from raw events (adding _epoch / _seq)."""
    out = []
    for index, event in enumerate(events, start=1):
        record = dict(event)
        record["_epoch"] = epoch(event["ts"])
        record["_seq"] = event.get("seq", index)
        out.append(record)
    return out


def compute(keyword, history, current, ts=None):
    t = epoch(ts or current["ts"])
    value = compute_feature(keyword, history, current, t)
    return None if value is MISSING else value


# --- window edges ----------------------------------------------------------


def test_window_end_is_inclusive():
    # event at exactly t-600s counts for a 10 minute window
    history = hist(transfer(seq=2, ts="2026-03-01T22:20:00+06:00"))
    current = transfer(seq=3, ts="2026-03-01T22:30:00+06:00")
    assert compute("f.out_count_10m", history, current) == 1


def test_window_start_is_exclusive():
    # event at t-601s does not count for a 10 minute window
    history = hist(transfer(seq=2, ts="2026-03-01T22:19:59+06:00"))
    current = transfer(seq=3, ts="2026-03-01T22:30:00+06:00")
    assert compute("f.out_count_10m", history, current) == 0


def test_out_count_30m_window():
    history = hist(transfer(seq=2, ts="2026-03-01T22:00:00+06:00"))
    current = transfer(seq=3, ts="2026-03-01T22:30:00+06:00")
    assert compute("f.out_count_30m", history, current) == 1


# --- undefined windows -----------------------------------------------------


def test_undefined_window_is_missing():
    history = hist(transfer(seq=2, ts="2026-03-01T22:29:00+06:00"))
    current = transfer(seq=3, ts="2026-03-01T22:30:00+06:00")
    assert compute("f.out_count_45m", history, current) is None
    assert compute("f.failed_logins_10m", history, current) is None


# --- INC vs non-INC --------------------------------------------------------


def test_out_sum_30m_inc_includes_current():
    current = transfer(seq=3, amount=700, ts="2026-03-01T22:30:00+06:00")
    history = hist(transfer(seq=2, amount=500, ts="2026-03-01T22:25:00+06:00"))
    assert compute("f.out_sum_30m_inc", history, current) == 1200
    assert compute("f.out_sum_30m", history, current) == 500


def test_card_max_120m_includes_current_but_30m_does_not():
    current = card_txn(seq=3, amount=900, ts="2026-03-01T22:30:00+06:00")
    history = hist(card_txn(seq=2, amount=400, ts="2026-03-01T22:25:00+06:00"))
    assert compute("f.card_max_120m", history, current) == 900
    assert compute("f.card_max_30m", history, current) == 400


def test_agents_90m_includes_current():
    current = cashout(seq=3, agent_id="AG-2", ts="2026-03-01T22:30:00+06:00")
    history = hist(cashout(seq=2, agent_id="AG-1", ts="2026-03-01T22:25:00+06:00"))
    assert compute("f.agents_90m", history, current) == 2


def test_payers_60m_excludes_current_but_senders_to_cp_60m_includes():
    current = transfer(seq=3, ts="2026-03-01T22:30:00+06:00")
    history = hist(transfer(seq=2, ts="2026-03-01T22:25:00+06:00"))
    assert compute("f.payers_60m", history, current) == 1
    assert compute("f.senders_to_cp_60m", history, current) == 1
    assert compute("f.cp_senders_30m", history, current) == 1


# --- key matching ----------------------------------------------------------


def test_past_event_with_different_key_does_not_count():
    history = hist(transfer(seq=2, account_id="A-OTHER", ts="2026-03-01T22:25:00+06:00"))
    current = transfer(seq=3, account_id="A-113", ts="2026-03-01T22:30:00+06:00")
    assert compute("f.out_count_10m", history, current) == 0


def test_missing_key_on_current_event_is_missing():
    history = hist(login(seq=2, ts="2026-03-01T22:25:00+06:00"))
    current = login(seq=3, ts="2026-03-01T22:30:00+06:00")
    # device_id is present on both, so it matches; but a feature keyed on
    # account_id has no value on the current LOGIN event.
    assert compute("f.out_count_10m", history, current) is None


def test_past_event_missing_key_never_counts():
    history = hist(login(seq=2, ts="2026-03-01T22:25:00+06:00"))
    current = card_txn(seq=3, ts="2026-03-01T22:30:00+06:00")
    # LOGIN has no card_id, so it never counts for a card feature.
    assert compute("f.card_cnt_5m", history, current) == 0


# --- minutes since ---------------------------------------------------------


def test_mins_since_sim_swap_floors():
    history = hist(
        {
            "type": "SIM_SWAP",
            "ts": "2026-03-01T22:00:00+06:00",
            "seq": 2,
            "customer": customer(),
        }
    )
    current = transfer(seq=3, ts="2026-03-01T22:05:30+06:00")
    assert compute("f.mins_since_sim_swap", history, current) == 5


def test_mins_since_uses_the_latest_event():
    history = hist(
        {"type": "SIM_SWAP", "ts": "2026-03-01T22:00:00+06:00", "seq": 2, "customer": customer()},
        {"type": "SIM_SWAP", "ts": "2026-03-01T22:20:00+06:00", "seq": 3, "customer": customer()},
    )
    current = transfer(seq=4, ts="2026-03-01T22:30:00+06:00")
    assert compute("f.mins_since_sim_swap", history, current) == 10


def test_mins_since_missing_returns_none():
    current = transfer(seq=2, ts="2026-03-01T22:30:00+06:00")
    assert compute("f.mins_since_sim_swap", [], current) is None


def test_mins_since_out_covers_all_four_outgoing_types():
    for builder in (transfer, card_txn, cashout, bill_pay):
        history = hist(builder(seq=2, ts="2026-03-01T22:20:00+06:00"))
        current = transfer(seq=3, ts="2026-03-01T22:30:00+06:00")
        assert compute("f.mins_since_out", history, current) == 10, builder.__name__


def test_mins_since_out_is_missing_without_an_earlier_outgoing_payment():
    current = transfer(seq=2, ts="2026-03-01T22:30:00+06:00")
    assert compute("f.mins_since_out", [], current) is None


def test_mins_since_out_uses_the_latest_outgoing_payment():
    history = hist(
        transfer(seq=2, ts="2026-03-01T22:00:00+06:00"),
        card_txn(seq=3, ts="2026-03-01T22:20:00+06:00"),
    )
    current = transfer(seq=4, ts="2026-03-01T22:30:00+06:00")
    assert compute("f.mins_since_out", history, current) == 10


# --- last value ------------------------------------------------------------


def test_last_memo_uses_latest_transfer_even_without_memo():
    history = hist(
        transfer(seq=2, ts="2026-03-01T22:10:00+06:00", memo="hello"),
        transfer(seq=3, ts="2026-03-01T22:20:00+06:00"),
    )
    current = transfer(seq=4, ts="2026-03-01T22:30:00+06:00")
    assert compute("f.last_memo", history, current) is None


def test_last_out_memo_uses_latest_transfer_or_cashout():
    history = hist(
        transfer(seq=2, ts="2026-03-01T22:10:00+06:00", memo="hello"),
        cashout(seq=3, ts="2026-03-01T22:20:00+06:00", memo="cash"),
    )
    current = transfer(seq=4, ts="2026-03-01T22:30:00+06:00")
    assert compute("f.last_out_memo", history, current) == "cash"


def test_new_device_is_the_new_device_of_the_latest_device_change():
    history = hist(
        {
            "type": "DEVICE_CHANGE",
            "ts": "2026-03-01T22:00:00+06:00",
            "seq": 2,
            "customer": customer(),
            "old_device_id": "D1",
            "new_device_id": "D2",
        },
        {
            "type": "DEVICE_CHANGE",
            "ts": "2026-03-01T22:20:00+06:00",
            "seq": 3,
            "customer": customer(),
            "old_device_id": "D2",
            "new_device_id": "D3",
        },
    )
    current = transfer(seq=4, ts="2026-03-01T22:30:00+06:00")
    assert compute("f.new_device", history, current) == "D3"


# --- filters ---------------------------------------------------------------


def test_small_card_10m_only_counts_small_amounts():
    history = hist(
        card_txn(seq=2, amount=100, ts="2026-03-01T22:25:00+06:00"),
        card_txn(seq=3, amount=101, ts="2026-03-01T22:26:00+06:00"),
    )
    current = card_txn(seq=4, amount=50, ts="2026-03-01T22:30:00+06:00")
    assert compute("f.small_card_10m", history, current) == 1


def test_dev_big_60m_ignores_cashouts_because_they_have_no_device_id():
    history = hist(cashout(seq=2, amount=50000, ts="2026-03-01T22:25:00+06:00"))
    current = transfer(seq=3, amount=50000, ts="2026-03-01T22:30:00+06:00")
    assert compute("f.dev_big_60m", history, current) == 0


def test_dev_big_60m_counts_big_transfers_on_the_same_device():
    history = hist(transfer(seq=2, amount=10000, ts="2026-03-01T22:25:00+06:00"))
    current = transfer(seq=3, amount=50000, ts="2026-03-01T22:30:00+06:00")
    assert compute("f.dev_big_60m", history, current) == 1


def test_failed_logins_only_count_failed_logins():
    history = hist(
        login(seq=2, success=False, ts="2026-03-01T22:25:00+06:00"),
        login(seq=3, success=True, ts="2026-03-01T22:26:00+06:00"),
    )
    current = transfer(seq=4, ts="2026-03-01T22:30:00+06:00")
    assert compute("f.failed_logins_45m", history, current) == 1
    assert compute("f.failed_25m", history, current) == 1


def test_distinct_counts_are_type_strict():
    history = hist(
        login(seq=2, device_id="D1", ts="2026-03-01T22:25:00+06:00"),
        login(seq=3, device_id="D2", ts="2026-03-01T22:26:00+06:00"),
    )
    current = login(seq=4, device_id="D3", ts="2026-03-01T22:30:00+06:00")
    assert compute("f.devices_60m", history, current) == 2


# --- sums ------------------------------------------------------------------


def test_out_new_sum_90m_only_counts_new_payees():
    history = hist(
        transfer(seq=2, amount=1000, first_seen=None, ts="2026-03-01T22:25:00+06:00"),
        transfer(seq=3, amount=2000, first_seen="2025-01-01", ts="2026-03-01T22:26:00+06:00"),
    )
    current = transfer(seq=4, ts="2026-03-01T22:30:00+06:00")
    assert compute("f.out_new_sum_90m", history, current) == 1000


def test_cust_amt_60m_sums_transfers_of_the_same_customer():
    history = hist(
        transfer(seq=2, amount=1000, ts="2026-03-01T22:25:00+06:00"),
        transfer(seq=3, amount=2000, ts="2026-03-01T22:26:00+06:00"),
        transfer(seq=4, amount=5000, ts="2026-03-01T22:27:00+06:00", cust=customer("C-OTHER")),
    )
    current = transfer(seq=5, ts="2026-03-01T22:30:00+06:00")
    assert compute("f.cust_amt_60m", history, current) == 3000


# --- built-in facts --------------------------------------------------------


def test_builtin_account_balance_and_hour():
    session = Session(session_id="S")
    session.accounts["A-113"] = 80000
    current = transfer(seq=2, amount=5000, ts="2026-03-01T22:30:00+06:00")
    t = epoch(current["ts"])

    from app.facts import builtin_fact

    assert builtin_fact("account.balance", session, current, t) == 80000
    assert builtin_fact("txn.hour", session, current, t) == 22
    assert builtin_fact("txn.geo_is_home", session, current, t) is True


def test_builtin_amount_pct():
    session = Session(session_id="S")
    current = transfer(seq=2, amount=5000, ts="2026-03-01T22:30:00+06:00")
    current["customer"]["avg_monthly_out"] = 20000
    t = epoch(current["ts"])

    from app.facts import builtin_fact

    assert builtin_fact("txn.amount_pct_of_monthly_avg", session, current, t) == 25


def test_builtin_counterparty_facts():
    session = Session(session_id="S")
    current = transfer(seq=2, first_seen=None, ts="2026-03-01T22:30:00+06:00")
    t = epoch(current["ts"])

    from app.facts import builtin_fact
    from app.rules import MISSING

    assert builtin_fact("counterparty.is_new", session, current, t) is True
    assert builtin_fact("counterparty.first_seen_days", session, current, t) is MISSING
    assert builtin_fact("counterparty.confirmed_fraud", session, current, t) is False

    current["counterparty"]["first_seen"] = "2026-03-01"
    assert builtin_fact("counterparty.first_seen_days", session, current, t) == 0


def test_builtin_facts_missing_on_wrong_event_type():
    session = Session(session_id="S")
    current = card_txn(seq=2, ts="2026-03-01T22:30:00+06:00")
    t = epoch(current["ts"])

    from app.facts import builtin_fact
    from app.rules import MISSING

    assert builtin_fact("counterparty.is_new", session, current, t) is MISSING
    assert builtin_fact("txn.geo_is_home", session, current, t) is MISSING


def test_builtin_money_out_facts_are_missing_on_money_in_events():
    """The keyword table scopes these three to money-out events."""
    session = Session(session_id="S")
    session.accounts["A-113"] = 80000
    current = salary(seq=2, ts="2026-03-01T22:30:00+06:00", amount=700)
    t = epoch(current["ts"])

    from app.facts import builtin_fact
    from app.rules import MISSING

    assert builtin_fact("account.balance", session, current, t) is MISSING
    assert builtin_fact("txn.hour", session, current, t) is MISSING
    assert builtin_fact("txn.amount_pct_of_monthly_avg", session, current, t) is MISSING


def test_builtin_money_out_facts_are_present_on_money_out_events():
    session = Session(session_id="S")
    session.accounts["A-113"] = 80000
    current = transfer(seq=2, ts="2026-03-01T22:30:00+06:00", amount=15000)
    t = epoch(current["ts"])

    from app.facts import builtin_fact

    assert builtin_fact("account.balance", session, current, t) == 80000
    assert builtin_fact("txn.hour", session, current, t) == 22
    # floor(15000 * 100 / 50000)
    assert builtin_fact("txn.amount_pct_of_monthly_avg", session, current, t) == 30


def test_the_keyword_table_matches_the_registry():
    """The feature registry agrees with the contest's keyword table."""
    from pathlib import Path
    import subprocess
    import sys

    script = Path(__file__).resolve().parent.parent / "scripts" / "check_keywords.py"
    result = subprocess.run(
        [sys.executable, str(script)],
        capture_output=True,
        text=True,
    )
    assert result.returncode == 0, result.stdout + result.stderr


def test_bill_pay_counts_toward_out_count():
    history = hist(bill_pay(seq=2, ts="2026-03-01T22:25:00+06:00"))
    current = transfer(seq=3, ts="2026-03-01T22:30:00+06:00")
    assert compute("f.out_count_10m", history, current) == 1
    # f.bills_20m is keyed on account_id, which the BILL_PAY shares.
    assert compute("f.bills_20m", history, current) == 1
