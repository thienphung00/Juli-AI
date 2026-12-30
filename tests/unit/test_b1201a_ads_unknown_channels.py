"""b1201a: Organic / Quảng cáo are shown only when every day with product-card sales has ad
figures; otherwise both are unknown (never a partial sum, never invented), on the screen, in
Phân tích and in the Excel file. Synthetic figures only.
"""

from __future__ import annotations

from dataclasses import replace
from datetime import date, timedelta
from decimal import Decimal

import pytest
from sqlalchemy import delete

from juli_backend.models.ingest import PlatformDailyMetric
from juli_backend.models.platform_data import PlatformPeriodMetric
from juli_backend.services.exports import report_calc as calc
from juli_backend.services.exports import tong_quan_xlsx as tq
from juli_backend.services.exports._style import save_bytes
from juli_backend.services.exports.collect import _residual, collect_tong_quan
from juli_backend.services.shopee_analytics import channel_split, loaders, materialize, metric_view
from juli_backend.services.shopee_analytics.funnel import (
    FunnelRows,
    ScopeDay,
    SourceDay,
    base_from_rows,
)
from juli_backend.services.shopee_analytics.windows import Window
from tests.support.shopee_analytics import CUR_END, CUR_START, NOW, seed_shopee_shop
from tests.unit.test_p100_exports import _data

D = Decimal
FIRST = date(2026, 11, 1)
DASH = "—"
FULL = {"ads_views": 200, "ads_clicks": 20, "ads_orders": 4, "ads_gmv": D(400), "ads_spend": D(40)}
CELLS = ("views", "clicks", "ctr", "ctor", "aov", "gmv", "orders", "share")


def _day(i: int, ads: dict | None, *, card=(1000, 100, 10, 1000)) -> list[SourceDay]:
    day = FIRST + timedelta(days=i)
    views, clicks, orders, gmv = card
    return [
        SourceDay(day, None, "the_san_pham_khac", views, clicks, orders, D(gmv), D(0),
                  **(ads or {})),
        SourceDay(day, None, "trang_shop", 100, 10, 1, D(100), D(0)),
        SourceDay(day, None, "lien_ket", None, 5, 2, D(200), D(0)),
    ]  # fmt: skip


def _window(*days: list[SourceDay], extra_shop_days: tuple[ScopeDay, ...] = ()) -> FunnelRows:
    n = max(len(days), 1) + len(extra_shop_days)
    rows = tuple(r for d in days for r in d)
    return FunnelRows(Window(FIRST, FIRST + timedelta(days=n - 1)), rows, extra_shop_days)


def _split(rows: FunnelRows, **kw) -> dict[str, dict]:
    return {r["key"]: r for r in channel_split.split_rows(base_from_rows(rows, "s"), **kw)}


def _assert_unknown(by: dict[str, dict]) -> None:
    for key in ("organic", "organic_card", "ads"):
        assert {c: by[key][c] for c in CELLS} == dict.fromkeys(CELLS), key
    # TTLK, the other sources and the totals stay
    assert by["affiliate"]["gmv"] is not None and by["affiliate"]["share"] is not None
    assert by["organic_shop"]["gmv"] is not None


# -- A4: the screen --------------------------------------------------------------------------


def test_a_full_window_shows_organic_and_ads():
    by = _split(_window(_day(0, FULL), _day(1, FULL)))
    assert by["ads"]["gmv"] == 800 and by["ads"]["orders"] == 8 and by["ads"]["views"] == 400
    assert by["organic"]["gmv"] == 2000 - 800 + 200
    assert by["affiliate"]["gmv"] == 400


@pytest.mark.parametrize(
    "missing",
    [
        None,
        {"ads_spend": D(0)},  # a row built before the fix: spend 0, nothing else
        {**FULL, "ads_gmv": None},
        {**FULL, "ads_orders": None},
    ],
)
def test_one_selling_day_without_ad_figures_blanks_organic_and_ads(missing):
    rows = _window(_day(0, FULL), _day(1, missing))
    # the ads report covers the other days: it never stands in for the missing one
    report = {"ads_roas_custom": {"gmv": D(1), "orders": D(1), "spend": D(1),
                                  "impressions": D(900), "clicks": D(90)}}  # fmt: skip
    _assert_unknown(_split(rows, ad_types=report))
    base = base_from_rows(rows, "s")
    assert base.total("gmv") == 2600 and base.total("orders") == 26


def test_a_selling_day_without_any_source_row_counts_as_missing_ads():
    late = ScopeDay(FIRST + timedelta(days=1), None, 3, D(900), None)
    by = _split(_window(_day(0, FULL), extra_shop_days=(late,)))
    _assert_unknown(by)
    assert by["affiliate"]["gmv"] == 200


def test_a_day_without_card_sales_does_not_need_ad_figures():
    quiet = _day(1, None, card=(50, 1, 0, 0))
    by = _split(_window(_day(0, FULL), quiet))
    assert by["ads"]["gmv"] == 400 and by["organic"]["gmv"] is not None


def test_a_count_one_selling_day_lacks_is_unknown_not_a_partial_sum():
    part = {**FULL, "ads_views": None, "ads_clicks": None, "ads_spend": None}
    base = base_from_rows(_window(_day(0, FULL), _day(1, part)), "s")
    ads = next(s.ads for s in base.sources if s.source == "the_san_pham_khac")
    assert ads is not None
    assert (ads.views, ads.clicks, ads.spend, ads.orders, ads.gmv) == (None, None, None, 8, 800)


def test_a_shop_that_runs_no_ads_is_read_as_before():
    base = base_from_rows(_window(_day(0, None), _day(1, None)), "s")
    assert all(s.ads is None for s in base.sources)


def test_the_product_scope_is_not_changed():
    day2 = FIRST + timedelta(days=1)
    rows = FunnelRows(
        Window(FIRST, day2),
        (
            SourceDay(FIRST, "A", "the_san_pham_khac", 10, 2, 1, D(100), D(0),
                      ads_gmv=D(40), ads_spend=D(4)),
            SourceDay(day2, "A", "the_san_pham_khac", 10, 2, 1, D(100), D(0)),
        ),
    )  # fmt: skip
    base = base_from_rows(rows, "s", item_ids=("A",))
    ads = next(s.ads for s in base.sources if s.source == "the_san_pham_khac")
    assert ads is not None and ads.gmv == 40 and ads.spend == 4


# -- A4: Phân tích and the previous period ---------------------------------------------------


def _view(now: FunnelRows, before: FunnelRows, metric: str = "gmv") -> dict:
    return metric_view.assemble(
        metric,
        now=now,
        before=before,
        shop_key="s",
        ad_types_now=None,
        ad_types_before=None,
        item_ids=[],
        names={},
        margin_now={},
        margin_before={},
    )


def test_phan_tich_blanks_only_the_period_that_is_missing_a_day():
    full = _window(_day(0, FULL), _day(1, FULL))
    partial = _window(_day(0, FULL), _day(1, None))
    by = {c["key"]: c for c in _view(full, partial)["channels"]}
    assert by["the_san_pham"]["now"] == 1200 and by["the_san_pham"]["prev"] is None
    assert by["lien_ket"]["prev"] == 400
    out = _view(partial, full)
    by = {c["key"]: c for c in out["channels"]}
    assert by["the_san_pham"]["now"] is None and by["the_san_pham"]["prev"] == 1200
    assert out["total"]["now"] == 2600
    base = base_from_rows(partial, "s")
    assert metric_view.channel_cell(base, "the_san_pham") is None
    assert metric_view.channel_cell(base, "ads") is None


# -- A5: the loaders' daily ads --------------------------------------------------------------


def _ad_row(shop_id, day, segment, *, gmv, cost, source="file"):
    return PlatformDailyMetric(
        shop_id=shop_id, platform="shopee", dataset="traffic_overview", day=day, item_id="",
        stream="ads", segment=segment, order_type="placed", impressions=D(400), orders=D(1),
        gmv=D(gmv), extra={"ads_expense": cost}, confidence="high", source=source,
        source_rank=2, source_version="test", captured_at=NOW, updated_at=NOW,
    )  # fmt: skip


async def test_the_daily_ads_count_a_type_stored_twice_once(session):
    shop_id = (await seed_shopee_shop(session, materialized=False)).shop_id
    await session.execute(delete(PlatformDailyMetric).where(PlatformDailyMetric.stream == "ads"))
    for day, drift_gmv in ((CUR_START, 500), (CUR_START + timedelta(days=1), 900)):
        session.add_all(
            [
                _ad_row(shop_id, day, "ads_auto_bid", gmv=500, cost=1000),
                _ad_row(shop_id, day, "o:productgmvmax_", gmv=drift_gmv, cost=1000.35,
                        source="extension"),
            ]
        )  # fmt: skip
    await session.flush()
    days = await loaders.load_ad_days(
        session, shop_id, Window(CUR_START, CUR_START + timedelta(days=1))
    )
    one = days[CUR_START]
    assert (one.spend, one.gmv, one.orders) == (D(1000), D(500), D(1))
    assert list(one.by_type) == ["ads_auto_bid"]
    other = days[CUR_START + timedelta(days=1)]  # its own figures: not a duplicate
    assert (other.gmv, other.orders) == (D(1400), D(2))


# -- A3: the Excel file ----------------------------------------------------------------------


def test_an_unknown_ads_figure_leaves_organic_unknown_in_the_file():
    assert calc.partition_channels(1_000.0, None, 300.0, None) == (None, None, 300.0)
    # the screen's own organic (a product without a source breakdown) is kept as it is
    assert calc.partition_channels(1_000.0, None, 300.0, 700.0) == (700.0, None, 300.0)
    # a shop that runs no ads keeps the figures it had
    assert calc.partition_channels(1_000.0, None, 300.0, None, no_ads=True) == (700.0, None, 300.0)


def _blank(fig: tq.Figures) -> tq.Figures:
    channels = dict(fig.channels)
    for key in ("organic", "ads"):
        channels[key] = replace(channels[key], gmv=None, orders=None)
    return replace(fig, channels=channels)


def test_the_channel_sheet_totals_stay_the_shop_totals_when_channels_are_unknown():
    data = _data()
    data.now, data.prev = _blank(data.now), _blank(data.prev)
    ws = tq.build(data)[tq.SHEET_CHANNEL]
    assert ws["B4"].value == DASH and ws["B5"].value == DASH and ws["B6"].value == 500_000
    assert ws["B8"].value == data.now.gmv and ws["E8"].value == data.now.orders
    assert ws["D8"].value == f'=IFERROR(B8/{float(data.prev.gmv)!r}-1,"{DASH}")'


def test_day_product_and_shop_totals_never_sum_a_part_of_an_unknown_channel():
    data = _data()
    first = data.days[0]
    data.days[0] = replace(
        first,
        gmv={**first.gmv, "organic": None, "ads": None},
        total_gmv=150_000.0,
        total_orders=1.0,
    )
    data.now = _blank(data.now)
    wb = tq.build(data)
    days = wb[tq.SHEET_DAY]
    total = tq.DAY_FIRST + len(data.days)
    assert days.cell(total, 2).value == DASH and days.cell(total, 3).value == DASH
    assert days.cell(total, 4).value.startswith("=SUM(") and days.cell(total, 5).value
    products = wb[tq.SHEET_PRODUCT]
    row = tq.P_FIRST + len(data.products)
    assert products.cell(row, 15).value == DASH and products.cell(row, 16).value == DASH
    assert products.cell(row, 17).value.startswith("=SUM(")
    other = _data()
    other.shop_name = "Shop B"
    multi = tq.build_multi([data, other])[tq.SHEET_OVERVIEW]
    organic = tq.OV["base"] + 1
    assert multi.cell(organic, 4).value == DASH and multi.cell(organic, 2).value == DASH
    assert multi.cell(organic + 2, 4).value.startswith("=SUM(")


async def _export_and_screen(session, shop_id, end=CUR_END):
    kw = {"period": "custom", "start": CUR_START, "end": end}
    data = await collect_tong_quan(session, shop_id, shop_name="Mẫu", now=NOW, **kw)
    screen = await channel_split.channel_split(session, shop_id, **kw)
    return data, {r["key"]: r for r in screen["rows"]}, screen


async def test_the_export_agrees_with_the_screen_when_a_day_has_no_ads(session, ungated_profit):
    shop_id = (await seed_shopee_shop(session, materialized=False)).shop_id
    gap = CUR_START + timedelta(days=2)
    await session.execute(
        delete(PlatformDailyMetric).where(
            PlatformDailyMetric.stream == "ads", PlatformDailyMetric.day == gap
        )
    )
    await materialize.backfill_shop(session, shop_id)
    data, by, screen = await _export_and_screen(session, shop_id)
    # E16 / G-NOBLOCK (v10 §6.7 rule 5, supersedes the b1201a blank): one day without the ads
    # source no longer blanks a window gold has; the screen and the file show the same figure
    for ch in ("organic", "ads", "affiliate"):
        assert by[ch]["gmv"] is not None
        assert data.now.channel(ch).gmv == pytest.approx(float(by[ch]["gmv"]), abs=0.01), ch
    assert data.prev.channel("organic").gmv is not None
    assert data.now.gmv == screen["kpis"]["gmv"]
    # every day row, the gap day too, is its stored channel day (one calculation)
    stored = await channel_split.load_channel_days(session, shop_id, CUR_START, CUR_END)
    assert gap in stored
    for d in data.days:
        for ch in ("organic", "ads", "affiliate"):
            want = stored[d.day].gmv.get(ch)
            assert d.gmv[ch] == (None if want is None else float(want)), (d.day, ch)
    full = next(d for d in data.days if d.day == CUR_START)
    assert full.gmv["organic"] is not None and full.gmv["ads"] is not None
    assert data.no_ads is False


async def test_the_export_of_a_shop_that_runs_no_ads_is_not_blanked(session, ungated_profit):
    shop_id = (await seed_shopee_shop(session, materialized=False)).shop_id
    await session.execute(delete(PlatformDailyMetric).where(PlatformDailyMetric.stream == "ads"))
    await session.execute(delete(PlatformPeriodMetric).where(PlatformPeriodMetric.stream == "ads"))
    await materialize.backfill_shop(session, shop_id)
    data, by, _ = await _export_and_screen(session, shop_id)
    assert data.no_ads is True
    assert by["ads"]["gmv"] is None
    now = data.now
    assert now.channel("organic").gmv == pytest.approx(now.gmv - now.channel("affiliate").gmv)


# -- A8: the profit by channel in the file ---------------------------------------------------


def _unknown_split(data: tq.TongQuanData, *, shop: bool) -> None:
    channels = dict(data.now.channels)
    for key in ("organic", "ads"):
        channels[key] = replace(channels[key], cost=None, profit=None, split_unknown=True)
    channels["affiliate"] = replace(channels["affiliate"], profit=200_000)
    data.now = replace(
        data.now,
        channels=channels,
        rest_cost=7_000.0 if shop else None,
        rest_profit=-7_000.0 if shop else None,
        split_cost=480_000.0,
        split_profit=900_000.0,
    )


@pytest.mark.parametrize("shop", [True, False], ids=["shop", "product"])
def test_the_channel_sheet_shows_an_unknown_profit_split_as_a_dash(shop):
    data = _data()
    _unknown_split(data, shop=shop)
    ws = tq.build(data)[tq.SHEET_CHANNEL]
    for row in (4, 5):  # Organic, Quảng cáo: no 0 and no shop-margin estimate
        assert ws.cell(row, 7).value == DASH and ws.cell(row, 10).value == DASH
    assert ws["G8"].value == 480_000.0 and ws["J8"].value == 900_000.0  # the split's own total


async def test_the_export_carries_the_unknown_profit_split_without_a_formula_error(
    session, ungated_profit, monkeypatch
):
    shop_id = (await seed_shopee_shop(session, materialized=False)).shop_id
    # batch 3 (owner 04/12, 4b): a shop whose ads report gives a figure for every day of the window
    # now has a KNOWN split (channel_split._shop_ads_gmv, covered by test_p_channel_profit_split);
    # this case is a window the daily report cannot cover, so the stand-in is withheld
    monkeypatch.setattr(channel_split, "_shop_ads_gmv", lambda view: None)
    await materialize.backfill_shop(session, shop_id)
    # one day short of the ads report's own period: the report gives no sales for this window
    data, _by, screen = await _export_and_screen(session, shop_id, CUR_END - timedelta(days=1))
    split = screen["profit_split"]
    assert split["rows"]["organic"]["profit"] is None
    for key in ("organic", "ads"):
        channel = data.now.channel(key)
        assert channel.profit is None and channel.cost is None and channel.split_unknown
    assert data.now.channel("affiliate").profit == split["rows"]["affiliate"]["profit"]
    assert data.now.split_profit == split["total"]["profit"]
    assert len(save_bytes(tq.build(data), strict=True)) > 0


# -- fix 1: an unknown part never leaves an invented remainder or total -----------------------


def _product(pid: str, organic: float | None, *, profit: float | None = 10.0) -> tq.ProductRow:
    channels = {
        "organic": tq.Channel(gmv=organic, orders=None if organic is None else 1.0),
        "ads": tq.Channel(gmv=None if organic is None else 5.0, cost=2.0),
        "affiliate": tq.Channel(gmv=0.0, orders=0.0),
    }
    fig = tq.Figures(channels, gmv=20.0, orders=2.0, profit=profit, ads_cost=2.0)
    return tq.ProductRow(pid, pid, fig, fig)


def _shop_figures() -> tq.Figures:
    channels = {
        "organic": tq.Channel(gmv=100.0, orders=10.0),
        "ads": tq.Channel(gmv=50.0, orders=5.0, cost=8.0),
        "affiliate": tq.Channel(gmv=0.0, orders=0.0),
    }
    return tq.Figures(channels, gmv=150.0, orders=15.0, profit=40.0, ads_cost=8.0)


def test_the_shop_row_is_unknown_for_a_channel_a_product_does_not_know():
    a, b = _product("A", None, profit=None), _product("B", 10.0)
    rest = _residual(_shop_figures(), [a.now, b.now])
    # Organic 100 with product A unknown and B 10: never 90 on the "Cả shop" row
    assert rest.channel("organic").gmv is None and rest.channel("organic").orders is None
    assert rest.channel("ads").gmv is None
    assert rest.profit is None  # product A's profit is unknown too
    # the figures every product knows stay shop minus the products
    assert rest.gmv == 110.0 and rest.channel("ads").cost == 4.0
    assert rest.channel("affiliate").gmv == 0.0
    full = _residual(_shop_figures(), [b.now])
    assert full.channel("organic").gmv == 90.0 and full.profit == 30.0


def _products_data(*products: tq.ProductRow) -> tq.TongQuanData:
    data = _data()
    shop = _shop_figures()
    rest = tq.ProductRow(
        tq.SHOP_ROW_LABEL, "", _residual(shop, [p.now for p in products]),
        _residual(shop, [p.prev for p in products]),
    )  # fmt: skip
    data.now, data.prev, data.products = shop, shop, [*products, rest]
    return data


def test_the_product_sheet_total_is_the_shop_figure_when_a_row_is_unknown():
    data = _products_data(_product("A", None, profit=None), _product("B", 10.0))
    ws = tq.build(data)[tq.SHEET_PRODUCT]
    total = tq.P_FIRST + len(data.products)
    rest = total - 1
    assert ws.cell(rest, 15).value == DASH and ws.cell(rest, 5).value == DASH
    # Organic / Quảng cáo / Lợi nhuận: the shop's own figure, never a sum of the known rows
    assert ws.cell(total, 15).value == 100.0 and ws.cell(total, 16).value == 50.0
    assert ws.cell(total, 5).value == 40.0
    assert ws.cell(total, 17).value.startswith("=SUM(")  # every row knows TTLK


def test_the_product_sheet_total_sums_the_rows_when_every_row_is_known():
    data = _products_data(_product("A", 30.0), _product("B", 10.0))
    ws = tq.build(data)[tq.SHEET_PRODUCT]
    total = tq.P_FIRST + len(data.products)
    for c in (5, 15, 16, 17):
        assert ws.cell(total, c).value.startswith("=SUM("), c
    assert ws.cell(total - 1, 15).value == 60.0


def test_the_day_sheet_total_never_differs_from_the_channel_sheet():
    data = _data()
    channels = dict(data.now.channels)
    # the days add up to 3,000,000 Organic; the channel sheet says 2,500,000
    channels["organic"] = replace(channels["organic"], gmv=2_500_000.0)
    data.now = replace(data.now, channels=channels)
    wb = tq.build(data)
    days = wb[tq.SHEET_DAY]
    total = tq.DAY_FIRST + len(data.days)
    assert days.cell(total, 2).value == DASH
    assert days.cell(total, 3).value.startswith("=SUM(")  # Quảng cáo: the days add up to it
    assert days.cell(total, 4).value.startswith("=SUM(")
    assert wb[tq.SHEET_CHANNEL]["B4"].value == 2_500_000.0


def test_the_day_sheet_total_sums_the_days_when_they_add_up_to_the_channel():
    ws = tq.build(_data())[tq.SHEET_DAY]
    total = tq.DAY_FIRST + 30
    for c in (2, 3, 4):
        assert ws.cell(total, c).value.startswith("=SUM("), c
