"""R3-registry-absorbs (rest, W4): the hand ratios now read the registry, and every caller keeps
the output it gave on a zero, negative or missing denominator (G-NOBLOCK).

``ratio_value`` gives ``None`` on a 0 or ``None`` denominator and divides a negative one, and it
refuses an ``int`` part; each test below drives the real producer of one file group through those
edges and pins the value the hand formula gave before.
"""

from __future__ import annotations

from dataclasses import replace
from datetime import date
from decimal import Decimal as D
from typing import Any

from juli_backend.core.windows import Window
from juli_backend.services.shopee_analytics.funnel import FunnelNumbers
from juli_backend.services.shopee_analytics.metrics import ShopMetrics


def _totals(**over: Any) -> ShopMetrics:
    base = ShopMetrics(
        window=Window(date(2026, 12, 1), date(2026, 12, 30)),
        gmv=D("1000"),
        orders=3,
        gmv_basis="shop_totals",
        views=700,
        clicks=70,
        ad_spend=None,
        ads_roas_placed=None,
        profit=None,
        profit_is_partial=False,
        margin_pct=None,
        aov_seller_centre=None,
        line_gmv=D("0"),
        line_orders=0,
        gmv_scale=None,
    )
    return replace(base, **over)


# -- analytics --------------------------------------------------------------------------------


def test_analytics_funnel_rates_stay_none_on_a_zero_negative_or_missing_denominator() -> None:
    assert FunnelNumbers(D(0), D(5), D(1), "b").ctr is None
    assert FunnelNumbers(D(-1), D(5), D(1), "b").ctr is None
    assert FunnelNumbers(None, D(5), D(1), "b").ctr is None
    assert FunnelNumbers(D(10), D(0), D(1), "b").ctor is None
    assert FunnelNumbers(D(10), D(-2), D(1), "b").ctor is None
    assert FunnelNumbers(D(10), D(5), None, "b").ctor is None
    n = FunnelNumbers(D(30), D(7), D(2), "b")
    assert n.ctr == D(7) / D(30)
    assert n.ctor == D(2) / D(7)


def test_analytics_window_totals_read_int_counts_and_keep_none_without_a_denominator() -> None:
    t = _totals()
    # int đơn / lượt xem / lượt nhấp: the registry takes Decimals, the value is the hand one
    assert t.aov == D("1000") / D(3)
    assert t.ctr == D(70) / D(700)
    assert t.ctor == D(3) / D(70)
    assert _totals(orders=0).aov is None
    assert _totals(orders=None).aov is None
    assert _totals(gmv=None).aov is None
    assert _totals(views=0).ctr is None
    assert _totals(clicks=0).ctor is None
    assert _totals(clicks=None).ctr is None
