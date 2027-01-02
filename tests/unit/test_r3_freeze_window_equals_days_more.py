"""R3 freeze test, wider coverage (spec E4 / D482 pt 3; ledger GAP-e4-freeze-test-coverage-r1).

The rule: for every additive (summable) metric the value a window read returns equals the sum of
that metric's stored gold day rows over the window; a rate (AOV, ROAS, CTR, CTOR, margin) equals
the rate of the summed components, never an average of daily rates. Every expected value below is
a direct ORM sum of stored day rows (never ``window_sum``), compared with a real read:

====================  ==========================================  ================================
registry id           window read (what the dashboard calls)      stored day column(s)
====================  ==========================================  ================================
gmv, orders           channel_split kpis / overview shop_metrics  shop_metrics_daily gmv, orders
units, views, clicks  overview shop_metrics; gold_reads           units, views, product_clicks
cost_ads              channel_split kpis; overview ad_spend       ads_spend
placed_ad_gmv         gold_reads.read_window                      ads_gmv
profit                channel_split kpis; overview                profit
cost_cogs/_packaging  channel_split kpis                          cogs, packaging
cost_fees/_shipping   channel_split kpis                          fees, shipping_net
cost_affiliate        channel_split kpis; gold_reads              affiliate_commission
cost_offers           channel_split kpis                          offer_promo+voucher+combo
cost_offer_voucher    gold_reads.read_window                      offer_voucher
cost_other            channel_split kpis                          other_marketing (NULL = 0)
gross_profit          channel_split kpis                          net_revenue_known-cogs-packaging
contribution          channel_split kpis                          gross_profit-fees-shipping_net
cost_total            channel_split kpis                          cogs+pack+fees+ship+ads+aff+other
cost_marketing        channel_split kpis                          ads+affiliate+offers
per product           gold_reads.read_window (Level.product),     product_metrics_daily gmv, orders,
                      channel_split kpis (product_id)             units, ads_spend, cogs, ...
per channel           channel_split rows                          source_metrics_daily per source
rates                 overview shop_metrics aov/ctr/ctor/roas;    Σ components of the same days
                      channel_split rows ctr/ctor/aov
====================  ==========================================  ================================

Not covered, no stored day path at this tip (ledger GAP-freeze-coverage-22-uncoverable): the 3
KOL ids, the 10 Flash Sale ids and the 5 voucher ids have no gold day column and no window read
from a table;
``metrics/promo_rows.py`` is a pure helper no service calls, and ``discounts.py`` line 16 says no
window view reads ``voucher_daily``. Cancelled / refund / in-transit / delivered_revenue / payout
have no read path that returns the window figure (the stored detail keys feed ``outcomes`` only).

The ``session`` fixture is SQLite. Invented figures only; a TikTok synthetic shop is in the last
section. ``KNOWN_GAPS`` lists the cases where the product's window value differs from the sum of
its days: each is a strict ``xfail`` (the test fails when the gap closes, so the entry is removed).
"""

from __future__ import annotations

from collections import defaultdict
from datetime import date
from decimal import Decimal as D
from typing import Any

import pytest
from sqlalchemy import select

from juli_backend.models.shopee_metrics import (
    RESIDUAL_ITEM,
)
from juli_backend.models.shopee_metrics import (
    ShopeeProductMetricsDaily as ProductDay,
)
from juli_backend.models.shopee_metrics import ShopeeShopMetricsDaily as Day
from juli_backend.models.shopee_metrics import ShopeeSourceMetricsDaily as SourceDay
from juli_backend.models.shopee_profit import ShopeeOrderLine as OrderLine
from juli_backend.services.analytics_agent import gold_reads
from juli_backend.services.metrics.registry import Level, Platform
from juli_backend.services.shopee_analytics import channel_split, materialize, queries
from juli_backend.services.shopee_analytics.stored import ORDER_TYPE
from tests.support.shopee_analytics import CUR_END, CUR_START, seed_shopee_shop
from tests.unit.test_w3_t1_tiktok_layer4 import D1 as TT_D1
from tests.unit.test_w3_t1_tiktok_layer4 import D4 as TT_D4
from tests.unit.test_w3_t1_tiktok_layer4 import seed_tiktok_shop

pytestmark = [pytest.mark.usefixtures("ungated_profit"), pytest.mark.timeout(180)]

#: case id -> why the product's window value differs from the sum of its stored days
KNOWN_GAPS: dict[str, str] = {
    "channel_organic_live_views": (
        "ledger GAP-freeze-organic-live-zero-vs-null: "
        "the stored LIVE source day rows state views NULL (no traffic table row); the dashboard's "
        "organic_live row shows 0 (7 days stored NULL, window shows 0)"
    ),
    "channel_organic_live_clicks": (
        "ledger GAP-freeze-organic-live-zero-vs-null: "
        "as organic_live views: the stored clicks are NULL on all 7 days, the row shows 0"
    ),
    "tiktok_kpi_cost_affiliate": (
        "ledger GAP-freeze-tiktok-cost-affiliate-none: "
        "TikTok: the 4 stored days state affiliate_commission 0.00 (sum 0); the window kpi is None"
    ),
    "tiktok_kpi_gross_profit": (
        "TikTok: the days state net_revenue_known 570000 - cogs 190000 - packaging 0 = 380000; "
        "the window kpi is None (R1 WITHHELD_KPIS blanks it with profit; ledger "
        "GAP-gross-contribution-withheld-untraced)"
    ),
    "tiktok_kpi_contribution": (
        "TikTok: days give 380000 - fees 55500 - shipping 0 = 324500; the window kpi is None "
        "(same R1 blanking as gross_profit; ledger GAP-gross-contribution-withheld-untraced)"
    ),
    "tiktok_overview_views": (
        "ledger GAP-freeze-tiktok-overview-views-clicks: "
        "TikTok: the 4 stored shop days sum views 8000 (A-34 totals; the totals-only day has no "
        "source rows); the overview window shows 4600 (the source rows' sum)"
    ),
    "tiktok_overview_clicks": (
        "ledger GAP-freeze-tiktok-overview-views-clicks: "
        "TikTok: the stored shop days sum product_clicks 400; the overview window shows 230 "
        "(the source rows' sum)"
    ),
    "tiktok_product_p1_gmv": (
        "ledger GAP-freeze-tiktok-product-gmv: "
        "TikTok product p1: the stored product days sum gmv 1200000 (A-34 totals); the product "
        "scope kpi shows 570000 (the whole shop's order-line GMV)"
    ),
    "tiktok_product_p2_gmv": (
        "ledger GAP-freeze-tiktok-product-gmv: "
        "TikTok product p2: the stored product days sum gmv 900000; the product scope kpi shows "
        "270000 (order-line GMV)"
    ),
}

ONE = D(1)
PCT = D("0.01")
#: TikTok kpi cases whose window figure AND day sum are both ``None`` on the seed (the seeded
#: days state no ads spend and no profit): they pin "absent on both sides", not a sum
TIKTOK_KPI_NONE_BY_SEED = frozenset({"tiktok_kpi_cost_ads", "tiktok_kpi_profit"})
RATE = D("0.00001")


def _case(case_id: str, *args: Any) -> Any:
    """One parametrized case; a case named in ``KNOWN_GAPS`` is a strict xfail."""
    marks = (
        [pytest.mark.xfail(strict=True, raises=AssertionError, reason=KNOWN_GAPS[case_id])]
        if case_id in KNOWN_GAPS
        else []
    )
    return pytest.param(case_id, *args, id=case_id, marks=marks)


def _dec(value: Any) -> D | None:
    return None if value is None else D(str(value))


def _off(actual: Any, expected: D | None, *, both_none_ok: bool = False) -> D:
    """How far the window figure is from the sum of its days: infinite when either side is
    absent (a number against None never passes, and neither does None against None, which
    proves nothing, unless the case says ``both_none_ok``), else the absolute difference."""
    if actual is None and expected is None and both_none_ok:
        return D(0)
    if actual is None or expected is None:
        return D("Infinity")
    return abs(D(str(actual)) - expected)


def _total(rows: list[Any], *cols: str) -> D | None:
    vals = [_dec(getattr(r, c)) for r in rows for c in cols if getattr(r, c) is not None]
    return sum(vals, D(0)) if vals else None


def _minus(a: D | None, *rest: D | None) -> D | None:
    if a is None:
        return None
    return a - sum((r or D(0) for r in rest), D(0))


def _div(a: D | None, b: D | None) -> D | None:
    return None if a is None or not b else a / b


def _uneven(rows: list[Any], cols: tuple[str, ...]) -> None:
    """Make the days differ (a column's factor changes by day and by column), so a rate of sums
    and an average of daily rates are not the same number; ``None`` stays ``None``."""
    ordered = sorted(rows, key=lambda r: r.day)
    for i, row in enumerate(ordered):
        for k, col in enumerate(cols):
            value = getattr(row, col)
            if value is not None:
                factor = 1 + (i * (k + 2)) % 5
                setattr(row, col, int(value * factor) if isinstance(value, int) else value * factor)


Span = tuple[date, date]
SHOPEE_SPAN: Span = (CUR_START, CUR_END)


async def _shop_days(session, shop_id, span: Span = SHOPEE_SPAN) -> list[Day]:
    """The stored confirmed shop days of the span that have order data (what a window sums)."""
    stmt = select(Day).where(
        Day.shop_id == shop_id,
        Day.order_type == ORDER_TYPE,
        Day.day >= span[0],
        Day.day <= span[1],
        Day.orders.is_not(None),
    )
    return list((await session.execute(stmt)).scalars().all())


async def _product_days(
    session, shop_id, *, item: str | None = None, span: Span = SHOPEE_SPAN
) -> list[ProductDay]:
    shop_days = {r.day for r in await _shop_days(session, shop_id, span)}
    stmt = select(ProductDay).where(
        ProductDay.shop_id == shop_id,
        ProductDay.order_type == ORDER_TYPE,
        ProductDay.day >= span[0],
        ProductDay.day <= span[1],
    )
    rows = (await session.execute(stmt)).scalars().all()
    keep = [r for r in rows if r.day in shop_days]
    if item is None:
        return [r for r in keep if r.item_id != RESIDUAL_ITEM and not r.item_id.startswith("sku:")]
    return [r for r in keep if r.item_id == item]


async def _source_days(session, shop_id, span: Span = SHOPEE_SPAN) -> dict[str, list[SourceDay]]:
    shop_days = {r.day for r in await _shop_days(session, shop_id, span)}
    rows = (
        (
            await session.execute(
                select(SourceDay).where(
                    SourceDay.shop_id == shop_id,
                    SourceDay.item_id.is_(None),
                    SourceDay.day >= span[0],
                    SourceDay.day <= span[1],
                )
            )
        )
        .scalars()
        .all()
    )
    out: dict[str, list[SourceDay]] = defaultdict(list)
    for r in rows:
        if r.day in shop_days:
            out[r.source].append(r)
    return out


async def _split(session, shop_id, span: Span = SHOPEE_SPAN, **kw: Any) -> dict[str, Any]:
    return await channel_split.channel_split(
        session, shop_id, period="custom", start=span[0], end=span[1], **kw
    )


async def _kpis(session, shop_id, span: Span = SHOPEE_SPAN, **kw: Any) -> dict[str, Any]:
    return (await _split(session, shop_id, span, **kw))["kpis"]


async def _rows_of(
    session, shop_id, span: Span = SHOPEE_SPAN, **kw: Any
) -> dict[str, dict[str, Any]]:
    return {r["key"]: r for r in (await _split(session, shop_id, span, **kw))["rows"]}


async def _shop_metrics(
    session, shop_id, span: Span = SHOPEE_SPAN, platform: str = "shopee"
) -> dict[str, Any]:
    ov = await queries.overview(
        session, shop_id, period="custom", start=span[0], end=span[1], platform=platform
    )
    return ov["shop_metrics"]


# ---------------------------------------------------------------- (a) more shop-level metrics


def _derived_levels(rows: list[Day]) -> dict[str, D | None]:
    """The ladder levels of the registry formulas, evaluated over the summed day columns."""
    nrk, cogs, pack = (_total(rows, c) for c in ("net_revenue_known", "cogs", "packaging"))
    fees, ship = _total(rows, "fees"), _total(rows, "shipping_net")
    ads, aff = _total(rows, "ads_spend"), _total(rows, "affiliate_commission")
    offers = _total(rows, "offer_promo", "offer_voucher", "offer_combo")
    other = _total(rows, "other_marketing") or D(0)  # no writer: a day with orders states 0
    gross = _minus(nrk, cogs, pack)
    costs = [v or D(0) for v in (cogs, pack, fees, ship, ads, aff)]
    return {
        "cost_other": other,
        "gross_profit": gross,
        "contribution": _minus(gross, fees, ship),
        "cost_total": sum(costs, other),
        "cost_marketing": (ads or D(0)) + (aff or D(0)) + (offers or D(0)),
    }


LEVELS = ("cost_other", "gross_profit", "contribution", "cost_total", "cost_marketing")


@pytest.mark.parametrize("case_id,key", [_case(f"kpi_{k}", k) for k in LEVELS])
async def test_derived_ladder_level_of_the_window_is_the_sum_of_its_day_components(
    session, case_id, key
):
    seeded = await seed_shopee_shop(session, rules=True)
    kpis = await _kpis(session, seeded.shop_id)
    rows = await _shop_days(session, seeded.shop_id)
    assert len(rows) == 7
    expected = _derived_levels(rows)[key]
    assert _off(kpis[key], expected) <= ONE, (key, kpis[key], expected)


@pytest.mark.parametrize("case_id", ["kpi_roi"])
async def test_roi_is_profit_over_the_summed_total_cost(session, case_id):
    seeded = await seed_shopee_shop(session, rules=True)
    kpis = await _kpis(session, seeded.shop_id)
    rows = await _shop_days(session, seeded.shop_id)
    expected = _div(_total(rows, "profit"), _derived_levels(rows)["cost_total"])
    assert _off(kpis["roi"], expected) <= RATE, (kpis["roi"], expected)


SHOP_COLUMN = {
    "gmv": "gmv",
    "orders": "orders",
    "units": "units",
    "views": "views",
    "clicks": "product_clicks",
    "cost_ads": "ads_spend",
    "placed_ad_gmv": "ads_gmv",
    "cost_offer_voucher": "offer_voucher",
    "cost_affiliate": "affiliate_commission",
}


@pytest.mark.parametrize("case_id,key", [_case(f"gold_shop_{m}", m) for m in SHOP_COLUMN])
async def test_gold_read_of_a_shop_window_is_the_sum_of_its_uneven_days(session, case_id, key):
    seeded = await seed_shopee_shop(session, rules=True)
    sid = seeded.shop_id
    _uneven(await _shop_days(session, sid), tuple(SHOP_COLUMN.values()))
    await session.flush()
    session.expunge_all()
    scope = gold_reads.ReadScope(sid, Platform.shopee, None)
    got = await gold_reads.read_window(
        session, [key], gold_reads.ReadWindow(CUR_START, CUR_END), scope
    )
    expected = _total(await _shop_days(session, sid), SHOP_COLUMN[key])
    assert _off(got[key].value, expected) <= ONE, (key, got[key].value, expected)
    assert got[key].days_with_data == 7


# ------------------------------------------------------------------------ (c) per product

PRODUCT_COLUMN = {
    "gmv": "gmv",
    "orders": "orders",
    "units": "units",
    "cost_ads": "ads_spend",
    "cost_offer_voucher": "offer_voucher",
    "cost_affiliate": "affiliate_commission",
}
ITEMS = ("1001", "1002", "1003", None)  # None = the whole shop's product rows (no residual)


@pytest.mark.parametrize(
    "case_id,item,key",
    [_case(f"gold_product_{i or 'all'}_{m}", i, m) for i in ITEMS for m in PRODUCT_COLUMN],
)
async def test_gold_read_of_a_product_window_is_the_sum_of_that_products_days(
    session, case_id, item, key
):
    seeded = await seed_shopee_shop(session, rules=True)
    sid = seeded.shop_id
    _uneven(await _product_days(session, sid), tuple(PRODUCT_COLUMN.values()))
    await session.flush()
    session.expunge_all()
    scope = gold_reads.ReadScope(sid, Platform.shopee, None, Level.product, item)
    got = await gold_reads.read_window(
        session, [key], gold_reads.ReadWindow(CUR_START, CUR_END), scope
    )
    expected = _total(await _product_days(session, sid, item=item), PRODUCT_COLUMN[key])
    assert _off(got[key].value, expected) <= ONE, (key, item, got[key].value, expected)


PRODUCT_KPI = {
    "gmv": ("gmv",),
    "cost_ads": ("ads_spend",),
    "cost_cogs": ("cogs",),
    "cost_packaging": ("packaging",),
    "cost_fees": ("fees",),
    "cost_shipping": ("shipping_net",),
    "cost_affiliate": ("affiliate_commission",),
    "cost_offers": ("offer_promo", "offer_voucher", "offer_combo"),
    "profit": ("profit",),
}


@pytest.mark.parametrize(
    "case_id,item,key",
    [_case(f"kpi_product_{i}_{m}", i, m) for i in ("1001", "1002") for m in PRODUCT_KPI],
)
async def test_product_scope_kpi_of_the_dashboard_is_the_sum_of_that_products_days(
    session, case_id, item, key
):
    seeded = await seed_shopee_shop(session, rules=True)
    sid = seeded.shop_id
    kpis = await _kpis(session, sid, product_id=item)
    expected = _total(await _product_days(session, sid, item=item), *PRODUCT_KPI[key])
    assert _off(kpis[key], expected) <= ONE, (key, item, kpis[key], expected)


# ------------------------------------------------------------------------ (b) per channel

#: channel_split row key -> (source row it is the window of, the cells and their source columns)
CHANNEL_ROWS = {
    "organic_shop": ("trang_shop", ("gmv", "orders", "views", "clicks")),
    "organic_video": ("video", ("gmv", "orders", "views", "clicks")),
    "organic_live": ("live", ("gmv", "orders", "views", "clicks")),
    # v11 rule 9 (D696): TTLK đơn / GMV are the flagged order lines (test below); the traffic
    # report's lien_ket keeps only the funnel-only clicks
    "affiliate": ("lien_ket", ("clicks",)),
}
SOURCE_COLS = ("gmv", "orders", "views", "clicks")
TRAFFIC = ("clicks", "views")


@pytest.mark.parametrize(
    "case_id,row_key,cell",
    [
        _case(f"channel_{row}_{cell}", row, cell)
        for row, (_src, cells) in CHANNEL_ROWS.items()
        for cell in cells
    ],
)
async def test_channel_row_is_the_sum_of_its_source_days(session, case_id, row_key, cell):
    seeded = await seed_shopee_shop(session, rules=True)
    sid = seeded.shop_id
    for rows in (await _source_days(session, sid)).values():
        _uneven(rows, TRAFFIC)  # gmv / đơn of a source are reconciled to the shop day: not moved
    await session.flush()
    session.expunge_all()
    source = CHANNEL_ROWS[row_key][0]
    body = await _rows_of(session, sid)
    expected = _total((await _source_days(session, sid))[source], cell)
    assert _off(body[row_key][cell], expected) <= ONE, (
        row_key,
        cell,
        body[row_key][cell],
        expected,
    )


async def _flagged(session, shop_id, span: Span = SHOPEE_SPAN) -> tuple[D, D]:
    """(GMV, đơn) of the window's flagged affiliate lines, read from the stored order lines on
    their own (not through the code under test): not cancelled, placed in the window."""
    lines = (
        (
            await session.execute(
                select(OrderLine).where(
                    OrderLine.shop_id == shop_id,
                    OrderLine.affiliate.is_(True),
                    OrderLine.status != "cancelled",
                )
            )
        )
        .scalars()
        .all()
    )
    lines = [ln for ln in lines if span[0] <= ln.ordered_at.date() <= span[1]]
    return sum((ln.deal_price * ln.qty for ln in lines), D(0)), D(
        len({ln.order_ref for ln in lines})
    )


@pytest.mark.parametrize(
    "case_id,cell", [_case(f"channel_affiliate_lines_{c}", c) for c in ("gmv", "orders")]
)
async def test_affiliate_row_is_the_flagged_order_lines(session, case_id, cell):
    """v11 rule 9 (D696): TTLK đơn / GMV = the flagged order lines, never the traffic report."""
    seeded = await seed_shopee_shop(session, rules=True)
    body = await _rows_of(session, seeded.shop_id)
    gmv, orders = await _flagged(session, seeded.shop_id)
    expected = {"gmv": gmv, "orders": orders}[cell]
    assert expected > 0  # the seed has a flagged line, so the check is not vacuous
    assert _off(body["affiliate"][cell], expected) <= ONE, (cell, body["affiliate"][cell], expected)


@pytest.mark.parametrize(
    "case_id,row_key,cell",
    [_case(f"channel_ads_{c}", "ads", c) for c in ("gmv", "orders", "views", "clicks")],
)
async def test_ads_channel_row_is_the_sum_of_the_ads_overlay_days(session, case_id, row_key, cell):
    seeded = await seed_shopee_shop(session, rules=True)
    sid = seeded.shop_id
    body = await _rows_of(session, sid)
    card = (await _source_days(session, sid))["the_san_pham_khac"]
    expected = _total(card, f"ads_{cell}")
    assert _off(body["ads"][cell], expected) <= ONE, (cell, body["ads"][cell], expected)


@pytest.mark.parametrize(
    "case_id,cell", [_case(f"channel_organic_card_{c}", c) for c in SOURCE_COLS]
)
async def test_organic_card_row_is_card_plus_residual_minus_ads_summed_over_days(
    session, case_id, cell
):
    seeded = await seed_shopee_shop(session, rules=True)
    sid = seeded.shop_id
    body = await _rows_of(session, sid)
    sources = await _source_days(session, sid)
    card, gap = sources["the_san_pham_khac"], sources.get("chenh_lech_nguon", [])
    if cell in ("gmv", "orders"):
        # (2c option A): with stored channel days the Organic parent is the one-calc figure and
        # Thẻ sản phẩm is its rest after the report's Trang shop, Video and LIVE (never < 0)
        others = sum(
            (_total(sources.get(s, []), cell) or D(0) for s in ("trang_shop", "video", "live")),
            D(0),
        )
        expected = max(D(str(body["organic"][cell])) - others, D(0))
        assert others > 0  # the report's sub-rows carry figures, so the rest is not the parent
        assert _off(body["organic_card"][cell], expected) <= ONE, (
            cell,
            body["organic_card"][cell],
            expected,
        )
        return
    if cell in ("views", "clicks"):
        gap = []  # the residual row carries no traffic
    ads_col = f"ads_{cell}"
    expected = sum(
        (max(D(0), _total([r], cell) - (_total([r], ads_col) or D(0))) for r in card),
        D(0),
    ) + sum((_total([g], cell) or D(0) for g in gap), D(0))
    assert _off(body["organic_card"][cell], expected) <= ONE, (
        cell,
        body["organic_card"][cell],
        expected,
    )


@pytest.mark.parametrize(
    "case_id,cell", [_case(f"channel_organic_{c}", c) for c in ("gmv", "orders", "views", "clicks")]
)
async def test_organic_parent_row_is_the_sum_of_its_children(session, case_id, cell):
    seeded = await seed_shopee_shop(session, rules=True)
    body = await _rows_of(session, seeded.shop_id)
    kids = [
        body[k][cell] for k in ("organic_card", "organic_shop", "organic_video", "organic_live")
    ]
    expected = (
        sum((D(str(v)) for v in kids if v is not None), D(0))
        if any(v is not None for v in kids)
        else None
    )
    assert _off(body["organic"][cell], expected) <= ONE, (cell, body["organic"][cell], expected)


@pytest.mark.parametrize(
    "case_id,row_key",
    [_case(f"channel_rates_{r}", r) for r in ("organic_shop", "organic_video", "affiliate")],
)
async def test_channel_rates_are_rates_of_the_summed_source_days(session, case_id, row_key):
    seeded = await seed_shopee_shop(session, rules=True)
    sid = seeded.shop_id
    for rows in (await _source_days(session, sid)).values():
        _uneven(rows, TRAFFIC)
    await session.flush()
    session.expunge_all()
    row = (await _rows_of(session, sid))[row_key]
    days = (await _source_days(session, sid))[CHANNEL_ROWS[row_key][0]]
    gmv, orders = _total(days, "gmv"), _total(days, "orders")
    views, clicks = _total(days, "views"), _total(days, "clicks")
    if row_key == "affiliate":  # v11 rule 9: TTLK đơn / GMV are the flagged lines
        gmv, orders = await _flagged(session, sid)
    assert _off(row["aov"], _div(gmv, orders)) <= ONE, (row["aov"], _div(gmv, orders))
    if row_key == "affiliate":  # (2d): flagged đơn over the report's clicks mixes two bases
        assert row["ctor"] is None, row["ctor"]
    else:
        assert _off(row["ctor"], _div(orders, clicks)) <= RATE, (row["ctor"], _div(orders, clicks))
    if row_key != "affiliate":  # Tiếp thị liên kết shows no views by rule (channel_split docstring)
        assert _off(row["ctr"], _div(clicks, views)) <= RATE, (row["ctr"], _div(clicks, views))
        daily = [_div(_total([d], "clicks"), _total([d], "views")) for d in days]
        mean_daily = sum((v for v in daily if v is not None), D(0)) / len(daily)
        assert abs(mean_daily - _div(clicks, views)) > RATE  # a mean of rates would fail


# ------------------------------------------------------------------------------- (e) rates

SHOP_RATE_COLUMNS = ("gmv", "orders", "ads_spend", "ads_gmv")


@pytest.mark.parametrize(
    "case_id,key", [_case(f"rate_{m}", m) for m in ("aov", "ctr", "ctor", "roas")]
)
async def test_shop_rates_are_rates_of_the_summed_days_not_means_of_daily_rates(
    session, case_id, key
):
    seeded = await seed_shopee_shop(session, rules=True)
    sid = seeded.shop_id
    _uneven(await _shop_days(session, sid), SHOP_RATE_COLUMNS)
    for rows in (await _source_days(session, sid)).values():
        _uneven(rows, TRAFFIC)
    await session.flush()
    session.expunge_all()
    rows = await _shop_days(session, sid)
    metrics = await _shop_metrics(session, sid)
    gmv, orders = _total(rows, "gmv"), _total(rows, "orders")
    traffic = [r for src in (await _source_days(session, sid)).values() for r in src]
    views, clicks = _total(traffic, "views"), _total(traffic, "clicks")  # the funnel's own base
    spend, ads_gmv = _total(rows, "ads_spend"), _total(rows, "ads_gmv")
    shown = {
        "aov": (metrics["aov"], _div(gmv, orders), ONE),
        "ctr": (metrics["ctr"], _div(clicks, views), RATE),
        "ctor": (metrics["ctor"], _div(orders, clicks), RATE),
        "roas": (metrics["ads_roas_placed"], _div(ads_gmv, spend), PCT),
    }[key]
    assert _off(shown[0], shown[1]) <= shown[2], (key, shown)

    def on(day: Any) -> list[Any]:
        return [r for r in traffic if r.day == day]

    daily = {
        "aov": [_div(_total([r], "gmv"), _total([r], "orders")) for r in rows],
        "ctr": [_div(_total(on(r.day), "clicks"), _total(on(r.day), "views")) for r in rows],
        "ctor": [_div(_total([r], "orders"), _total(on(r.day), "clicks")) for r in rows],
        "roas": [_div(_total([r], "ads_gmv"), _total([r], "ads_spend")) for r in rows],
    }[key]
    mean = sum((v for v in daily if v is not None), D(0)) / len(daily)
    assert abs(mean - shown[1]) > shown[2]  # the days differ, so a mean of rates would fail


OVERVIEW_ADDITIVE = {
    "gmv": "gmv",
    "orders": "orders",
    "units": "units",
    "views": "views",
    "clicks": "product_clicks",
    "ad_spend": "ads_spend",
    "profit": "profit",
}


@pytest.mark.parametrize("case_id,key", [_case(f"overview_{m}", m) for m in OVERVIEW_ADDITIVE])
async def test_overview_additive_figure_is_the_sum_of_the_stored_shop_days(session, case_id, key):
    seeded = await seed_shopee_shop(session, rules=True)
    metrics = await _shop_metrics(session, seeded.shop_id)
    expected = _total(await _shop_days(session, seeded.shop_id), OVERVIEW_ADDITIVE[key])
    assert _off(metrics[key], expected) <= ONE, (key, metrics[key], expected)


# --------------------------------------------------------------------------- (d) TikTok shop
# One synthetic TikTok shop (``test_w3_t1_tiktok_layer4``: 2 products, 4 days, A-34 channel
# blocks on one day, totals-only on one, order lines only, all-zero analytics) read through the
# same window paths with ``platform="tiktok"``. Stored day tables are the shop / product / source
# rows ``materialize.backfill_shop`` writes; a TikTok profit is withheld by rule (no ads spend
# source), so profit / gross_profit / contribution / margins are compared as the days state them.

TT_SPAN: Span = (TT_D1, TT_D4)
TIKTOK_KPI = {
    "gmv": ("gmv",),
    "orders": ("orders",),
    "cost_cogs": ("cogs",),
    "cost_packaging": ("packaging",),
    "cost_fees": ("fees",),
    "cost_shipping": ("shipping_net",),
    "cost_ads": ("ads_spend",),
    "cost_affiliate": ("affiliate_commission",),
    "cost_offers": ("offer_promo", "offer_voucher", "offer_combo"),
    "profit": ("profit",),
}


async def _tiktok(session) -> Any:
    shop = await seed_tiktok_shop(session)
    await materialize.backfill_shop(session, shop.id)
    await session.flush()
    session.expunge_all()
    return shop


@pytest.mark.parametrize("case_id,key", [_case(f"tiktok_kpi_{k}", k) for k in TIKTOK_KPI])
async def test_tiktok_kpi_of_the_window_is_the_sum_of_its_stored_days(session, case_id, key):
    shop = await _tiktok(session)
    kpis = await _kpis(session, shop.id, TT_SPAN, platform="tiktok")
    rows = await _shop_days(session, shop.id, TT_SPAN)
    assert len(rows) == 4
    expected = _total(rows, *TIKTOK_KPI[key])
    none_ok = case_id in TIKTOK_KPI_NONE_BY_SEED
    assert _off(kpis[key], expected, both_none_ok=none_ok) <= ONE, (key, kpis[key], expected)


@pytest.mark.parametrize(
    "case_id,key", [_case(f"tiktok_kpi_{k}", k) for k in ("gross_profit", "contribution")]
)
async def test_tiktok_ladder_level_is_the_sum_of_its_day_components(session, case_id, key):
    shop = await _tiktok(session)
    kpis = await _kpis(session, shop.id, TT_SPAN, platform="tiktok")
    levels = _derived_levels(await _shop_days(session, shop.id, TT_SPAN))
    assert _off(kpis[key], levels[key]) <= ONE, (key, kpis[key], levels[key])


async def test_tiktok_total_cost_is_the_sum_of_its_day_costs(session):
    shop = await _tiktok(session)
    kpis = await _kpis(session, shop.id, TT_SPAN, platform="tiktok")
    expected = _derived_levels(await _shop_days(session, shop.id, TT_SPAN))["cost_total"]
    assert _off(kpis["cost_total"], expected) <= ONE, (kpis["cost_total"], expected)


@pytest.mark.parametrize(
    "case_id,key",
    [_case(f"tiktok_overview_{m}", m) for m in ("gmv", "orders", "units", "views", "clicks")],
)
async def test_tiktok_overview_figure_is_the_sum_of_the_stored_shop_days(session, case_id, key):
    shop = await _tiktok(session)
    metrics = await _shop_metrics(session, shop.id, TT_SPAN, "tiktok")
    expected = _total(await _shop_days(session, shop.id, TT_SPAN), OVERVIEW_ADDITIVE[key])
    assert _off(metrics[key], expected) <= ONE, (key, metrics[key], expected)


TT_CHANNEL_ROWS = {
    "organic_card": ("the_san_pham_khac", ("gmv", "orders", "views", "clicks")),
    "organic_shop": ("trang_shop", ("gmv", "views", "clicks")),  # its đơn column is 0 by schema
    "organic_video": ("video", ("gmv", "orders", "views", "clicks")),
    "organic_live": ("live", ("gmv", "orders", "views", "clicks")),
    # rule 9 + rule 8: TikTok lines carry no affiliate flag, so TTLK đơn / GMV read unknown
    # (test below); the traffic report keeps the funnel-only views / clicks
    "affiliate": ("lien_ket", ("views", "clicks")),
    "chenh_lech_nguon": ("chenh_lech_nguon", ("gmv", "orders")),
}


@pytest.mark.parametrize(
    "case_id,row_key,cell",
    [
        _case(f"tiktok_channel_{row}_{cell}", row, cell)
        for row, (_src, cells) in TT_CHANNEL_ROWS.items()
        for cell in cells
    ],
)
async def test_tiktok_channel_row_is_the_sum_of_its_source_days(session, case_id, row_key, cell):
    shop = await _tiktok(session)
    body = await _rows_of(session, shop.id, TT_SPAN, platform="tiktok")
    days = (await _source_days(session, shop.id, TT_SPAN)).get(TT_CHANNEL_ROWS[row_key][0], [])
    if cell in ("views", "clicks"):
        # batch-0102 ruling B: this window has a counted day without the A-34 breakdown, so its
        # traffic is unknown ("—"), never the other days' partial sum
        assert body[row_key][cell] is None, (row_key, cell, body[row_key][cell])
        return
    expected = _total(days, cell)
    assert _off(body[row_key][cell], expected) <= ONE, (
        row_key,
        cell,
        body[row_key][cell],
        expected,
    )


@pytest.mark.parametrize(
    "case_id,cell", [_case(f"tiktok_affiliate_{c}", c) for c in ("gmv", "orders")]
)
async def test_tiktok_affiliate_orders_and_gmv_read_unknown(session, case_id, cell):
    """v11 rules 8 and 9, D693 Q4: no affiliate flag on TikTok lines, so TTLK đơn / GMV are
    unknown, never the traffic report's figure and never 0."""
    shop = await _tiktok(session)
    body = await _rows_of(session, shop.id, TT_SPAN, platform="tiktok")
    lien_ket = (await _source_days(session, shop.id, TT_SPAN)).get("lien_ket", [])
    assert _total(lien_ket, cell), "the traffic report has a TTLK figure, so None is a choice"
    assert body["affiliate"][cell] is None, (cell, body["affiliate"][cell])


@pytest.mark.parametrize(
    "case_id,item,key",
    [_case(f"tiktok_gold_{i}_{m}", i, m) for i in ("p1", "p2") for m in ("gmv", "orders", "units")],
)
async def test_tiktok_gold_read_of_a_product_window_is_the_sum_of_its_days(
    session, case_id, item, key
):
    shop = await _tiktok(session)
    scope = gold_reads.ReadScope(shop.id, Platform.tiktok, None, Level.product, item)
    got = await gold_reads.read_window(session, [key], gold_reads.ReadWindow(*TT_SPAN), scope)
    days = await _product_days(session, shop.id, item=item, span=TT_SPAN)
    expected = _total(days, PRODUCT_COLUMN[key])
    assert _off(got[key].value, expected) <= ONE, (key, item, got[key].value, expected)


@pytest.mark.parametrize(
    "case_id,item,key",
    [
        _case(f"tiktok_product_{i}_{m}", i, m)
        for i in ("p1", "p2")
        for m in ("gmv", "cost_cogs", "cost_fees")
    ],
)
async def test_tiktok_product_scope_kpi_is_the_sum_of_that_products_days(
    session, case_id, item, key
):
    shop = await _tiktok(session)
    kpis = await _kpis(session, shop.id, TT_SPAN, platform="tiktok", product_id=item)
    expected = _total(
        await _product_days(session, shop.id, item=item, span=TT_SPAN), *PRODUCT_KPI[key]
    )
    assert _off(kpis[key], expected) <= ONE, (key, item, kpis[key], expected)


@pytest.mark.parametrize(
    "case_id,key", [_case(f"tiktok_rate_{m}", m) for m in ("aov", "ctr", "ctor")]
)
async def test_tiktok_rates_are_rates_of_the_summed_days(session, case_id, key):
    shop = await _tiktok(session)
    sid = shop.id
    _uneven(await _shop_days(session, sid, TT_SPAN), ("gmv", "orders"))
    for rows in (await _source_days(session, sid, TT_SPAN)).values():
        _uneven(rows, TRAFFIC)
    await session.flush()
    session.expunge_all()
    rows = await _shop_days(session, sid, TT_SPAN)
    traffic = [r for src in (await _source_days(session, sid, TT_SPAN)).values() for r in src]
    metrics = await _shop_metrics(session, sid, TT_SPAN, "tiktok")
    gmv, orders = _total(rows, "gmv"), _total(rows, "orders")
    views, clicks = _total(traffic, "views"), _total(traffic, "clicks")
    expected = {
        "aov": (metrics["aov"], _div(gmv, orders), ONE),
        "ctr": (metrics["ctr"], _div(clicks, views), RATE),
        "ctor": (metrics["ctor"], _div(orders, clicks), RATE),
    }[key]
    assert _off(expected[0], expected[1]) <= expected[2], (key, expected)
    daily = {
        "aov": [_div(_total([r], "gmv"), _total([r], "orders")) for r in rows],
        "ctr": [
            _div(
                _total([t for t in traffic if t.day == r.day], "clicks"),
                _total([t for t in traffic if t.day == r.day], "views"),
            )
            for r in rows
        ],
        "ctor": [
            _div(_total([r], "orders"), _total([t for t in traffic if t.day == r.day], "clicks"))
            for r in rows
        ],
    }[key]
    known = [v for v in daily if v is not None]
    if key == "aov":  # only one TikTok day has traffic rows, so only the AOV days can differ
        assert abs(sum(known, D(0)) / len(known) - expected[1]) > expected[2]  # a mean would fail
