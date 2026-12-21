"""R3 (D468b, D482 pt 3): a window value is the sum of its gold days, by one library function.

The pure half pins ``services/metrics/window_sum`` on the edge cases the prod shape probe of
``shop_metrics_daily`` reports (2026-12-21): days without order data (NULL GMV / đơn, 35 %),
days whose profit is NULL (68 %), ads-only days stored as ``-spend``, partial days (not complete),
and component columns no writer fills (``other_marketing`` 100 % NULL). Invented figures only.
"""

from __future__ import annotations

from decimal import Decimal as D

import pytest

from juli_backend.services.metrics.window_sum import (
    DAY_COMPONENTS,
    METRIC_WINDOW_DAYS,
    days_with_data,
    sum_days,
    window_value,
)


def _day(**values: D | int | None) -> dict[str, D | None]:
    base: dict[str, D | None] = dict.fromkeys(DAY_COMPONENTS, D(0))
    base.update({k: None if v is None else D(v) for k, v in values.items()})
    return base


#: a costed day, an ads-only day (no order, stored -spend), a day without order data (NULL), a
#: day with orders whose costs are all unknown (profit NULL, no known revenue)
COSTED = _day(
    gmv=1_000_000, orders=5, ads_spend=50_000, profit=200_000, net_revenue_known=900_000,
    buyer_paid_known=900_000, cogs=400_000, fees=100_000, shipping_net=50_000,
    affiliate_commission=20_000, offer_promo=30_000, known_cost_gmv=950_000, other_marketing=None,
)  # fmt: skip
ADS_ONLY = _day(gmv=0, orders=0, ads_spend=80_000, profit=-80_000, other_marketing=None)
NO_DATA = _day(gmv=None, orders=None, ads_spend=None, profit=None, net_revenue_known=None)
UNKNOWN_COSTS = _day(gmv=300_000, orders=2, ads_spend=10_000, profit=None, other_marketing=None)


class TestSumDays:
    def test_each_component_is_the_sum_of_the_days_that_state_it(self) -> None:
        w = sum_days([COSTED, ADS_ONLY, UNKNOWN_COSTS])
        assert w["gmv"] == D(1_300_000)
        assert w["orders"] == D(7)
        assert w["ads_spend"] == D(140_000)
        assert w["cogs"] == D(400_000)
        assert w["known_cost_gmv"] == D(950_000)

    def test_the_ads_only_day_is_in_the_window_profit(self) -> None:
        assert sum_days([COSTED, ADS_ONLY])["profit"] == D(120_000)

    def test_a_day_without_order_data_is_no_day_of_the_window(self) -> None:
        assert sum_days([COSTED, NO_DATA]) == sum_days([COSTED])
        assert days_with_data([COSTED, NO_DATA, ADS_ONLY]) == 2

    def test_a_day_with_unknown_costs_adds_nothing_to_profit(self) -> None:
        assert sum_days([COSTED, UNKNOWN_COSTS])["profit"] == D(200_000)

    def test_a_component_no_day_states_is_unknown_never_zero(self) -> None:
        assert sum_days([COSTED, ADS_ONLY])["other_marketing"] is None
        assert sum_days([NO_DATA])["gmv"] is None

    def test_profit_is_unknown_when_no_day_has_a_known_cost_order(self) -> None:
        assert sum_days([ADS_ONLY, UNKNOWN_COSTS])["profit"] is None


class TestWindowRates:
    def test_margins_are_computed_from_the_summed_components(self) -> None:
        a = _day(orders=1, net_revenue_known=100, cogs=50, profit=40)
        b = _day(orders=1, net_revenue_known=300, cogs=60, profit=30)
        w = sum_days([a, b])
        # (40 + 30) / (100 + 300), never the mean of 40 % and 10 %
        assert window_value("margin", w, profit=w["profit"]) == D("0.175")
        assert window_value("margin_gross", w) == D(290) / D(400)

    def test_aov_is_summed_gmv_over_summed_orders(self) -> None:
        w = sum_days([_day(gmv=100, orders=1), _day(gmv=500, orders=4)])
        assert window_value("aov", w) == D(120)

    def test_a_rate_over_an_unknown_part_is_unknown(self) -> None:
        assert window_value("aov", sum_days([NO_DATA])) is None


def test_metric_windows_are_the_screens_seven_thirty_ninety_days() -> None:
    assert dict(METRIC_WINDOW_DAYS) == {"7d": 7, "30d": 30, "90d": 90}


@pytest.mark.parametrize("comp", ["gmv", "net_revenue_known", "cogs", "fees", "ads_spend"])
def test_every_additive_component_is_summed(comp: str) -> None:
    assert comp in DAY_COMPONENTS
