"""D10-registry-chat-ratios-x (D432): the six ratios Chat computed itself are registry ids. Each
is None when a part is unknown or its denominator is 0; cpa also when the campaign has no own
order (≤ 0)."""

from __future__ import annotations

from decimal import Decimal as D

import pytest

from juli_backend.services.metrics.compute import raw_value
from juli_backend.services.metrics.registry import METRICS

CHAT_IDS = (
    "profit_per_order",
    "profit_rate_order_value",
    "voucher_cost_pct",
    "voucher_cost_per_order",
    "cpa",
    "break_even_added_basket",
)


def test_every_chat_ratio_is_a_registry_id_that_is_not_summable() -> None:
    assert all(i in METRICS and not METRICS[i].summable for i in CHAT_IDS)


def test_profit_per_order_is_the_order_weighted_mean() -> None:
    # two groups: 3 orders at 10.000 and 1 order at 30.000 -> 60.000 over 4 orders
    got = raw_value("profit_per_order", {"orders": D(4)}, given={"profit": D(60_000)})
    assert got == D(15_000)
    assert raw_value("profit_per_order", {"orders": D(0)}, given={"profit": D(60_000)}) is None
    assert raw_value("profit_per_order", {"orders": D(4)}, given={"profit": None}) is None


def test_profit_rate_is_profit_per_order_over_aov() -> None:
    got = raw_value(
        "profit_rate_order_value",
        {"gmv": D(400), "orders": D(4)},
        given={"profit_per_order": D(20)},
    )
    assert got == D("0.2")
    assert (
        raw_value("profit_rate_order_value", {}, given={"profit_per_order": None, "aov": D(100)})
        is None
    )
    assert (
        raw_value("profit_rate_order_value", {}, given={"profit_per_order": D(20), "aov": D(0)})
        is None
    )


def test_voucher_cost_pct_is_over_the_measured_orders_gmv_not_net_revenue() -> None:
    comps = {"voucher_cost": D(5_000), "voucher_gmv": D(100_000), "net_revenue": D(50_000)}
    assert raw_value("voucher_cost_pct", comps) == D("0.05")
    assert raw_value("voucher_cost_pct", {"voucher_cost": None, "voucher_gmv": D(1)}) is None
    assert raw_value("voucher_cost_pct", {"voucher_cost": D(1), "voucher_gmv": D(0)}) is None


@pytest.mark.parametrize(
    ("orders", "expected"),
    [(D(4), D(25_000)), (D(0), None), (D(-1), None), (None, None)],
)
def test_cpa_is_spend_over_own_orders_and_none_without_any(
    orders: D | None, expected: D | None
) -> None:
    assert raw_value("cpa", {"ads_spend": D(100_000), "ads_orders": orders}) == expected


@pytest.mark.parametrize(
    ("rate", "expected"),
    [(D("0.2"), D(50_000)), (D(0), None), (None, None)],
)
def test_break_even_basket_is_cost_per_order_over_the_profit_rate(
    rate: D | None, expected: D | None
) -> None:
    got = raw_value(
        "break_even_added_basket",
        {},
        given={"voucher_cost_per_order": D(10_000), "profit_rate_order_value": rate},
    )
    assert got == expected


def test_voucher_cost_per_order_feeds_the_basket_from_components() -> None:
    comps = {"voucher_cost": D(30_000), "voucher_orders": D(3)}
    assert raw_value("voucher_cost_per_order", comps) == D(10_000)
    got = raw_value("break_even_added_basket", comps, given={"profit_rate_order_value": D("0.25")})
    assert got == D(40_000)
