"""w4-gate-1226 walk (GAP-walk-n1, n2, n3, n5, K2 at 90d): one figure per metric on Tổng quan.

- n1 / n2: the TTLK tile, the table's Hoa hồng TTLK column and its total are the gold settlement
  commission of the stored days, also when today's order lines show none (no line-split
  fallback), and the table's total profit is the card's;
- n3: the same at product scope (the product's stored day rows);
- n5 / K2: on a long window whose stored days lack the Quảng cáo cell on some days while the ads
  report covers every day, the GMV card's Quảng cáo is the table's and
  organic + ads + TTLK − overlap = the total.

Synthetic shops (``tests/support/screen_payload.py``, ``tests/support/long_window_shop.py``),
invented figures with the walk's relations.
"""

from __future__ import annotations

from decimal import Decimal
from typing import Any

import pytest
from sqlalchemy import func, select

from juli_backend.models.shopee_metrics import ShopeeProductMetricsDaily, ShopeeShopMetricsDaily
from juli_backend.models.shopee_profit import ShopeeOrderIncome
from juli_backend.services.shopee_analytics import channel_split
from tests.support import long_window_shop as lw
from tests.support import screen_payload as sp

pytestmark = pytest.mark.timeout(240)

SETTLEMENT_COMMISSION = Decimal(
    len(sp.AFFILIATE_DAYS) * sp.AFF_COMMISSION + sp.UNFLAGGED_COMMISSION
)
#: the product whose lines carry every commission of the screen fixture (sku PC)
COMMISSION_PRODUCT = "2003"


def D(v: Any) -> Decimal | None:
    return None if v is None else Decimal(str(v))


async def _lines_without_commission(session: Any) -> sp.Fixture:
    """The screen fixture after its stored days were built, with today's lines showing no
    commission and no affiliate flag (the walk's 7d shape: gold commission > 0, lines 0)."""
    fx = await sp.seed_overlap_shop(session)
    for ln in fx.lines:
        ln.commission = None
        ln.affiliate = False
    for inc in (
        await session.execute(
            select(ShopeeOrderIncome).where(ShopeeOrderIncome.shop_id == fx.shop_id)
        )
    ).scalars():
        inc.affiliate_commission = Decimal(0)
    await session.flush()
    return fx


async def _stored(session: Any, model: Any, shop_id: Any, **where: Any) -> Decimal:
    q = select(func.sum(model.affiliate_commission)).where(
        model.shop_id == shop_id,
        model.order_type == "confirmed",
        model.day >= sp.CUR_START,
        model.day <= sp.CUR_END,
        *(getattr(model, k) == v for k, v in where.items()),
    )
    return Decimal(str((await session.execute(q)).scalar_one()))


async def _screen(session: Any, shop_id: Any, product_id: str | None = None) -> dict[str, Any]:
    return await channel_split.channel_split(
        session, shop_id, period="custom", start=sp.CUR_START, end=sp.CUR_END,
        product_id=product_id,
    )  # fmt: skip


async def test_the_ttlk_tile_and_column_are_the_gold_commission_when_lines_show_none(session):
    """n1 / n2: the tile, the TTLK column and the total row are the stored days' settlement
    commission; the table's total profit is the card's (no commission gap)."""
    fx = await _lines_without_commission(session)
    gold = await _stored(session, ShopeeShopMetricsDaily, fx.shop_id)
    assert gold == SETTLEMENT_COMMISSION
    body = await _screen(session, fx.shop_id)
    table = body["profit_split"]
    assert D(body["kpis"]["cost_affiliate"]) == gold
    assert D(table["rows"]["affiliate"]["cost_affiliate"]) == gold
    assert D(table["total"]["cost_affiliate"]) == gold
    assert D(table["total"]["profit"]) == D(body["kpis"]["profit"])


async def test_the_product_ttlk_tile_and_column_are_its_gold_commission(session):
    """n3: a product's TTLK tile and column are its stored day rows' settlement commission."""
    fx = await _lines_without_commission(session)
    gold = await _stored(session, ShopeeProductMetricsDaily, fx.shop_id, item_id=COMMISSION_PRODUCT)
    assert gold == SETTLEMENT_COMMISSION
    body = await _screen(session, fx.shop_id, COMMISSION_PRODUCT)
    assert D(body["kpis"]["cost_affiliate"]) == gold
    assert D(body["profit_split"]["rows"]["affiliate"]["cost_affiliate"]) == gold


async def test_long_window_gmv_rows_add_up_and_the_card_is_the_tables(session):
    """K2 at 90d / n5 / n7: stored days without a Quảng cáo cell, an ads report covering every
    day: the card's Quảng cáo is the ads report's window figure, the table shows the same, and
    organic + ads + TTLK − overlap = the total on the card and in the table."""
    shop = await lw.seed_long_window_shop(session)
    body = await channel_split.channel_split(
        session, shop.shop_id, period="custom", start=lw.START, end=lw.END
    )
    funnel = {r["key"]: r for r in body["rows"]}
    table = body["profit_split"]
    total = D(body["kpis"]["gmv"])
    assert total is not None
    assert D(funnel["ads"]["gmv"]) == shop.ads_report_gmv
    assert D(table["rows"]["ads"]["gmv"]) == D(funnel["ads"]["gmv"])
    over = D(funnel[channel_split.OVERLAP]["gmv"])
    for rows in (
        {k: D(funnel[k]["gmv"]) for k in channel_split.SPLIT_CHANNELS},
        {k: D(table["rows"][k]["gmv"]) for k in channel_split.SPLIT_CHANNELS},
    ):
        assert rows["organic"] is not None, rows
        assert rows["organic"] + rows["ads"] + rows["affiliate"] - over == total, (rows, over)


async def _export(session: Any, shop_id: Any, start: Any, end: Any) -> Any:
    from datetime import datetime

    from juli_backend.domains.exports.services import collect

    return await collect.collect_tong_quan(
        session, shop_id, shop_name="Walk Shop", now=datetime(2026, 12, 1, 3),
        period="custom", start=start, end=end,
    )  # fmt: skip


async def test_every_export_sheet_reads_the_screens_commission_and_split(session):
    """GAP-walk-e2 / e3 / e4 (G-ONE-CALC): Theo kênh, Theo ngày and Theo sản phẩm show the
    screen payload's channel rows, commission and totals for the same window."""
    fx = await _lines_without_commission(session)
    gold = await _stored(session, ShopeeShopMetricsDaily, fx.shop_id)
    body = await _screen(session, fx.shop_id)
    table = body["profit_split"]
    funnel = {r["key"]: r for r in body["rows"]}
    xl = await _export(session, fx.shop_id, sp.CUR_START, sp.CUR_END)
    # Theo kênh: the channel GMV, profit and the commission are the screen's
    assert D(xl.now.aff_cost) == gold
    for ch in channel_split.SPLIT_CHANNELS:
        assert D(xl.now.channel(ch).gmv) == D(funnel[ch]["gmv"]), ch
        assert D(xl.now.channel(ch).profit) == D(table["rows"][ch]["profit"]), ch
    assert D(xl.now.split_profit) == D(table["total"]["profit"]) == D(body["kpis"]["profit"])
    # Theo ngày: the days' commission adds up to the screen's, no "Chưa chia theo ngày" gap
    assert sum((D(d.aff_cost) or Decimal(0) for d in xl.days), Decimal(0)) == gold
    # Theo sản phẩm: the rows (products, cancelled, Cả shop) add up to the shop's GMV and
    # commission
    assert sum((D(r.now.gmv) or Decimal(0) for r in xl.products), Decimal(0)) == D(xl.now.gmv)
    assert sum((D(r.now.aff_cost) or Decimal(0) for r in xl.products), Decimal(0)) == gold


async def test_the_long_window_export_shows_the_screens_channel_gmv(session):
    """GAP-walk-e2 / K2: the export's Theo kênh Quảng cáo and Organic are the screen's."""
    shop = await lw.seed_long_window_shop(session)
    body = await channel_split.channel_split(
        session, shop.shop_id, period="custom", start=lw.START, end=lw.END
    )
    funnel = {r["key"]: r for r in body["rows"]}
    xl = await _export(session, shop.shop_id, lw.START, lw.END)
    for ch in channel_split.SPLIT_CHANNELS:
        assert D(xl.now.channel(ch).gmv) == D(funnel[ch]["gmv"]), ch
    assert D(xl.now.channel("ads").gmv) == shop.ads_report_gmv


async def test_theo_ngay_days_are_the_screens_channel_days_and_day_profit(session):
    """GAP-walk-e3 (G-ONE-CALC): on the 90-day shop, the Theo ngày channel columns add up to the
    screen's channel rows (Quảng cáo: the days' capped part plus the sheet's overlap line), and a
    day's profit is "—" exactly when the screen shows that day's profit as "—"."""
    from juli_backend.domains.exports.services import tong_quan_xlsx as tq

    shop = await lw.seed_long_window_shop(session)
    body = await channel_split.channel_split(
        session, shop.shop_id, period="custom", start=lw.START, end=lw.END
    )
    funnel = {r["key"]: r for r in body["rows"]}
    over = D(funnel[channel_split.OVERLAP]["gmv"])
    assert over is not None and over > 0
    xl = await _export(session, shop.shop_id, lw.START, lw.END)
    for ch in channel_split.SPLIT_CHANNELS:
        values = [D(d.gmv.get(ch)) for d in xl.days]
        assert None not in values, (ch, values)
        days = sum((v for v in values if v is not None), Decimal(0))
        screen = D(funnel[ch]["gmv"])
        assert screen is not None
        assert days == (screen - over if ch == "ads" else screen), ch
    assert D(tq._day_overlap(xl)) == over  # the sheet's line closes Quảng cáo to the screen's
    blanks = 0
    for d in xl.days:
        one = await channel_split.channel_split(
            session, shop.shop_id, period="custom", start=d.day, end=d.day
        )
        shown = D(one["kpis"]["profit"])
        assert D(d.profit) == shown, d.day
        blanks += shown is None
    assert blanks >= len(lw.UNKNOWN_COST_DAYS)


async def _as_v22(session: Any, days: list[Any]) -> None:
    """Days a v22 build left: the gold row stamped ``rows_v`` 22 (no channel cell was written
    then; any cell the table holds for the day is not of the rule its row was built by)."""
    from sqlalchemy import delete

    from juli_backend.models.shopee_metrics import (
        ProductChannelMetricsDaily,
        ShopChannelMetricsDaily,
    )

    await session.execute(
        delete(ShopChannelMetricsDaily).where(ShopChannelMetricsDaily.day.in_(days[:1]))
    )
    await session.execute(
        delete(ProductChannelMetricsDaily).where(ProductChannelMetricsDaily.day.in_(days[:1]))
    )
    found = await session.execute(
        select(ShopeeShopMetricsDaily).where(ShopeeShopMetricsDaily.day.in_(days))
    )
    for row in found.scalars().all():
        row.detail = {**(row.detail or {}), "rows_v": 22}
    await session.flush()


async def test_a_window_with_v22_days_shows_every_channel_row_unknown(session):
    """GAP-rebuild-22-23: some days of the window built by v22 (one without a channel cell, one
    still holding a cell) and the rest by v23. The screen's channel rows (funnel GMV / đơn, every
    money column of the split, the overlap line, a product's rows and Khác) are "—" for the
    window: never the #49 split shown as current, never figures of two rules. The totals stay
    the scope's own. The export: Theo kênh's channels "—", Theo ngày's v22 days "—", its v23
    days their cells."""
    from datetime import timedelta

    shop = await lw.seed_long_window_shop(session)
    start = lw.END - timedelta(days=6)
    old = [lw.END - timedelta(days=3), lw.END - timedelta(days=4)]
    await _as_v22(session, old)
    body = await channel_split.channel_split(
        session, shop.shop_id, period="custom", start=start, end=lw.END
    )
    parents = {r["key"]: r for r in body["rows"] if r["parent"] is None}
    for ch in channel_split.SPLIT_CHANNELS:
        assert parents[ch]["gmv"] is None and parents[ch]["orders"] is None, ch
    split = body["profit_split"]
    for ch in channel_split.SPLIT_CHANNELS:
        shown = {c: split["rows"][ch][c] for c in channel_split.SPLIT_COLUMNS}
        assert set(shown.values()) == {None}, (ch, shown)
    assert split[channel_split.OVERLAP] is None
    assert split["total"]["profit"] == body["kpis"]["profit"] is not None
    assert split["total"]["gmv"] == body["kpis"]["gmv"] is not None
    product = await channel_split.channel_split(
        session, shop.shop_id, period="custom", start=start, end=lw.END, product_id="3001"
    )
    p_split = product["profit_split"]
    for ch in channel_split.SPLIT_CHANNELS:
        assert {p_split["rows"][ch][c] for c in channel_split.SPLIT_COLUMNS} == {None}, ch
    assert channel_split.KHAC not in p_split
    xl = await _export(session, shop.shop_id, start, lw.END)
    for ch in channel_split.SPLIT_CHANNELS:
        assert xl.now.channel(ch).gmv is None, ch
        assert xl.now.channel(ch).profit is None, ch
    for d in xl.days:
        values = [d.gmv.get(ch) for ch in channel_split.SPLIT_CHANNELS]
        if d.day in old:
            assert values == [None, None, None], d.day
        else:
            assert None not in values, d.day
