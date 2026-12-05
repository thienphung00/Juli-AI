"""b1201a-s3: Tổng quan's Chi phí marketing follows the Excel's unknown / true-zero rule, from one
implementation. A sum with an unknown part is unknown; a cost is 0 only when it truly is; the screen
and the workbook show the same four figures. Synthetic figures only.
"""

from __future__ import annotations

from dataclasses import replace
from datetime import datetime

import pytest
from sqlalchemy import delete, update

from juli_backend.models.ingest import PlatformDailyMetric
from juli_backend.models.platform_data import PlatformPeriodMetric
from juli_backend.models.shopee_profit import ShopeeOrderLine
from juli_backend.services.exports import tong_quan_xlsx as tq
from juli_backend.services.exports.collect import collect_tong_quan
from juli_backend.services.exports.profit_bridge import ProfitBridge
from juli_backend.services.shopee_analytics import channel_split, materialize
from tests.support.shopee_analytics import (
    CUR_END,
    CUR_START,
    ITEMS,
    NOW,
    PREV_END,
    seed_shopee_shop,
)
from tests.unit.test_export_unknown_cost import _shown, _values
from tests.unit.test_p100_exports import _data

DASH = "—"
FIGURES = ("cost_ads", "cost_affiliate", "cost_offers", "cost_marketing")
OVERVIEW_ROW = dict(zip(FIGURES, ("ads", "aff", "offer", "cost"), strict=True))
NOW_COLUMN, PREV_COLUMN = 2, 4  # "Kỳ này", "Kỳ trước" of the Tổng quan sheet
LINES = ShopeeOrderLine
CURRENT = LINES.ordered_at >= datetime.combine(CUR_START, datetime.min.time())


# -- the shops -------------------------------------------------------------------------------


async def _full(session, shop_id) -> None:
    """The seeded shop as it is: the current window has every cost."""


async def _no_current_orders(session, shop_id) -> None:
    """Ads were read, no order line of the current window: affiliate and offers unknown."""
    await session.execute(delete(LINES).where(CURRENT))


async def _every_order_unknown(session, shop_id) -> None:
    """Order lines whose commission is unknown: no order has all its costs."""
    await session.execute(update(LINES).where(CURRENT).values(affiliate=True, commission=None))


async def _unknown_affiliate_line(session, shop_id) -> None:
    """The one affiliate-marked line has no commission; the other orders are known."""
    await session.execute(update(LINES).where(LINES.affiliate.is_(True)).values(commission=None))


async def _no_ads(session, shop_id) -> None:
    await session.execute(delete(PlatformDailyMetric).where(PlatformDailyMetric.stream == "ads"))
    await session.execute(delete(PlatformPeriodMetric).where(PlatformPeriodMetric.stream == "ads"))


async def _previous_ads_unread(session, shop_id) -> None:
    """The shop runs ads; none of the previous window's were read."""
    await session.execute(
        delete(PlatformDailyMetric).where(
            PlatformDailyMetric.stream == "ads", PlatformDailyMetric.day <= PREV_END
        )
    )


async def _product_without_order(session, shop_id) -> None:
    """Product 1003 (SKU T1) has no order line and no product totals; its ads report stays."""
    await session.execute(delete(LINES).where(LINES.item_id.in_(("T1", "sku:T1"))))
    await session.execute(delete(LINES).where(LINES.sku == "T1"))
    await session.execute(
        delete(PlatformPeriodMetric).where(
            PlatformPeriodMetric.item_id == "1003",
            PlatformPeriodMetric.dataset.in_(("product_period", "item_by_source_period")),
        )
    )


async def _no_ads_product_without_order(session, shop_id) -> None:
    await _no_ads(session, shop_id)
    await _product_without_order(session, shop_id)


async def _product_with_orders_and_no_line(session, shop_id) -> None:
    """Product 1003's order lines are missing while its totals report orders."""
    await session.execute(delete(LINES).where(LINES.sku == "T1"))


CASES = {
    "full": _full,
    "no-current-orders": _no_current_orders,
    "every-order-unknown": _every_order_unknown,
    "unknown-affiliate-line": _unknown_affiliate_line,
    "no-ads": _no_ads,
    "previous-ads-unread": _previous_ads_unread,
    "product-without-order": _product_without_order,
    "no-ads-product-without-order": _no_ads_product_without_order,
    "product-with-orders-no-line": _product_with_orders_and_no_line,
}


async def _shop(session, case: str):
    shop_id = (await seed_shopee_shop(session, materialized=False)).shop_id
    await CASES[case](session, shop_id)
    await materialize.backfill_shop(session, shop_id)
    return shop_id


async def _screen(session, shop_id, product_id: str | None = None, platform: str = "shopee"):
    body = await channel_split.channel_split(
        session, shop_id, period="custom", start=CUR_START, end=CUR_END, product_id=product_id,
        platform=platform,
    )  # fmt: skip
    return body["kpis"], body["kpis_prev"]


async def _export(session, shop_id, product_id: str | None = None) -> tq.TongQuanData:
    return await collect_tong_quan(
        session, shop_id, shop_name="Mẫu", now=NOW, period="custom", start=CUR_START,
        end=CUR_END, product_id=product_id,
    )  # fmt: skip


def _four(kpis) -> tuple:
    return tuple(kpis[key] for key in FIGURES)


def _of(fig: tq.Figures) -> tuple:
    return fig.ads_cost, fig.aff_cost, fig.offer_cost, tq.cost_of(fig)


def _same(got: tuple, want: tuple, where: object) -> None:
    for key, a, b in zip(FIGURES, got, want, strict=True):
        if b is None or a is None:
            assert a is None and b is None, (where, key, a, b)
        else:
            assert a == pytest.approx(b, abs=1), (where, key, a, b)


# -- S1: an unknown part leaves Chi phí marketing unknown ------------------------------------


def test_the_screen_never_shows_a_partial_marketing_cost():
    from decimal import Decimal as D

    for parts in ((D(5), None, D(1)), (None, D(2), D(1)), (D(5), D(2), None), (D(5), None, None)):
        assert channel_split.kpis_of(D(1), D(1), D(1), *parts)["cost_marketing"] is None, parts
    assert channel_split.kpis_of(D(1), D(1), D(1), D(0), D(0), D(0))["cost_marketing"] == 0
    assert channel_split.kpis_of(D(1), D(1), D(1), D(5), D(0), D(2))["cost_marketing"] == 7


async def test_a_period_without_order_lines_has_no_marketing_cost(session, ungated_profit):
    now, prev = await _screen(session, await _shop(session, "no-current-orders"))
    assert now["cost_ads"] > 0
    assert (now["cost_affiliate"], now["cost_offers"], now["cost_marketing"]) == (None, None, None)
    assert prev["cost_marketing"] is not None  # the previous period has its three parts


@pytest.mark.parametrize("pid", [None, "1001"], ids=["shop", "product"])
async def test_an_affiliate_line_with_an_unknown_commission_leaves_the_cost_unknown(
    session, ungated_profit, pid
):
    now, _prev = await _screen(session, await _shop(session, "unknown-affiliate-line"), pid)
    assert now["cost_affiliate"] is None and now["cost_marketing"] is None
    assert now["cost_ads"] > 0 and now["cost_offers"] is not None


# -- S2: the true zeros ----------------------------------------------------------------------


@pytest.mark.parametrize("pid", [None, "1001", "1002"], ids=["shop", "G1", "N1"])
async def test_a_scope_with_no_affiliate_line_has_zero_affiliate_cost(session, ungated_profit, pid):
    now, prev = await _screen(session, await _shop(session, "full"), pid)
    assert prev["cost_affiliate"] == 0  # no line of the previous period is affiliate-marked
    assert prev["cost_marketing"] == pytest.approx(prev["cost_ads"] + prev["cost_offers"], abs=1)
    if pid == "1002":
        assert now["cost_affiliate"] == 0


@pytest.mark.parametrize("pid", [None, "1001", "1003"], ids=["shop", "product", "quiet-product"])
async def test_a_shop_that_runs_no_ads_has_zero_ad_cost(session, ungated_profit, pid):
    now, prev = await _screen(session, await _shop(session, "no-ads-product-without-order"), pid)
    assert now["cost_ads"] == 0
    assert prev["cost_ads"] == 0
    assert now["cost_marketing"] is not None


async def test_a_product_with_no_order_in_a_covered_period_has_no_order_costs(
    session, ungated_profit
):
    now, _prev = await _screen(session, await _shop(session, "product-without-order"), "1003")
    assert _four(now) == (15_000, 0, 0, 15_000)


async def test_a_product_with_orders_and_no_order_line_keeps_them_unknown(session, ungated_profit):
    now, _prev = await _screen(session, await _shop(session, "product-with-orders-no-line"), "1003")
    assert (now["cost_affiliate"], now["cost_offers"], now["cost_marketing"]) == (None, None, None)


@pytest.mark.parametrize("pid", [None, "1001"], ids=["shop", "product"])
async def test_ads_that_were_not_read_are_unknown_not_zero(session, ungated_profit, pid):
    now, prev = await _screen(session, await _shop(session, "previous-ads-unread"), pid)
    assert now["cost_ads"] > 0
    assert prev["cost_ads"] is None and prev["cost_marketing"] is None


async def test_unread_ads_leave_the_total_cost_profit_and_ratios_as_they_were(
    session, ungated_profit
):
    """Only the four marketing figures follow the rule: Tổng chi phí, ROI and the margins keep
    the ladder's own figures (the ads of an unread period count as before)."""
    _now, prev = await _screen(session, await _shop(session, "previous-ads-unread"))
    assert prev["cost_total"] == pytest.approx(
        sum(
            prev[k] or 0
            for k in ("cost_cogs", "cost_packaging", "cost_fees", "cost_shipping", "cost_offers",
                      "cost_other")
        ),
        abs=2,
    )  # fmt: skip


async def test_a_tiktok_shop_gets_no_shopee_zero(session, ungated_profit):
    """The true zeros are the Shopee order lines' (their affiliate mark, their ads report): on
    TikTok a missing figure stays unknown."""
    _now, prev = await _screen(session, await _shop(session, "full"), platform="tiktok")
    assert prev["cost_affiliate"] is None and prev["cost_marketing"] is None


# -- S3: the screen and the workbook show the same figures -----------------------------------


@pytest.mark.parametrize("case", sorted(CASES))
async def test_the_screen_and_the_excel_show_the_same_four_cost_figures(
    session, ungated_profit, case
):
    shop_id = await _shop(session, case)
    data = await _export(session, shop_id)
    now, prev = await _screen(session, shop_id)
    _same(_four(now), _of(data.now), (case, "shop", "now"))
    _same(_four(prev), _of(data.prev), (case, "shop", "prev"))
    wb = tq.build(data)
    values = _values(wb)
    for key in FIGURES:
        for column, kpis in ((NOW_COLUMN, now), (PREV_COLUMN, prev)):
            shown = _shown(wb, values, tq.SHEET_OVERVIEW, tq.OV[OVERVIEW_ROW[key]], column)
            if kpis[key] is None:
                assert shown == DASH, (case, key, column, shown)
            else:
                assert shown == pytest.approx(kpis[key], abs=1), (case, key, column)
    products = {p.product_id: p for p in data.products}
    assert set(ITEMS) <= set(products)
    for pid in ITEMS:
        now, prev = await _screen(session, shop_id, pid)
        _same(_four(now), _of(products[pid].now), (case, pid, "now"))
        _same(_four(prev), _of(products[pid].prev), (case, pid, "prev"))
        one = await _export(session, shop_id, pid)
        _same(_four(now), _of(one.now), (case, pid, "product file now"))
        _same(_four(prev), _of(one.prev), (case, pid, "product file prev"))


# -- the profit sheet ------------------------------------------------------------------------


def test_the_profit_sheet_shows_unknown_offers_as_a_dash():
    bridge = ProfitBridge(
        gmv=1_000_000, orders=10, lost_gmv=0, lost_orders=0, pending_gmv=0, pending_orders=0,
        refund_gmv=0, refund_orders=0, refunds_in_gmv=False, paid_success=850_000,
        success_orders=9, offers=50_000, payout=None, payout_orders=0, known_orders=0,
        unknown_orders=0,
        known_gmv_share_pct=0.0, revenue=0, vat_output=0, fees=0, fees_real_pct=0.0, cogs=0,
        cogs_real_pct=0.0, packaging=0, packaging_real_pct=0.0, commission=0, shipping_other=0,
        ads=None, ads_no_order_days=0, other_marketing=0, profit=None, margin_pct=None,
    )  # fmt: skip
    data = _data()
    data.now = replace(data.now, offer_cost=None)
    data.bridge = bridge
    ws = tq.build(data)[tq.SHEET_PROFIT]
    row = next(
        r for r in range(1, ws.max_row + 1)
        if str(ws.cell(r, 1).value).startswith("Ưu đãi của shop")
    )  # fmt: skip
    assert ws.cell(row, 2).value == DASH
