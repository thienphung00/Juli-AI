"""b1202-ads (owner 02/12): the shop profit charges ALL the real ad spend of the window -- every
day with spend counts, with or without orders, known costs or not (cancelled, in transit, no
order, orders without costs, a day the order data never reached). One place decides it
(:func:`shop_profit.known_cost_profit`); the stored days add up to it. Made-up numbers only."""

from __future__ import annotations

import io
from dataclasses import replace
from datetime import date
from decimal import Decimal
from types import SimpleNamespace

import openpyxl

from juli_backend.services.exports import tong_quan_xlsx as tq
from juli_backend.services.shopee_analytics import materialize
from juli_backend.services.shopee_profit.order_profit import (
    OrderLine,
    OrderStatus,
    ProfitBreakdown,
)
from juli_backend.services.shopee_profit.shop_profit import (
    AdCampaign,
    known_cost_profit,
    shop_profit,
)

ZERO = Decimal(0)


def _pair(order, value, day, contribution=None, status=OrderStatus.DELIVERED, product="A"):
    v = Decimal(value)
    ln = OrderLine(
        order_id=order,
        sku=f"S-{product}",
        product_id=product,
        order_date=date(2026, 11, day),
        qty=1,
        original_price=v,
        deal_price=v,
        status=status,
    )
    known = contribution is not None
    c = Decimal(contribution) if known else None
    pb = ProfitBreakdown(
        list_value=v,
        promo_discount=ZERO,
        voucher=ZERO,
        bundle=ZERO,
        buyer_paid=v,
        fees=(),
        fees_total=ZERO,
        fee_source="formula",
        cogs=v - c if known else None,
        packaging=ZERO,
        ads=ZERO,
        commission=ZERO,
        contribution=c,
        profit=c,
        margin_rate=None,
        missing=() if known else ("cogs",),
    )
    if not status.carries_profit:
        pb = replace(pb, status=status, excluded_reason="no_fee_no_profit", missing=())
    return ln, pb


#: day 4 known, day 5 known + in transit, day 6 cancelled only, day 7 no order,
#: day 8 orders without costs, day 9 in transit only, day 10 outside the order data
PAIRS = [
    _pair("o1", 100_000, 4, 40_000),
    _pair("o2", 200_000, 5, 50_000),
    _pair("o3", 200_000, 5, status=OrderStatus.IN_TRANSIT),
    _pair("o4", 80_000, 6, status=OrderStatus.CANCELLED),
    _pair("o5", 90_000, 8),
    _pair("o6", 70_000, 9, status=OrderStatus.IN_TRANSIT),
]
DAILY = {date(2026, 11, d): Decimal(s) for d, s in zip(range(4, 11), (5, 8, 3, 2, 4, 6, 1))}
DAILY = {d: s * 1_000 for d, s in DAILY.items()}  # 29,000 in all
COVERED = {date(2026, 11, d) for d in range(4, 10)}


def _fig(pairs=PAIRS, daily=DAILY, product_spend=None, other=ZERO):
    spend = sum(daily.values(), ZERO)  # the report total: product spend included
    sp = shop_profit(
        pairs,
        campaigns=[AdCampaign("c", spend)],
        product_ad_spend=product_spend or {},
        other_marketing_costs=other,
    )
    return known_cost_profit(sp, pairs, Decimal(360_000), daily, COVERED)


def test_the_profit_charges_every_day_of_spend():
    fig = _fig()
    assert fig.ads_total == Decimal(29_000)
    assert fig.ads_charged == Decimal(29_000)
    assert fig.profit == Decimal(90_000 - 29_000)


def test_the_bridge_adds_up_with_product_spend_and_other_marketing():
    fig = _fig(product_spend={"A": Decimal(20_000)}, other=Decimal(6_000))
    assert fig.ads_charged == Decimal(29_000)
    # product ads 20,000 in the product line, the 9,000 not tied to a product its own line
    assert fig.product_profit == Decimal(90_000 - 20_000)
    assert fig.ads_unattributed_charged == Decimal(9_000)
    assert (
        fig.product_profit
        - fig.ads_unattributed_charged
        - fig.ads_no_order_days
        - fig.other_marketing_charged
        == fig.profit
    )


def test_without_daily_spend_the_whole_report_spend_is_charged():
    sp = shop_profit(
        PAIRS, campaigns=[AdCampaign("c", Decimal(29_000))], product_ad_spend={"A": Decimal(20_000)}
    )
    fig = known_cost_profit(sp, PAIRS, Decimal(360_000))
    assert fig.ads_basis == "window"
    assert fig.ads_charged == Decimal(29_000) == fig.ads_total
    assert fig.profit == Decimal(90_000 - 29_000)


def _day_view(day, pairs, spent):
    return SimpleNamespace(
        pairs=pairs,
        data=SimpleNamespace(
            ads_daily=SimpleNamespace(spend_by_day={day: spent}),
            totals=SimpleNamespace(basis="daily"),
        ),
    )


def test_the_stored_days_add_up_to_the_window_profit():
    total = ZERO
    for day, spent in DAILY.items():
        pairs = [(ln, pb) for ln, pb in PAIRS if ln.order_date == day]
        fig = _fig(pairs, {day: spent})
        stored = fig.profit
        if stored is None:
            stored = materialize._no_order_day_profit(_day_view(day, pairs, spent), day)
        assert stored is not None, day
        total += stored
    assert total == _fig().profit


def test_the_stored_day_of_in_transit_or_unknown_orders_is_minus_its_ads():
    day = date(2026, 11, 9)
    moving = [_pair("o6", 70_000, 9, status=OrderStatus.IN_TRANSIT)]
    unknown = [_pair("o5", 90_000, 9)]
    assert materialize._no_order_day_profit(_day_view(day, moving, Decimal(6_000)), day) == -6_000
    assert materialize._no_order_day_profit(_day_view(day, unknown, Decimal(6_000)), day) == -6_000


def test_the_rows_version_is_bumped_so_stored_profit_rebuilds():
    assert (
        materialize.ROWS_VERSION == 24
    )  # D747 gate line figures (§6.7: 23, ETL-B8: 22, G3: 21, D490: 20)
    assert materialize._is_outdated({materialize.ROWS_VERSION_KEY: 20}, "none")
    assert materialize._is_outdated({materialize.ROWS_VERSION_KEY: 21}, "none")  # ETL-B8, D663
    assert materialize._is_outdated({materialize.ROWS_VERSION_KEY: 22}, "none")  # §6.7 channels
    assert materialize._is_outdated({materialize.ROWS_VERSION_KEY: 23}, "none")  # D747 gate keys
    assert not materialize._is_outdated({materialize.ROWS_VERSION_KEY: 24}, "none")


# ----------------------------------------------------------------------------- the workbook


def _book(profit=61_000.0, skus=None):
    fig = tq.Figures(
        gmv=400_000.0, orders=6, profit=profit, ads_cost=29_000.0, aff_cost=0.0,
        offer_cost=10_000.0, net_revenue_known=300_000.0, cost_total=239_000.0,
    )  # fmt: skip
    data = tq.TongQuanData(
        shop_name="s", start=date(2026, 11, 4), end=date(2026, 11, 10),
        prev_start=date(2026, 10, 28), prev_end=date(2026, 11, 3),
        now=fig, prev=fig, skus=skus or [],
    )  # fmt: skip
    return openpyxl.load_workbook(io.BytesIO(tq.build_bytes(data)), data_only=True)


def test_the_overview_reconciles_revenue_offers_and_total_cost_to_the_profit():
    wb = _book()
    ws = wb[tq.SHEET_OVERVIEW]
    r = tq.OV["reconcile"]
    assert r == tq.OV["cost_total"] + 1
    assert ws.cell(r, 1).value == tq.RECONCILE_LABEL
    # ETL-G1 gap 1: Tổng chi phí holds no Ưu đãi (already out of doanh thu thực), so
    # 300,000 - 239,000 = 61,000 = the profit; Ưu đãi is not added back
    assert ws.cell(r, 2).value == ws.cell(tq.OV["profit"], 2).value == 61_000
    assert ws.cell(r, 4).value == 61_000
    assert ws.cell(tq.OV["cost_total"], 2).value == 239_000
    assert abs(ws.cell(tq.OV["roi"], 2).value - 61_000 / 239_000) < 1e-9


def test_theo_sku_total_profit_is_the_shop_profit_through_one_rest_row():
    wb = _book(
        skus=[
            tq.SkuRow("S-A", None, "A", units=2, revenue=250_000.0, profit=70_000.0),
            tq.SkuRow("S-B", None, "B", units=1, revenue=150_000.0, profit=20_000.0),
        ]
    )
    ws = wb[tq.SHEET_SKU]
    rows = {ws.cell(r, 1).value: r for r in range(1, ws.max_row + 1) if ws.cell(r, 1).value}
    assert ws.cell(rows[tq.SKU_PROFIT_REST_LABEL], 6).value == 61_000 - 90_000
    assert ws.cell(rows["Tổng"], 6).value == 61_000
