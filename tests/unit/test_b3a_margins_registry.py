"""Batch 3 slice A: margin sites read the registry (made-up numbers)."""

from __future__ import annotations

from decimal import Decimal

from juli_backend.services.metrics.registry import COGS_FALLBACK_SHARE
from juli_backend.services.shop_inputs.fallback import assumed_cost
from juli_backend.services.shopee_builder.engine.wire import _margin_pct
from juli_backend.services.shopee_profit import registry_ratios as rr
from juli_backend.services.shopee_profit.money import pct_points


def test_assumed_cost_reads_registry_share() -> None:
    price = Decimal(90000)
    assert assumed_cost(price) == price / 3
    assert abs(assumed_cost(price) - price * COGS_FALLBACK_SHARE) < Decimal("0.000001")
    assert assumed_cost(Decimal(200000)) == Decimal(200000) / 3
    assert round(assumed_cost(price)) == 30000
    assert assumed_cost(price, Decimal(40)) == Decimal(54000)


def test_margin_points_matches_old_hand_rounding() -> None:
    profit, net = Decimal(1234), Decimal(10000)
    old = float(pct_points(profit / net))
    assert rr.margin_points(profit, net) == old == 12.3
    assert rr.margin_points(profit, net, metric="margin_contribution") == 12.3


def test_margin_points_unknown_or_non_positive_base_is_none() -> None:
    assert rr.margin_points(None, Decimal(10)) is None
    assert rr.margin_points(Decimal(5), None) is None
    assert rr.margin_points(Decimal(5), Decimal(0)) is None
    assert rr.margin_points(Decimal(5), Decimal(-3)) is None


def test_wire_margin_pct_goes_through_the_helper() -> None:
    assert _margin_pct(Decimal(250), Decimal(1000)) == rr.margin_points(Decimal(250), Decimal(1000))
    assert _margin_pct(Decimal(-50), Decimal(1000)) == -5.0
    assert _margin_pct(None, Decimal(1000)) is None


def test_margin_contribution_zero_base_is_none_like_safe_div() -> None:
    assert rr.margin_contribution(Decimal(10), Decimal(0)) is None
    assert rr.margin_contribution(Decimal(10), Decimal(40)) == Decimal("0.25")
