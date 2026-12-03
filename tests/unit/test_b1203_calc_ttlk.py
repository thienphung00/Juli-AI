"""b1203-calc: TTLK GMV / đơn are Shopee's traffic report everywhere (screen Kênh table, product
rows, workbook), commission and profit stay line based; the Theo tháng rows plus the "Chưa chia
theo ngày" row add up to the period's profit and Chi phí marketing. Synthetic figures only."""

from __future__ import annotations

from dataclasses import replace
from datetime import date
from decimal import Decimal as D
from types import SimpleNamespace as NS

import pytest

from juli_backend.services.exports import collect
from juli_backend.services.exports import report_sheets as rs
from juli_backend.services.exports import tong_quan_xlsx as tq
from juli_backend.services.exports.collect import collect_tong_quan
from juli_backend.services.shopee_analytics import channel_split
from juli_backend.services.shopee_analytics.channel_split import (
    SPLIT_CHANNELS,
    UNKNOWN_WITHOUT_AD_SALES,
    profit_split,
)
from juli_backend.services.shopee_profit.shop_profit import AdsFigures
from tests.support.shopee_reco import AS_OF, seed_reco_shop
from tests.unit.test_p_split_reconcile import _pairs, _totals, _view
from tests.unit.test_shopee_reco_plan import _USER_IDS, NOW

# -- defect 1: the TTLK basis -----------------------------------------------------------------


def test_the_split_cells_are_the_traffic_report_and_profit_stays_line_based():
    pairs = _pairs()
    gmv, orders = _totals(pairs)
    view = _view(pairs, {"P1": AdsFigures(D(10000), D(300000), D(250000))})
    lines = profit_split(view, kpi_gmv=gmv, kpi_orders=orders)
    # a traffic report whose affiliate figure differs from the flagged order lines
    streams = {
        "organic": (D(900000), D(5)),
        "ads": (D(300000), D(2)),
        "affiliate": (D(40000), D(1)),
    }
    shown = profit_split(view, kpi_gmv=gmv, kpi_orders=orders, streams=streams)
    assert lines["rows"]["affiliate"]["gmv"] != 40000  # the line basis differs
    for ch, (g, o) in streams.items():
        assert shown["rows"][ch]["gmv"] == g and shown["rows"][ch]["orders"] == o
    for ch in SPLIT_CHANNELS:  # commission and profit: untouched
        for col in ("cost_affiliate", "cost_ads", "contribution", "profit", "net_revenue"):
            assert shown["rows"][ch][col] == lines["rows"][ch][col]
    assert shown["total"] == lines["total"]
    assert shown["unattributed"] == lines["unattributed"]


def test_a_channel_without_a_report_figure_is_a_dash_not_the_order_lines():
    pairs = _pairs()
    gmv, orders = _totals(pairs)
    shown = profit_split(
        _view(pairs), kpi_gmv=gmv, kpi_orders=orders,
        streams={"organic": (D(1), D(1)), "ads": (D(0), D(0)), "affiliate": (None, None)},
    )  # fmt: skip
    assert (
        shown["rows"]["affiliate"]["gmv"] is None and shown["rows"]["affiliate"]["orders"] is None
    )
    assert shown["rows"]["affiliate"]["cost_affiliate"] > 0  # commission is the lines'


def test_unknown_ad_sales_blank_the_profit_cells_not_the_traffic_figures():
    assert "gmv" not in UNKNOWN_WITHOUT_AD_SALES and "orders" not in UNKNOWN_WITHOUT_AD_SALES
    pairs = _pairs()
    gmv, orders = _totals(pairs)
    view = _view(pairs)
    view.profit.products["P1"] = replace(view.profit.products["P1"], ad_spend=D(5000))  # no sales
    shown = profit_split(
        view, kpi_gmv=gmv, kpi_orders=orders,
        streams={"organic": (D(7), D(1)), "ads": (D(3), D(1)), "affiliate": (D(2), D(1))},
    )  # fmt: skip
    for ch in ("organic", "ads"):
        assert shown["rows"][ch]["gmv"] is not None and shown["rows"][ch]["profit"] is None


async def test_screen_stream_cards_and_workbook_show_the_same_ttlk(session):
    seeded = await seed_reco_shop(session)
    from juli_backend.services.shopee_analytics import materialize

    await materialize.backfill_shop(session, seeded.shop_id)
    await session.commit()
    _USER_IDS[seeded.shop_id] = seeded.user.id
    kw = {"period": "month", "month": f"{AS_OF:%Y-%m}"}
    screen = await channel_split.channel_split(session, seeded.shop_id, **kw)
    by = {r["key"]: r for r in screen["rows"]}
    ps = screen["profit_split"]
    data = await collect_tong_quan(session, seeded.shop_id, shop_name="Mẫu", now=NOW, **kw)
    for ch in SPLIT_CHANNELS:
        assert ps["rows"][ch]["gmv"] == by[ch]["gmv"] == data.now.channel(ch).gmv
        assert ps["rows"][ch]["orders"] == by[ch]["orders"] == data.now.channel(ch).orders
    shop_ttlk = by["affiliate"]["gmv"]
    assert shop_ttlk is not None
    product_ttlk = 0.0
    for p in data.products:
        if not p.product_id.isdigit():  # the shop remainder and the cancelled row
            continue
        one = await channel_split.channel_split(
            session, seeded.shop_id, product_id=p.product_id, **kw
        )
        got = {r["key"]: r for r in one["rows"]}["affiliate"]["gmv"]
        assert one["profit_split"]["rows"]["affiliate"]["gmv"] == got
        assert p.now.channel("affiliate").gmv == got
        product_ttlk += got or 0.0
    assert product_ttlk <= shop_ttlk + 0.5


# -- defect 2: Theo tháng -----------------------------------------------------------------------


async def test_month_rows_and_the_rest_row_add_up_to_the_period(monkeypatch):
    """A window across a month end whose ads partly stand on no day: the boundary month still
    shows its days' marketing and profit, and the "Chưa chia theo ngày" row holds the rest."""
    first, last = date(2026, 11, 20), date(2026, 12, 3)
    nothing = {c: None for c in tq.CHANNELS}
    days = [
        tq.DayRow(date(2026, 11, d), nothing, nothing, ads_cost=100.0, aff_cost=0.0,
                  offer_cost=10.0, profit=50.0)
        for d in range(20, 31)
    ] + [
        tq.DayRow(date(2026, 12, d), nothing, nothing, ads_cost=100.0, aff_cost=0.0,
                  offer_cost=10.0, profit=None if d == 2 else 50.0)
        for d in (1, 2, 3)
    ]  # fmt: skip
    period = tq.Figures(
        gmv=1000.0, orders=10.0, profit=14 * 50.0 - 50.0 - 400.0, ads_cost=14 * 100.0 + 400.0,
        aff_cost=0.0, offer_cost=14 * 10.0,
    )  # fmt: skip

    async def split_figures(*a, **k):
        return {}

    month_fig = tq.Figures(gmv=500.0, orders=5.0, profit=None, ads_cost=None)
    monkeypatch.setattr(collect.channel_split, "split_figures", split_figures)
    monkeypatch.setattr(collect, "_figures", lambda _split: month_fig)
    cur = collect.Window(first, last)
    loaded = {
        (date(2026, 10, 1), date(2026, 10, 31)): (NS(), NS()),
        (first, date(2026, 11, 30)): (NS(), NS()),
        (date(2026, 12, 1), last): (NS(), NS()),
    }
    months = await collect._month_rows(None, None, cur, loaded, False, days, period)
    assert [m.label for m in months[:3]] == ["10/2026", "20/11–30/11/2026", "01/12–03/12/2026"]
    nov, dec = months[1], months[2]
    assert nov.cost == 11 * 110.0 and nov.profit == 11 * 50.0
    assert dec.cost == 3 * 110.0 and dec.profit == 2 * 50.0  # the boundary month is not a dash
    rest = months[-1]
    assert rest.rest and rest.label == tq.DAY_REST_LABEL
    inside = months[1:-1]
    assert sum(m.cost for m in inside) + rest.cost == pytest.approx(tq.cost_of(period))
    assert sum(m.profit for m in inside) + rest.profit == pytest.approx(period.profit)
    ws = _month_sheet(months)
    assert ws.cell(rs.MONTH_FIRST + len(months) - 1, 1).value == tq.DAY_REST_LABEL
    assert ws.cell(rs.MONTH_FIRST + len(months) - 1, 7).value == tq.DASH  # no Thay đổi


async def test_a_period_whose_days_cover_it_has_no_rest_row(monkeypatch):
    nothing = {c: None for c in tq.CHANNELS}
    days = [
        tq.DayRow(date(2026, 11, d), nothing, nothing, ads_cost=100.0, aff_cost=0.0,
                  offer_cost=0.0, profit=10.0)
        for d in (1, 2)
    ]  # fmt: skip
    period = tq.Figures(gmv=500.0, orders=5.0, profit=20.0, ads_cost=200.0, aff_cost=0.0,
                        offer_cost=0.0)  # fmt: skip

    async def split_figures(*a, **k):
        return {}

    monkeypatch.setattr(collect.channel_split, "split_figures", split_figures)
    monkeypatch.setattr(collect, "_figures", lambda _s: period)
    loaded = {
        (date(2026, 10, 1), date(2026, 10, 31)): (NS(), NS()),
        (date(2026, 11, 1), date(2026, 11, 2)): (NS(), NS()),
    }
    months = await collect._month_rows(
        None,
        None,
        collect.Window(date(2026, 11, 1), date(2026, 11, 2)),
        loaded,
        False,
        days,
        period,
    )
    assert len(months) == 2 and not months[-1].rest


def _month_sheet(months):
    from openpyxl import Workbook

    wb = Workbook()
    rs.months_sheet(wb, "t", months)
    return wb[rs.SHEET_MONTH]
