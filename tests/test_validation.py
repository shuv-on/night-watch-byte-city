"""T13 -- one test per error case (spec section 14.3 / T13).

Each invalid event has exactly one problem.  An invalid event changes no
state, is not stored, and does not consume its seq -- the grader may send a
valid event with that seq afterwards.
"""

from __future__ import annotations

import pytest

from app.session import sessions
from tests.conftest import (
    customer,
    envelope,
    login,
    session_start,
    transfer,
    verdict,
)

pytestmark = pytest.mark.asyncio


async def post(client, event):
    return await client.post("/decide", json=event)


async def post_raw(client, body: bytes):
    return await client.post(
        "/decide", content=body, headers={"content-type": "application/json"}
    )


async def expect(client, event, status, code):
    response = await post(client, event)
    assert response.status_code == status, (event.get("type"), response.status_code, response.text)
    assert response.json() == {"error": code}
    return response


async def test_malformed_json(client):
    response = await post_raw(client, b"not json at all")
    assert response.status_code == 400
    assert response.json() == {"error": "MALFORMED_JSON"}


async def test_json_array_body_is_malformed(client):
    response = await post_raw(client, b"[1, 2, 3]")
    assert response.status_code == 400
    assert response.json() == {"error": "MALFORMED_JSON"}


async def test_json_string_body_is_malformed(client):
    response = await post_raw(client, b'"hello"')
    assert response.status_code == 400
    assert response.json() == {"error": "MALFORMED_JSON"}


async def test_missing_type_is_missing_field(client):
    await expect(client, {"session_id": "S-1", "seq": 1}, 400, "MISSING_FIELD")


async def test_null_type_is_missing_field(client):
    await expect(client, {"session_id": "S-1", "seq": 1, "type": None}, 400, "MISSING_FIELD")


async def test_unknown_type(client):
    await expect(
        client,
        envelope("S-1", 1, "NOT_A_TYPE", "2026-03-01T22:00:00+06:00"),
        400,
        "UNKNOWN_TYPE",
    )


async def test_missing_envelope_field(client):
    event = session_start()
    del event["ts"]
    await expect(client, event, 400, "MISSING_FIELD")


async def test_missing_received_at_is_missing_field(client):
    event = session_start()
    del event["received_at"]
    await expect(client, event, 400, "MISSING_FIELD")


async def test_null_received_at_is_missing_field(client):
    event = session_start()
    event["received_at"] = None
    await expect(client, event, 400, "MISSING_FIELD")


async def test_missing_session_id(client):
    event = session_start()
    del event["session_id"]
    await expect(client, event, 400, "MISSING_FIELD")


async def test_seq_zero_is_invalid(client):
    event = session_start(seq=0)
    await expect(client, event, 400, "INVALID_FIELD")


async def test_seq_negative_is_invalid(client):
    event = session_start(seq=-1)
    await expect(client, event, 400, "INVALID_FIELD")


async def test_seq_float_is_invalid(client):
    event = session_start(seq=1.0)
    await expect(client, event, 400, "INVALID_FIELD")


async def test_seq_bool_is_invalid(client):
    event = session_start(seq=True)
    await expect(client, event, 400, "INVALID_FIELD")


async def test_bad_timestamp(client):
    event = session_start(ts="2026-03-01 22:00:00")
    await expect(client, event, 400, "INVALID_FIELD")


async def test_impossible_timestamp(client):
    event = session_start(ts="2026-02-30T22:00:00+06:00")
    await expect(client, event, 400, "INVALID_FIELD")


async def test_timestamp_without_offset(client):
    event = session_start(ts="2026-03-01T22:00:00")
    await expect(client, event, 400, "INVALID_FIELD")


async def test_unknown_session(client):
    await expect(client, transfer(session_id="NOPE", seq=1), 400, "UNKNOWN_SESSION")


async def test_unknown_account(client):
    await post(client, session_start())
    await expect(
        client,
        transfer(seq=2, account_id="A-NOPE"),
        400,
        "UNKNOWN_ACCOUNT",
    )


async def test_internal_counterparty_not_in_accounts(client):
    await post(client, session_start())
    event = transfer(seq=2, rail="INTERNAL")
    await expect(client, event, 400, "UNKNOWN_ACCOUNT")


async def test_internal_counterparty_in_accounts_is_ok(client):
    await post(
        client,
        session_start(
            accounts=[
                {"account_id": "A-113", "customer_id": "C-1", "balance": 80000},
                {"account_id": "A-200", "customer_id": "C-2", "balance": 0},
            ]
        ),
    )
    event = transfer(seq=2, rail="INTERNAL", amount=100)
    event["counterparty"]["account_id"] = "A-200"
    response = await post(client, event)
    assert response.status_code == 200


async def test_amount_float_is_invalid(client):
    await post(client, session_start())
    await expect(client, transfer(seq=2, amount=1.5), 400, "INVALID_FIELD")


async def test_amount_zero_is_invalid(client):
    await post(client, session_start())
    await expect(client, transfer(seq=2, amount=0), 400, "INVALID_FIELD")


async def test_amount_negative_is_invalid(client):
    await post(client, session_start())
    await expect(client, transfer(seq=2, amount=-5), 400, "INVALID_FIELD")


async def test_amount_string_is_invalid(client):
    await post(client, session_start())
    await expect(client, transfer(seq=2, amount="100"), 400, "INVALID_FIELD")


async def test_amount_bool_is_invalid(client):
    await post(client, session_start())
    await expect(client, transfer(seq=2, amount=True), 400, "INVALID_FIELD")


async def test_amount_integral_float_is_still_invalid(client):
    await post(client, session_start())
    await expect(client, transfer(seq=2, amount=100.0), 400, "INVALID_FIELD")


async def test_unknown_rail(client):
    await post(client, session_start())
    await expect(client, transfer(seq=2, rail="SWIFT"), 400, "INVALID_FIELD")


async def test_unknown_entry_mode(client):
    await post(client, session_start())
    event = envelope(
        "S-1",
        2,
        "CARD_TXN",
        "2026-03-01T22:00:00+06:00",
        customer=customer(),
        account_id="A-113",
        amount=100,
        card_id="CARD-1",
        merchant={"id": "M", "category": "X", "country": "BD"},
        entry_mode="ATM",
    )
    await expect(client, event, 400, "INVALID_FIELD")


async def test_unknown_verdict(client):
    await post(client, session_start())
    await expect(client, verdict(seq=2, v="MAYBE"), 400, "INVALID_FIELD")


async def test_unknown_segment(client):
    await post(client, session_start())
    event = login(seq=2, cust=customer(segment="RICH"))
    await expect(client, event, 400, "INVALID_FIELD")


async def test_unknown_age_band(client):
    await post(client, session_start())
    event = login(seq=2, cust=customer(age_band="1-2"))
    await expect(client, event, 400, "INVALID_FIELD")


async def test_counterparty_first_seen_key_absent_is_missing_field(client):
    await post(client, session_start())
    event = transfer(seq=2)
    del event["counterparty"]["first_seen"]
    await expect(client, event, 400, "MISSING_FIELD")


async def test_counterparty_first_seen_null_is_valid(client):
    await post(client, session_start())
    event = transfer(seq=2, first_seen=None)
    response = await post(client, event)
    assert response.status_code == 200


async def test_counterparty_first_seen_bad_date_is_invalid(client):
    await post(client, session_start())
    event = transfer(seq=2, first_seen="01-01-2025")
    await expect(client, event, 400, "INVALID_FIELD")


async def test_memo_may_be_null_or_absent(client):
    await post(client, session_start())
    with_null = transfer(seq=2, amount=100)
    with_null["memo"] = None
    assert (await post(client, with_null)).status_code == 200

    without = transfer(seq=3, amount=100)
    assert (await post(client, without)).status_code == 200


async def test_missing_type_specific_field_is_missing_field(client):
    await post(client, session_start())
    event = transfer(seq=2)
    del event["rail"]
    await expect(client, event, 400, "MISSING_FIELD")


async def test_null_type_specific_field_is_missing_field(client):
    await post(client, session_start())
    event = transfer(seq=2)
    event["rail"] = None
    await expect(client, event, 400, "MISSING_FIELD")


async def test_missing_customer_block_is_missing_field(client):
    await post(client, session_start())
    event = login(seq=2)
    del event["customer"]
    await expect(client, event, 400, "MISSING_FIELD")


async def test_customer_field_of_wrong_type_is_invalid(client):
    await post(client, session_start())
    event = login(seq=2)
    event["customer"]["account_age_days"] = "many"
    await expect(client, event, 400, "INVALID_FIELD")


async def test_extra_unknown_fields_are_ignored(client):
    await post(client, session_start())
    event = transfer(seq=2, amount=100)
    event["something_else"] = {"a": 1}
    response = await post(client, event)
    assert response.status_code == 200


async def test_invalid_event_changes_no_state_and_the_seq_stays_usable(client):
    await post(client, session_start())

    bad = transfer(seq=2, amount=-5)
    await expect(client, bad, 400, "INVALID_FIELD")

    session = sessions.get("S-1")
    assert session.next_seq == 2
    # Only the SESSION_START is stored; the invalid event is not.
    assert set(session.stored.keys()) == {1}
    assert len(session.history) == 1

    # The seq can be used afterwards with a valid event.
    good = transfer(seq=2, amount=100)
    response = await post(client, good)
    assert response.status_code == 200
    assert session.next_seq == 3


async def test_health_endpoint(client):
    response = await client.get("/health")
    assert response.status_code == 200
    assert response.json() == {"status": "ok"}
