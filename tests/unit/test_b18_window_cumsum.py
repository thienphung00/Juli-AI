"""ETL-B18 (B18-2, A4): a stored window is the sum of its gold days, through cumulative sums.

``window_sum.windows_for_end_days`` computes window(end, n) = cum(end) - cum(end - n) (design
note §11c). It must equal ``sum_days`` over the same days on every end day, for 7 / 30 / 90, on
the edge cases the 2026-12-25 shape probes of ``shop_metrics_daily`` / ``product_metrics_daily``
report: days without order data (shop đơn NULL), product days without traffic (views NULL), gaps
inside a shop's history, partial days, and windows whose only days have unknown costs (profit
NULL). Synthetic figures only.
"""

from __future__ import annotations

from datetime import date, timedelta
from decimal import Decimal as D

import pytest

from juli_backend.services.metrics.window_sum import (
    DAY_COMPONENTS,
    WINDOW_FIELDS,
    days_with_data,
    sum_days,
    windows_for_end_days,
)

START = date(2026, 1, 1)


def _day(i: int) -> dict[str, D | None]:
    """A deterministic synthetic day: every 5th has no order data, every 3rd no traffic, every
    4th unknown costs (profit NULL, no known revenue), some ads-only days (đơn 0)."""
    out: dict[str, D | None] = dict.fromkeys(WINDOW_FIELDS, None)
    if i % 5 == 0:
        out.update(views=D(100 + i))  # traffic on a day without order data: not in the window
        return out
    orders = 0 if i % 7 == 0 else 1 + i % 4
    out.update(
        orders=D(orders),
        gmv=D(orders * 100_000),
        ads_spend=D(5_000 + i) if i % 2 else None,
        ads_gmv=D(20_000) if i % 2 else None,
        views=None if i % 3 == 0 else D(1_000 + i),
        clicks=None if i % 3 == 0 else D(100 + i),
    )
    if i % 4:
        out.update(
            net_revenue_known=D(orders * 90_000),
            buyer_paid_known=D(orders * 90_000),
            cogs=D(orders * 40_000),
            fees=D(orders * 9_000),
            shipping_net=D(1_000),
            packaging=D(0),
            offer_promo=D(2_000),
            offer_voucher=D(0),
            offer_combo=D(0),
            affiliate_commission=D(500),
            profit=D(orders * 30_000),
            known_cost_gmv=D(orders * 95_000),
        )
    else:
        out.update(profit=None, net_revenue_known=D(0))
    return out


def _history(skip: set[int]) -> dict[date, dict[str, D | None]]:
    """200 days with a gap (no stored day at all) for the indexes in ``skip``."""
    return {START + timedelta(days=i): _day(i) for i in range(200) if i not in skip}


GAP = set(range(40, 61))  # three weeks with no gold row (the probe's mid-history gaps)


@pytest.mark.parametrize("n", [7, 30, 90])
def test_every_window_equals_sum_days_over_its_days(n):
    days = _history(GAP)
    ends = [START + timedelta(days=i) for i in range(200)]
    got = windows_for_end_days(days, n, ends)
    for end in ends:
        span = [days[d] for k in range(n) if (d := end - timedelta(days=k)) in days]
        want = sum_days(span)
        row = got[end]
        for comp in DAY_COMPONENTS:
            assert row[comp] == want[comp], (n, end, comp)
        assert row["days_with_data"] == days_with_data(span)


@pytest.mark.parametrize("n", [7, 30, 90])
def test_the_extra_fields_follow_the_same_rule(n):
    """views / clicks / ads GMV: the sum of the days WITH order data that state them."""
    days = _history(GAP)
    ends = [START + timedelta(days=i) for i in range(0, 200, 11)]
    got = windows_for_end_days(days, n, ends)
    for end in ends:
        span = [
            days[d]
            for k in range(n)
            if (d := end - timedelta(days=k)) in days and days[d]["orders"] is not None
        ]
        for field in ("views", "clicks", "ads_gmv"):
            stated = [v for r in span if (v := r[field]) is not None]
            assert got[end][field] == (sum(stated, D(0)) if stated else None), (end, field)


def test_a_window_inside_a_gap_is_unknown_never_zero():
    days = _history(GAP)
    end = START + timedelta(days=60)  # the 7 days before are all in the gap
    row = windows_for_end_days(days, 7, [end])[end]
    assert row["days_with_data"] == 0
    assert all(row[f] is None for f in WINDOW_FIELDS)


def test_profit_is_unknown_when_no_day_of_the_window_has_a_known_cost_order():
    days = {START + timedelta(days=i): _day(4 * i + 4) for i in range(3)}  # unknown-cost days
    end = START + timedelta(days=2)
    row = windows_for_end_days(days, 7, [end])[end]
    assert row["orders"] is not None and row["profit"] is None


def test_no_end_days_gives_nothing():
    assert windows_for_end_days(_history(set()), 7, []) == {}
