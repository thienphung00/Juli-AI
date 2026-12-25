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
from types import SimpleNamespace
from typing import Any

import pytest

from juli_backend.core.windows import Window
from juli_backend.domains.market_forecast.services.forecast import triggers
from juli_backend.services.action_cards import group_design
from juli_backend.services.content_cards.measurement import live_totals
from juli_backend.services.metrics.compute import RatioInvariantError, required_ratio
from juli_backend.services.shopee_analytics.forecast_base import OwnConversion
from juli_backend.services.shopee_analytics.funnel import FunnelNumbers
from juli_backend.services.shopee_analytics.metrics import WindowTotals
from juli_backend.services.shopee_builder.engine.contract import FunnelBase, Scenario, SourceFunnel
from juli_backend.services.shopee_builder.engine_families import ads_edit, common, integrate
from juli_backend.services.shopee_builder.engine_families.ads_edit import _Flow
from juli_backend.services.shopee_builder.engine_families.facts import OwnProduct
from juli_backend.services.shopee_builder.engine_families.measure import own_rates
from juli_backend.services.shopee_builder.traffic import Traffic
from juli_backend.services.shopee_profit.flows import FlowMetrics
from juli_backend.services.shopee_profit.sources import CellStats
from juli_backend.services.shopee_recommendations import cards, plan_aggregate, result_store
from juli_backend.services.shopee_recommendations import forecast as reco_forecast


def _totals(**over: Any) -> WindowTotals:
    base = WindowTotals(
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


# -- builder ----------------------------------------------------------------------------------


def _base(orders: str, gmv: str, *, aov_rate: D | None) -> FunnelBase:
    src = SourceFunnel("video", D(100), D(10), D(orders), D(gmv), None)
    return FunnelBase(
        shop_id="s",
        scope="shop",
        item_ids=(),
        window_start=date(2026, 12, 1),
        window_end=date(2026, 12, 30),
        sources=(src,),
        contribution_rate=None,
        aov_rate=aov_rate,
    )


def test_builder_base_aov_falls_back_to_the_adaptive_rate_without_an_order() -> None:
    assert integrate.base_aov(_base("4", "1000", aov_rate=D(7))) == D(1000) / D(4)
    assert integrate.base_aov(_base("0", "1000", aov_rate=D(7))) == D(7)
    assert integrate.base_aov(_base("0", "1000", aov_rate=None)) is None


def test_builder_source_and_traffic_rates_stay_none_on_a_zero_or_negative_denominator() -> None:
    f = SourceFunnel("video", D(0), D(0), D(3), D(300), None)
    assert (f.ctr, f.ctor) == (None, None)
    assert SourceFunnel("video", D(-5), D(-1), D(0), D(0), None).ctr is None
    assert SourceFunnel("video", D(10), D(2), D(0), D(0), None).aov is None
    assert Traffic(orders=1, clicks=0, views=0, window_days=30).ctor is None
    assert Traffic(orders=1, clicks=0, views=0, window_days=30).ctr is None
    assert Traffic(orders=1, clicks=4, views=8, window_days=30).ctor == 0.25


def test_required_ratio_names_the_broken_invariant_instead_of_a_zero() -> None:
    assert required_ratio("ctor", "x", orders=D(1), clicks=D(4)) == D("0.25")
    with pytest.raises(RatioInvariantError, match="ctor is unknown although the guard said so"):
        required_ratio("ctor", "the guard said so", orders=D(1), clicks=D(0))
    assert required_ratio("aov", "x", gmv=D(1000), orders=D(4)) == D(250)


def _own(orders: str, clicks: str, gmv: str) -> OwnProduct:
    return OwnProduct(OwnConversion(30, 30, D(orders), D(clicks), D(gmv)), D("0.1"))


def test_builder_own_rates_guard_keeps_the_required_ratio_reachable_only_with_clicks() -> None:
    # real inputs that would divide by 0 stop at _own_gap with a note, never at the raise
    assert own_rates(["a"], {"a": _own("0", "0", "0")}) == common.NOTE_ADS_FEW_ORDERS
    assert own_rates(["a"], {"a": _own("40", "0", "4000")}) == common.NOTE_ADS_CONVERSION_OVER
    rates = own_rates(["a"], {"a": _own("40", "100", "4000")})
    assert not isinstance(rates, str)
    assert (rates.ctor, rates.aov) == (D(40) / D(100), D(4000) / D(40))


def test_builder_ads_change_without_clicks_or_orders_never_reaches_the_required_ratio() -> None:
    flat = ads_edit._traffic(_Flow(D(1), D(100), D(0), D(0), D(0), D(0)), None, D(1))
    assert (flat.ctr, flat.ctor, flat.aov) == (D(1), D(1), D(1))
    moved = ads_edit._traffic(_Flow(D(1), D(100), D(10), D(2), D(500), D(500)), None, D(1))
    assert moved.ctor == D(2) / D(10)


# -- recommendations --------------------------------------------------------------------------


def _shop_env(gmv: int, orders: int) -> SimpleNamespace:
    profit = SimpleNamespace(margin_rate=None, buyer_paid_covered=D(0))
    return SimpleNamespace(
        shop_gmv_30d=D(gmv), shop_orders_30d=orders, view=SimpleNamespace(profit=profit)
    )


def _money(d_gmv: float, d_orders: float) -> dict[str, Any]:
    q = {"dgmv": d_gmv, "dorders": d_orders, "dprofit": 0.0}
    return {"total": {"p25": q}, "certain": {"dprofit": 0.0}}


def test_reco_shop_delta_aov_keeps_its_zero_when_the_orders_go_to_zero_or_below() -> None:
    assert cards.shop_deltas(_shop_env(1000, 4), _money(-1000.0, -4.0))["aov"] == 0.0
    assert cards.shop_deltas(_shop_env(1000, 4), _money(-1000.0, -6.0))["aov"] == 0.0
    assert cards.shop_deltas(_shop_env(0, 0), _money(500.0, 2.0))["aov"] == 0.0
    moved = cards.shop_deltas(_shop_env(1000, 4), _money(500.0, 1.0))["aov"]
    assert moved == pytest.approx(1500 / 5 - 1000 / 4, abs=1e-9)


def test_reco_after_and_stored_columns_stay_none_without_orders_clicks_or_views() -> None:
    after = plan_aggregate._after(
        {"orders_30d": 0.0, "gmv_30d": 10.0, "margin_pct": None},
        {"orders": 0.0, "gmv": 0.0, "bien": None},
    )
    assert after["aov"] is None
    after = plan_aggregate._after(
        {"orders_30d": 2.0, "gmv_30d": None, "margin_pct": None},
        {"orders": 1.0, "gmv": 0.0, "bien": None},
    )
    assert after["aov"] is None
    col = {"views": 0, "clicks": 0, "orders": 0, "gmv": 100}
    assert [result_store._metric_of(col, m) for m in ("ctr", "ctor", "aov")] == [None] * 3
    col = {"views": 50, "clicks": 5, "orders": 2, "gmv": 100}
    assert result_store._metric_of(col, "ctr") == D(5) / D(50)
    assert result_store._metric_of(col, "aov") == D(50)


def test_reco_forecast_aov_is_none_without_an_order() -> None:
    s = Scenario(views=None, clicks=None, orders=D(0), gmv=D(100), profit=None, offer_cost=D(0))
    assert reco_forecast._aov(s) is None
    assert reco_forecast._aov(replace(s, orders=D(4))) == D(25)


# -- profit -----------------------------------------------------------------------------------


def test_profit_flow_and_cell_rates_stay_none_on_a_zero_or_missing_denominator() -> None:
    f = FlowMetrics("k", "l", views=0, clicks=0, orders=2, gmv=D(100))
    assert (f.ctr, f.ctor) == (None, None)
    assert FlowMetrics("k", "l", views=None, clicks=3, orders=2, gmv=D(100)).ctr is None
    f = FlowMetrics("k", "l", views=40, clicks=8, orders=2, gmv=D(100))
    assert (f.ctr, f.ctor) == (D(8) / D(40), D(2) / D(8))
    assert CellStats(orders=0, gmv=D(100)).aov is None
    assert CellStats(orders=4, gmv=D(100)).aov == D(25)


# -- cards ------------------------------------------------------------------------------------


def test_cards_live_ctor_is_none_without_clicks_and_the_variance_guard_holds() -> None:
    assert live_totals({"sessions": [{"clicks": 0, "orders": 2}]}) == (0, 2, None)
    assert live_totals({"sessions": [{"clicks": 8, "orders": 2}]}) == (8, 2, 0.25)
    # the required CTOR is reached only past the clicks > 0 guard: real zero inputs return None
    assert group_design._per_unit_variance("ctor", {"impressions": 100, "clicks": 0}) is None
    unit, var = group_design._per_unit_variance(
        "ctor", {"impressions": 1000, "clicks": 50, "orders": 5}
    )
    assert var == pytest.approx((1 - 0.1) / 0.1 / (50 / 1000), rel=1e-12)


# -- forecast ---------------------------------------------------------------------------------


def test_forecast_window_rates_stay_none_on_a_zero_denominator() -> None:
    w = triggers._Window(days=7, present=7, views=0.0, clicks=0.0, orders=0.0, gmv=10.0,
                         gmv_daily=())  # fmt: skip
    assert [w.value(m) for m in ("ctr", "ctor", "aov")] == [None, None, None]
    w = replace(w, views=100.0, clicks=10.0, orders=4.0, gmv=1000.0)
    assert [w.value(m) for m in ("ctr", "ctor", "aov")] == [0.1, 0.4, 250.0]
