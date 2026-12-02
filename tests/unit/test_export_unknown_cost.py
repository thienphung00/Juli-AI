"""b1201a fix 2: an unknown cost stays unknown in the Tổng quan workbook. A sum with an unknown
part is a dash (never a part's sum, never 0), the ratios on it are dashes, and a part that is
truly zero still counts as 0. The formulas are evaluated, not only read. Synthetic figures only.
"""

from __future__ import annotations

from dataclasses import replace
from types import SimpleNamespace

import pytest
from openpyxl import Workbook
from sqlalchemy import delete

from juli_backend.models.ingest import PlatformDailyMetric
from juli_backend.models.platform_data import PlatformPeriodMetric
from juli_backend.models.shopee_profit import ShopeeOrderLine
from juli_backend.services.exports import _cached_values as cv
from juli_backend.services.exports import collect
from juli_backend.services.exports import report_sheets as rs
from juli_backend.services.exports import tong_quan_xlsx as tq
from juli_backend.services.exports.collect import collect_tong_quan
from juli_backend.services.shopee_analytics import cost_rules, materialize
from juli_backend.services.shopee_analytics.windows import Window
from tests.support.shopee_analytics import CUR_END, CUR_START, NOW, seed_shopee_shop
from tests.unit.test_p100_exports import _data

DASH = "—"
GMV, PROFIT, ROI, SHARE, COST_RATIO, COST_SHARE, COST = 3, 5, 9, 10, 12, 13, 18


def _values(wb: Workbook) -> dict:
    got = cv.evaluate_workbook(wb)
    assert not got.failed, got.failed
    return got.values


def _shown(wb: Workbook, values: dict, sheet: str, row: int, column: int):
    """What the viewer sees: a formula's computed result, else the stored value."""
    cell = wb[sheet].cell(row, column)
    return values.get((sheet, cell.coordinate), cell.value)


def _product(pid: str, ads: float | None, aff: float | None, offer: float | None) -> tq.ProductRow:
    channels = {k: tq.Channel(gmv=10.0, orders=1.0) for k in tq.CHANNELS}
    fig = tq.Figures(
        channels, gmv=30.0, orders=3.0, profit=6.0, ads_cost=ads, aff_cost=aff, offer_cost=offer
    )
    return tq.ProductRow(pid, pid, fig, fig)


def _products_data(
    shop_cost: tuple[float | None, ...], *products: tq.ProductRow
) -> tq.TongQuanData:
    data = _data()
    data.now = replace(
        data.now, ads_cost=shop_cost[0], aff_cost=shop_cost[1], offer_cost=shop_cost[2]
    )
    data.products = list(products)
    return data


# -- Theo sản phẩm ---------------------------------------------------------------------------


def test_a_sum_with_an_unknown_part_is_unknown_and_zero_parts_count_as_zero():
    for parts in ((0.0, None, 0.0), (None, 2.0, 3.0), (1.0, 2.0, None), (None, None, None)):
        fig = tq.Figures(ads_cost=parts[0], aff_cost=parts[1], offer_cost=parts[2])
        assert tq.cost_of(fig) is None, parts
    assert tq.cost_of(tq.Figures(ads_cost=0.0, aff_cost=0.0, offer_cost=0.0)) == 0.0
    assert tq.cost_of(tq.Figures(ads_cost=4.0, aff_cost=0.0, offer_cost=1.0)) == 5.0


@pytest.mark.parametrize(
    "unknown",
    [(None, None, None), (0.0, None, 0.0), (2.0, 1.0, None)],
    ids=["no-cost", "one-part", "partial-sum"],
)
@pytest.mark.parametrize("pid", ["B", tq.SHOP_ROW_LABEL], ids=["product", "shop-row"])
def test_an_unknown_product_cost_shows_a_dash_in_the_cost_and_its_ratios(pid, unknown):
    data = _products_data((8.0, 1.0, 1.0), _product("A", 2.0, 1.0, 1.0), _product(pid, *unknown))
    wb = tq.build(data)
    values = _values(wb)
    row = tq.P_FIRST + 1
    for column in (COST, COST_RATIO, COST_SHARE, ROI):
        assert _shown(wb, values, tq.SHEET_PRODUCT, row, column) == DASH, column
    known = tq.P_FIRST
    assert _shown(wb, values, tq.SHEET_PRODUCT, known, COST_RATIO) == pytest.approx(4 / 30)
    assert _shown(wb, values, tq.SHEET_PRODUCT, known, COST_SHARE) == pytest.approx(4 / 10)
    # the total is the shop's own cost, never the sum of the known rows
    assert _shown(wb, values, tq.SHEET_PRODUCT, row + 1, COST) == 10.0


def test_a_truly_zero_cost_stays_zero_in_its_ratios():
    data = _products_data((4.0, 0.0, 0.0), _product("A", 4.0, 0.0, 0.0), _product("B", 0, 0, 0))
    wb = tq.build(data)
    values = _values(wb)
    row = tq.P_FIRST + 1
    for column in (COST, COST_RATIO, COST_SHARE):
        assert _shown(wb, values, tq.SHEET_PRODUCT, row, column) == 0, column
    assert _shown(wb, values, tq.SHEET_PRODUCT, row + 1, COST) == 4.0


def test_an_unknown_shop_cost_leaves_the_product_total_and_every_cost_share_unknown():
    data = _products_data((8.0, None, 1.0), _product("A", 2.0, 1.0, 1.0), _product("B", 1, None, 0))
    wb = tq.build(data)
    values = _values(wb)
    total = tq.P_FIRST + 2
    for column in (COST, COST_RATIO, COST_SHARE, ROI):
        assert _shown(wb, values, tq.SHEET_PRODUCT, total, column) == DASH, column
    for row in (tq.P_FIRST, tq.P_FIRST + 1):
        assert _shown(wb, values, tq.SHEET_PRODUCT, row, COST_SHARE) == DASH


# -- Tổng quan, Theo kênh, Theo ngày ---------------------------------------------------------


def _without(data: tq.TongQuanData, part: str) -> tq.TongQuanData:
    """``part`` ("aff_cost" / "offer_cost" / "ads_cost") of the period is unknown, as the
    collector gives it: the shop figure and the channel that carries it."""
    channels = dict(data.now.channels)
    key = {"aff_cost": "affiliate", "ads_cost": "ads"}.get(part)
    if key:
        channels[key] = replace(channels[key], cost=None)
    data.now = replace(data.now, channels=channels, **{part: None})
    return data


@pytest.mark.parametrize("part", ["ads_cost", "aff_cost", "offer_cost"])
def test_the_overview_cost_with_an_unknown_part_is_a_dash_in_both_periods(part):
    data = _without(_data(), part)
    data.prev = replace(data.prev, **{part: None})
    wb = tq.build(data)
    values = _values(wb)
    row = tq.OV["cost"]
    for column in (2, 3, 4, 5):  # Kỳ này, % doanh thu, Kỳ trước, Thay đổi
        assert _shown(wb, values, tq.SHEET_OVERVIEW, row, column) == DASH, column


@pytest.mark.parametrize("part", ["ads_cost", "aff_cost", "offer_cost"])
def test_the_channel_sheet_never_sums_or_subtracts_an_unknown_cost_as_zero(part):
    data = _without(_data(), part)
    wb = tq.build(data)
    values = _values(wb)
    row = {"ads_cost": 5, "aff_cost": 6, "offer_cost": tq.CH_OFFER}[part]
    cost, roi, ratio, profit = 7, 8, 9, 10
    for column in (cost, ratio):
        assert _shown(wb, values, tq.SHEET_CHANNEL, row, column) == DASH, column
        assert _shown(wb, values, tq.SHEET_CHANNEL, tq.CH_TOTAL, column) == DASH, column
    assert _shown(wb, values, tq.SHEET_CHANNEL, row, profit) == DASH
    if row != tq.CH_OFFER:
        assert _shown(wb, values, tq.SHEET_CHANNEL, row, roi) == DASH
    # the shop's margin before marketing needs the whole cost: no channel profit from a part
    for r in (4, 5, 6):
        assert _shown(wb, values, tq.SHEET_CHANNEL, r, profit) == DASH, r
    # the total stays the shop's own profit, not the sum of the rows left
    assert _shown(wb, values, tq.SHEET_CHANNEL, tq.CH_TOTAL, profit) == data.now.profit
    assert _shown(wb, values, tq.SHEET_CHANNEL, tq.CH_TOTAL, roi) == pytest.approx(
        _shown(wb, values, tq.SHEET_OVERVIEW, tq.OV["roi"], 2)
    )


def test_a_channel_profit_is_not_computed_from_an_unknown_channel_cost_as_zero():
    data = _data()  # the shop's cost is known, the Quảng cáo channel's is not
    channels = dict(data.now.channels)
    channels["ads"] = replace(channels["ads"], cost=None)
    data.now = replace(data.now, channels=channels)
    wb = tq.build(data)
    values = _values(wb)
    assert _shown(wb, values, tq.SHEET_CHANNEL, 5, 10) == DASH
    assert isinstance(_shown(wb, values, tq.SHEET_CHANNEL, 4, 10), float)
    assert _shown(wb, values, tq.SHEET_CHANNEL, tq.CH_TOTAL, 10) == data.now.profit
    assert _shown(wb, values, tq.SHEET_CHANNEL, tq.CH_TOTAL, 7) == DASH


def test_an_unknown_shop_profit_never_leaves_a_channel_profit_total():
    data = _data()
    data.now = replace(data.now, profit=None)
    wb = tq.build(data)
    values = _values(wb)
    assert _shown(wb, values, tq.SHEET_CHANNEL, tq.CH_TOTAL, 10) == DASH


@pytest.mark.parametrize("field", ["ads_cost", "aff_cost", "offer_cost"])
def test_a_day_with_an_unknown_cost_part_and_the_day_total_are_dashes(field):
    """The day is a dash; the Tổng is never the known days' partial sum. b1202 B3: when the
    period's marketing is known, the "Chưa chia theo ngày" row carries the part no day shows, so
    the Tổng is Tổng quan's figure."""
    data = _data()
    data.days[0] = replace(data.days[0], **{field: None})
    wb = tq.build(data)
    values = _values(wb)
    rest = tq.DAY_FIRST + len(data.days)
    total = rest + 1
    assert wb[tq.SHEET_DAY].cell(rest, 1).value == tq.DAY_REST_LABEL
    assert _shown(wb, values, tq.SHEET_DAY, tq.DAY_FIRST, 7) == DASH
    assert _shown(wb, values, tq.SHEET_DAY, total, 7) == pytest.approx(tq.cost_of(data.now))
    assert _shown(wb, values, tq.SHEET_DAY, tq.DAY_FIRST + 1, 7) == pytest.approx(
        (400_000 + 50_000) / 30 + 1_000
    )
    assert isinstance(_shown(wb, values, tq.SHEET_DAY, total, 8), float)


def test_a_month_with_an_unknown_cost_part_has_no_cost_and_no_change():
    data = _data()
    fig = tq.Figures(ads_cost=5.0, aff_cost=None, offer_cost=0.0)
    data.months = [
        rs.MonthRow("09/2026", 1.0, 1.0, 1.0, 5.0),
        rs.MonthRow("10/2026", 1.0, 1.0, 1.0, tq.cost_of(fig)),
    ]
    wb = tq.build(data)
    values = _values(wb)
    assert _shown(wb, values, rs.SHEET_MONTH, 5, 6) == DASH
    assert _shown(wb, values, rs.SHEET_MONTH, 5, 11) == DASH


# -- Tất cả shop -----------------------------------------------------------------------------


def _two_shops() -> tuple[tq.TongQuanData, tq.TongQuanData]:
    a, b = _data(), _data()
    a.now = replace(a.now, cost_total=2_000_000.0)
    b.shop_name = "Shop B"
    b.now = replace(b.now, cost_total=2_000_000.0)
    return a, b


@pytest.mark.parametrize("part", ["ads_cost", "aff_cost", "offer_cost"])
def test_the_all_shops_total_of_a_cost_with_an_unknown_shop_is_a_dash(part):
    a, b = _two_shops()
    b.now = replace(b.now, **{part: None})
    wb = tq.build_multi([a, b])
    values = _values(wb)
    row = tq.OV[{"ads_cost": "ads", "aff_cost": "aff", "offer_cost": "offer"}[part]]
    for r in (row, tq.OV["cost"]):
        assert _shown(wb, values, tq.SHEET_OVERVIEW, r, 3) == DASH, r  # shop B
        assert _shown(wb, values, tq.SHEET_OVERVIEW, r, 4) == DASH, r  # Tổng
        assert _shown(wb, values, tq.SHEET_OVERVIEW, r, 2) not in (DASH, "", None), r  # shop A
    other = tq.OV["ads" if part != "ads_cost" else "aff"]
    assert _shown(wb, values, tq.SHEET_OVERVIEW, other, 4) == pytest.approx(
        _shown(wb, values, tq.SHEET_OVERVIEW, other, 2) * 2
    )


@pytest.mark.parametrize(
    ("field", "row", "ratios"),
    [
        ("profit", "profit", ("roi", "margin")),
        ("cost_total", "cost_total", ("roi",)),
        ("net_revenue_known", "base", ("margin",)),
        ("orders", "orders", ("aov",)),
    ],
)
def test_an_all_shops_ratio_is_never_zero_or_partial_when_a_shop_is_unknown(field, row, ratios):
    a, b = _two_shops()
    b.now = replace(b.now, **{field: None})
    wb = tq.build_multi([a, b])
    values = _values(wb)
    assert _shown(wb, values, tq.SHEET_OVERVIEW, tq.OV[row], 4) == DASH
    for key in ratios:
        for column in (3, 4):  # shop B, Tổng: no figure (the sheet's empty text), never 0
            assert _shown(wb, values, tq.SHEET_OVERVIEW, tq.OV[key], column) == "", (key, column)
        assert isinstance(_shown(wb, values, tq.SHEET_OVERVIEW, tq.OV[key], 2), float), key


# -- the collector: which zero is a true zero ------------------------------------------------


def test_the_affiliate_cost_is_zero_only_for_order_lines_with_no_affiliate_line():
    # the rule moved from the collector into ``shopee_analytics.cost_rules`` (the screen reads it)
    def zero_affiliate_cost(cost, pairs, *, quiet_is_zero=False):
        return cost_rules.true_zero_costs(None, cost, None, pairs, zero=0.0, quiet=quiet_is_zero)[1]

    plain = (SimpleNamespace(affiliate=False), None)
    marked = (SimpleNamespace(affiliate=True), None)
    assert zero_affiliate_cost(None, [plain, plain]) == 0.0
    assert zero_affiliate_cost(None, [plain, marked]) is None  # its commission is not known
    assert zero_affiliate_cost(7.0, [marked]) == 7.0
    assert zero_affiliate_cost(None, []) is None  # no order line: nothing is stated
    assert zero_affiliate_cost(None, [], quiet_is_zero=True) == 0.0  # a day without an order


async def test_the_export_workbook_of_the_synthetic_shop_shows_every_unknown_cost_as_a_dash(
    session, ungated_profit
):
    shop_id = (await seed_shopee_shop(session, materialized=False)).shop_id
    await materialize.backfill_shop(session, shop_id)
    data = await collect_tong_quan(
        session, shop_id, shop_name="Mẫu", now=NOW, period="custom", start=CUR_START, end=CUR_END
    )
    wb = tq.build(data)
    values = _values(wb)
    rows = {p.product_id: (tq.P_FIRST + i, p.now) for i, p in enumerate(data.products)}
    unknown = [(r, f) for r, f in rows.values() if None in (f.ads_cost, f.aff_cost, f.offer_cost)]
    for row, _fig in unknown:
        for column in (COST, COST_RATIO, COST_SHARE):
            assert _shown(wb, values, tq.SHEET_PRODUCT, row, column) == DASH, (row, column)
    # an order line without an affiliate mark: the commission is 0, so the cost stays known
    view, _rows = await collect._view(session, shop_id, Window(CUR_START, CUR_END))
    sellers = {ln.product_id for ln, _ in view.pairs if ln.affiliate}
    plain = [f for pid, (_r, f) in rows.items() if pid not in sellers and f.offer_cost is not None]
    assert plain and all(f.aff_cost == 0 and tq.cost_of(f) is not None for f in plain)


async def test_a_shop_that_runs_no_ads_has_zero_ad_cost_on_every_day(session, ungated_profit):
    shop_id = (await seed_shopee_shop(session, materialized=False)).shop_id
    await session.execute(delete(PlatformDailyMetric).where(PlatformDailyMetric.stream == "ads"))
    await session.execute(delete(PlatformPeriodMetric).where(PlatformPeriodMetric.stream == "ads"))
    await materialize.backfill_shop(session, shop_id)
    data = await collect_tong_quan(
        session, shop_id, shop_name="Mẫu", now=NOW, period="custom", start=CUR_START, end=CUR_END
    )
    assert data.no_ads is True and data.now.ads_cost == 0
    assert [d.ads_cost for d in data.days] == [0.0] * len(data.days)
    wb = tq.build(data)
    values = _values(wb)
    for i, day in enumerate(data.days):
        if None not in (day.aff_cost, day.offer_cost):
            shown = _shown(wb, values, tq.SHEET_DAY, tq.DAY_FIRST + i, 7)
            assert shown == pytest.approx(day.aff_cost + day.offer_cost)


async def _without_the_orders_of_one_product(session, *, totals_too: bool):
    """Product 1003 (SKU T1) loses its order lines, and with ``totals_too`` its product totals as
    well; its ads report stays."""
    shop_id = (await seed_shopee_shop(session, materialized=False)).shop_id
    await session.execute(delete(ShopeeOrderLine).where(ShopeeOrderLine.sku == "T1"))
    if totals_too:
        await session.execute(
            delete(PlatformPeriodMetric).where(
                PlatformPeriodMetric.item_id == "1003",
                PlatformPeriodMetric.dataset.in_(("product_period", "item_by_source_period")),
            )
        )
    await materialize.backfill_shop(session, shop_id)
    return shop_id


async def _export(session, shop_id, product_id: str | None = None) -> tq.TongQuanData:
    return await collect_tong_quan(
        session, shop_id, shop_name="Mẫu", now=NOW, period="custom", start=CUR_START,
        end=CUR_END, product_id=product_id,
    )  # fmt: skip


async def test_a_product_with_no_order_in_the_period_costs_its_ad_spend(session, ungated_profit):
    shop_id = await _without_the_orders_of_one_product(session, totals_too=True)
    data = await _export(session, shop_id)
    rows = {p.product_id: (tq.P_FIRST + i, p.now) for i, p in enumerate(data.products)}
    row, fig = rows["1003"]
    assert (fig.ads_cost, fig.aff_cost, fig.offer_cost) == (15_000, 0, 0)
    wb = tq.build(data)
    assert _shown(wb, _values(wb), tq.SHEET_PRODUCT, row, COST) == 15_000
    one = tq.build(await _export(session, shop_id, "1003"))
    assert _shown(one, _values(one), tq.SHEET_OVERVIEW, tq.OV["cost"], 2) == 15_000


async def test_a_product_with_orders_and_no_order_line_keeps_an_unknown_cost(
    session, ungated_profit
):
    shop_id = await _without_the_orders_of_one_product(session, totals_too=False)
    data = await _export(session, shop_id)
    fig = next(p.now for p in data.products if p.product_id == "1003")
    assert (fig.aff_cost, fig.offer_cost) == (None, None)
    assert tq.cost_of(fig) is None
