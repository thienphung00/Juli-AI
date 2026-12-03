"""Slice 2 (pipeline order): ratios a card / tool / Excel shows equal the registry's evaluate()
on the same fixture window."""

from __future__ import annotations

from datetime import date
from decimal import Decimal

from juli_backend.services.exports import tong_quan_xlsx as tq
from juli_backend.services.metrics.compute import evaluate
from juli_backend.services.shopee_profit import registry_ratios as rr
from juli_backend.services.shopee_profit.flows import FlowAds, FlowMetrics
from juli_backend.services.shopee_profit.shop_profit import ProductProfit

D = Decimal
GMV, ORDERS = D(10_000_000), D(40)
NET, COGS, FEES = D(9_000_000), D(4_000_000), D(900_000)
COMPONENTS = {
    "net_revenue_known": NET,
    "cogs": COGS,
    "packaging": D(0),
    "fees": FEES,
    "shipping_net": D(100_000),
    "ads_spend": D(500_000),
    "affiliate_commission": D(200_000),
    "other_marketing": D(0),
    "gmv": GMV,
    "orders": ORDERS,
}
CONTRIBUTION = NET - COGS - FEES - D(100_000)  # 4_000_000
PROFIT = CONTRIBUTION - D(500_000) - D(200_000)


def _pp(**kw) -> ProductProfit:
    base = dict(
        product_id="p", orders=40, gmv=GMV, buyer_paid=NET, buyer_paid_covered=NET,
        gmv_covered=GMV, contribution=CONTRIBUTION - D(200_000), ad_spend=D(500_000),
        profit=PROFIT, line_ads_display=D(0), affiliate_commission=D(200_000),
    )  # fmt: skip
    base.update(kw)
    return ProductProfit(**base)


def test_break_even_roas_is_registry_roas_break_even():
    pp = _pp()
    reg = evaluate("roas_break_even", COMPONENTS)
    assert reg.value is not None
    assert pp.break_even_roas is not None
    assert abs(pp.break_even_roas - reg.value) < D("0.1")  # registry rounds to 0.1
    assert rr.break_even_roas(NET, CONTRIBUTION) == NET / CONTRIBUTION


def test_break_even_roas_none_without_contribution():
    assert rr.break_even_roas(NET, D(0)) is None
    assert rr.break_even_roas(NET, None) is None


def test_product_margin_is_registry_margin():
    pp = _pp()
    reg = evaluate("margin", COMPONENTS, params=None)
    assert pp.margin_rate is not None and reg.value is not None
    assert abs(pp.margin_rate * 100 - reg.value) < D("0.1")


def test_flow_aov_and_roas_are_registry():
    fm = FlowMetrics("k", "l", None, None, 40, GMV, FlowAds(D(500_000), D(2_000_000), 5))
    assert fm.aov == evaluate("aov", COMPONENTS).value
    assert fm.ads is not None and fm.ads.roas == D(4)


def test_excel_goal_margin_uses_actual_margin_basis():
    now = tq.Figures(gmv=float(GMV), net_revenue_known=float(NET), profit=float(PROFIT))
    data = tq.TongQuanData(
        shop_name="x", start=date(2026, 11, 1), end=date(2026, 11, 30),
        prev_start=date(2026, 10, 1), prev_end=date(2026, 10, 31), now=now, prev=tq.Figures(),
        goal_gmv=float(GMV) * 2, goal_profit=float(PROFIT) * 2,
    )  # fmt: skip
    goal = tq._goal_margin(data)
    actual = tq._overview_values(now)["margin"]
    assert goal is not None and actual is not None
    # goal profit and goal GMV both doubled: on one net-revenue basis the margin is unchanged
    assert abs(goal - actual) < 1e-9
    reg = evaluate("margin", COMPONENTS, params=None).value
    assert reg is not None and abs(actual * 100 - float(reg)) < 0.1
