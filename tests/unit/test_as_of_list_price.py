"""Batch-1204 T1 (owner #314 / #316): the as-of list price of a Connector order line.

A line read by the Connector without the order file has original price == paid price, so its
programme discount is 0. The list price comes from the catalogue snapshot as of the order time,
accepted ONLY by the strict rule; everything else is UNKNOWN (never 0, never a guess).
Synthetic data only."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from decimal import Decimal as D

import pytest

from juli_backend.services.metrics import registry
from juli_backend.services.shopee_profit.as_of_list_price import (
    UNKNOWN_REASONS,
    Snapshot,
    is_eligible,
    paid_unit_price,
    pick_snapshot,
    resolve_list_price,
)

ORDERED = datetime(2026, 11, 20, 3, 0, tzinfo=UTC)
START = ORDERED - timedelta(hours=2)
END = ORDERED + timedelta(hours=10)


def snap(**over) -> Snapshot:
    base = {
        "captured_at": ORDERED - timedelta(hours=5),
        "list_price": D(100000),
        "current_price": D(80000),
    }
    return Snapshot(**{**base, **over})  # last_confirmed_at defaults to None


def campaign(**over) -> dict:
    base = {
        "campaign_type": 3,
        "campaign_start": START,
        "campaign_end": END,
        "campaign_price": D(80000),
        "campaign_count": 1,
    }
    return {**base, **over}


# -- T1-3: the stale limit is a registry constant --


def test_stale_limit_is_a_registry_constant_of_three_days() -> None:
    assert registry.OFFER_PRICE_STALE_DAYS == 3


# -- T1-1: which lines the join applies to --


def test_only_extension_lines_with_original_equal_deal_and_no_promo_are_eligible() -> None:
    answers = {
        "extension, original = deal, no promo": is_eligible(
            "extension", D(80000), D(80000), "none"
        ),
        "file rows keep their own price": is_eligible("file", D(80000), D(80000), "none"),
        "already has a list price": is_eligible("extension", D(100000), D(80000), "none"),
        "flash sale stated": is_eligible("extension", D(80000), D(80000), "flash_sale"),
        "discount stated": is_eligible("extension", D(80000), D(80000), "discount"),
        "api source": is_eligible("api", D(80000), D(80000), "none"),
    }
    assert answers == {
        "extension, original = deal, no promo": True,
        "file rows keep their own price": False,
        "already has a list price": False,
        "flash sale stated": False,
        "discount stated": False,
        "api source": False,
    }


def test_a_combo_line_is_eligible_and_is_judged_on_the_price_before_the_combo() -> None:
    assert is_eligible("extension", D(70000), D(70000), "bundle")
    # deal price 70 000 holds the combo, 10 000 a unit: the price before the combo is 80 000
    assert paid_unit_price("bundle", D(70000), D(10000), 1) == D(80000)
    assert paid_unit_price("bundle", D(70000), D(30000), 3) == D(80000)
    assert paid_unit_price("none", D(80000), D(0), 2) == D(80000)


def test_a_combo_line_without_a_combo_amount_has_no_price_before_combo() -> None:
    assert paid_unit_price("bundle", D(70000), D(0), 1) is None
    assert paid_unit_price("bundle", D(70000), None, 1) is None


def test_pick_snapshot_is_the_latest_captured_at_or_before_the_order() -> None:
    old = snap(captured_at=ORDERED - timedelta(days=2), current_price=D(1))
    new = snap(captured_at=ORDERED - timedelta(hours=1), current_price=D(2))
    after = snap(captured_at=ORDERED + timedelta(minutes=1), current_price=D(3))
    assert pick_snapshot([old, after, new], ORDERED) is new
    assert pick_snapshot([after], ORDERED) is None  # a later read says nothing about the order
    assert pick_snapshot([], ORDERED) is None
    at = snap(captured_at=ORDERED)
    assert pick_snapshot([at], ORDERED) is at  # captured_at <= ordered_at


# -- T1-2: the two accept branches --


def test_accept_price_equality_branch_when_no_campaign_fields_exist() -> None:
    got = resolve_list_price(snap(), ORDERED, D(80000))
    assert got.list_price == D(100000)
    assert got.reason is None
    assert got.low_confidence is True  # price equality alone is the weak test
    assert got.campaign_type is None


def test_accept_campaign_branch_checks_window_type_and_campaign_price() -> None:
    got = resolve_list_price(snap(**campaign()), ORDERED, D(80000))
    assert got.list_price == D(100000)
    assert got.low_confidence is False
    assert got.campaign_type == 3


def test_the_campaign_window_is_start_inclusive_end_exclusive() -> None:
    at_start = resolve_list_price(snap(**campaign(campaign_start=ORDERED)), ORDERED, D(80000))
    assert at_start.list_price == D(100000)
    at_end = resolve_list_price(snap(**campaign(campaign_end=ORDERED)), ORDERED, D(80000))
    assert at_end.list_price is None and at_end.reason == "outside_campaign_window"


# -- T1-2: every unknown case (never 0, never a guess) --


@pytest.mark.parametrize(
    ("snapshot", "paid", "reason"),
    [
        (None, D(80000), "no_snapshot"),
        (snap(current_price=D(79000)), D(80000), "price_mismatch"),
        (snap(current_price=None), D(80000), "price_mismatch"),
        (snap(list_price=D(80000)), D(80000), "list_not_above_paid"),
        (snap(list_price=D(70000)), D(80000), "list_not_above_paid"),
        (snap(list_price=None), D(80000), "list_not_above_paid"),
        (snap(**campaign(campaign_price=D(75000))), D(80000), "campaign_price_mismatch"),
        (snap(**campaign(campaign_type=None)), D(80000), "campaign_type_unknown"),
        (
            snap(**campaign(campaign_start=END, campaign_end=END + timedelta(hours=1))),
            D(80000),
            "outside_campaign_window",
        ),
        (snap(**campaign(campaign_start=None)), D(80000), "campaign_window_unknown"),
        (
            snap(**campaign(campaign_count=2, campaign_price=D(70000))),
            D(80000),
            "ambiguous_campaigns",
        ),
    ],
)
def test_unknown_cases(snapshot, paid, reason) -> None:
    got = resolve_list_price(snapshot, ORDERED, paid)
    assert got.list_price is None  # unknown is not a 0 discount
    assert got.reason == reason
    assert reason in UNKNOWN_REASONS


def test_two_campaigns_are_accepted_only_when_the_paid_price_is_the_lowest_one() -> None:
    got = resolve_list_price(
        snap(**campaign(campaign_count=2, campaign_price=D(80000))), ORDERED, D(80000)
    )
    assert got.list_price == D(100000)


def test_stale_snapshot_is_unknown_past_three_days_and_known_at_exactly_three() -> None:
    limit = timedelta(days=registry.OFFER_PRICE_STALE_DAYS)
    at_limit = resolve_list_price(snap(captured_at=ORDERED - limit), ORDERED, D(80000))
    assert at_limit.list_price == D(100000)
    older = snap(captured_at=ORDERED - limit - timedelta(seconds=1))
    got = resolve_list_price(older, ORDERED, D(80000))
    assert got.list_price is None and got.reason == "stale_snapshot"


def test_a_snapshot_after_the_order_is_unknown_not_used() -> None:
    got = resolve_list_price(snap(captured_at=ORDERED + timedelta(hours=1)), ORDERED, D(80000))
    assert got.list_price is None and got.reason == "no_snapshot"


# -- T1-4: programme_discount = (list - paid) x qty, Uu dai is ONE registry id --


def test_programme_discount_of_a_derived_line_is_list_minus_paid_times_qty() -> None:
    from juli_backend.services.shopee_profit.order_profit import OrderLine

    base = {"order_id": "o", "sku": "S", "product_id": "P", "order_date": ORDERED.date()}
    derived = OrderLine(**base, qty=2, original_price=D(100000), deal_price=D(80000))
    assert derived.programme_discount == D(40000)
    # an unresolved line keeps original == deal: no discount is MEASURED (the loader counts it
    # as unknown instead of presenting this 0 as a result)
    unresolved = OrderLine(**base, qty=2, original_price=D(80000), deal_price=D(80000))
    assert unresolved.programme_discount == D(0)


def test_programme_discount_of_a_derived_combo_line_excludes_the_combo_already_in_the_price() -> (
    None
):
    from juli_backend.services.shopee_profit.order_profit import OrderLine, PromoKind

    # list 100 000, price before the combo 80 000, combo 10 000 a unit already in the deal price
    line = OrderLine(
        order_id="o",
        sku="S",
        product_id="P",
        order_date=ORDERED.date(),
        qty=2,
        original_price=D(100000),
        deal_price=D(70000),
        bundle_discount=D(20000),
        combo_in_price=True,
        promo_kind=PromoKind.NONE,
    )
    assert line.programme_discount == (D(100000) - D(80000)) * 2


def test_uu_dai_is_one_registry_id_made_of_promo_voucher_and_combo() -> None:
    from juli_backend.services.metrics.registry import METRICS, Platform

    metric = METRICS["cost_offers"]
    assert metric.label_vi == "Ưu đãi"
    assert metric.formula == ("sum", "cost_offer_promo", "cost_offer_voucher", "cost_offer_combo")
    note = METRICS["cost_offer_promo"].sources[Platform.shopee].note
    assert "as_of_list_price" in note


# -- last_confirmed_at: the freshness of an unchanged snapshot (owner 04/12, after #317) --
#
# Rule: a snapshot S is the state at the order when S is the latest row with captured_at <=
# ordered_at (no change was recorded since). Its freshness reference is the LATEST read that saw it
# unchanged, ``max(captured_at, last_confirmed_at)``; S is stale only when the order is more than
# the stale limit AFTER that reference. A confirm AFTER the order counts (reads on both sides saw
# the same state, so the price held across the order); a confirm before it counts up to the limit.
# A change-and-revert between two reads is invisible by construction (the reads are daily).

LIMIT = timedelta(days=registry.OFFER_PRICE_STALE_DAYS)


def test_a_confirm_after_the_order_keeps_an_old_snapshot_valid() -> None:
    old = snap(
        captured_at=ORDERED - timedelta(days=20),
        last_confirmed_at=ORDERED + timedelta(hours=6),
    )
    assert resolve_list_price(old, ORDERED, D(80000)).list_price == D(100000)


def test_a_confirm_before_the_order_counts_up_to_the_stale_limit() -> None:
    confirmed = ORDERED - LIMIT
    at_limit = snap(captured_at=ORDERED - timedelta(days=20), last_confirmed_at=confirmed)
    assert resolve_list_price(at_limit, ORDERED, D(80000)).list_price == D(100000)
    older = snap(
        captured_at=ORDERED - timedelta(days=20),
        last_confirmed_at=confirmed - timedelta(seconds=1),
    )
    got = resolve_list_price(older, ORDERED, D(80000))
    assert got.list_price is None and got.reason == "stale_snapshot"


def test_without_a_confirm_the_capture_time_is_the_reference() -> None:
    got = resolve_list_price(
        snap(captured_at=ORDERED - LIMIT - timedelta(seconds=1), last_confirmed_at=None),
        ORDERED,
        D(80000),
    )
    assert got.reason == "stale_snapshot"


def test_a_confirm_earlier_than_the_capture_is_ignored() -> None:
    bad = snap(
        captured_at=ORDERED - LIMIT - timedelta(hours=1),
        last_confirmed_at=ORDERED - timedelta(days=30),
    )
    assert resolve_list_price(bad, ORDERED, D(80000)).reason == "stale_snapshot"
