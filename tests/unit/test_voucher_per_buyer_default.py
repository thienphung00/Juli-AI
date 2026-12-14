"""B-perbuyer (30/11): a voucher with no per-buyer limit set is sent as 1 per buyer, and the
card shows the same value. One named default serves the fill sheet and the Connector payload;
the demo reads the same constant (the web demo app voucher-per-buyer test)."""

from __future__ import annotations

from datetime import UTC, datetime

from juli_backend.services.shopee_recommendations import fill_queue, sheet

INPUTS = {"name": "JULI TEST", "start": "2026-11-25", "end": "2026-11-26"}
AFTER = {"value": 1000, "min_spend": 5_000_000, "quantity": 10, "days": 2}


def _per_buyer_field(inputs: dict) -> object:
    sh = sheet.build_sheet(
        "min_spend_voucher", {"voucher_id": None}, {}, AFTER, inputs, names={}, items=[]
    )
    return {s["field"]: s["after"] for s in sh["steps"]}["Lượt sử dụng tối đa/Người mua"]


def test_the_default_is_one_per_buyer():
    assert sheet.VOUCHER_PER_BUYER_DEFAULT == 1


def test_an_unset_limit_fills_the_sheet_and_the_connector_payload_with_the_default():
    assert _per_buyer_field(dict(INPUTS)) == sheet.VOUCHER_PER_BUYER_DEFAULT
    payload = fill_queue._voucher_payload(
        {"title": "V"},
        {**INPUTS, "value": 1000, "quantity": 10},
        "JC-2611-0007",
        1,
        datetime(2026, 11, 24, tzinfo=UTC),
        [],
    )
    assert payload is not None
    assert payload["per_buyer"] == sheet.VOUCHER_PER_BUYER_DEFAULT


def test_a_set_limit_is_sent_as_set():
    assert _per_buyer_field({**INPUTS, "per_user_limit": 3}) == 3
    payload = fill_queue._voucher_payload(
        {"title": "V"},
        {**INPUTS, "value": 1000, "quantity": 10, "per_user_limit": 3},
        "JC-2611-0007",
        1,
        datetime(2026, 11, 24, tzinfo=UTC),
        [],
    )
    assert payload is not None
    assert payload["per_buyer"] == 3
