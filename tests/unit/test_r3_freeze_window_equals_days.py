"""R3 freeze test (D482 pt 3, spec v7 §10 E4): window(component) == Σ day(component) over W.

The Tổng quan read path (``channel_split.channel_split``, shop scope, the call the dashboard and
``live_check`` make) is compared with a direct sum of the window's ``shop_metrics_daily`` rows for
every additive component. The second half reproduces the prod shape behind
R3-window-profit-not-day-sum: a stored day whose components differ from what a one-pass window
recompute over the order lines gives (a day built before a settlement or a fee-rate change: the
window then sits thousands of dong away from Σ days although every single day matches). The window
must follow its gold days, never a second calculation. Synthetic shop, invented figures.
"""

from __future__ import annotations

from decimal import Decimal as D
from typing import Any

import pytest
from sqlalchemy import select, update

from juli_backend.models.shopee_metrics import ShopeeShopMetricsDaily as Day
from juli_backend.services.shopee_analytics import channel_split, queries
from juli_backend.services.shopee_analytics.stored import ORDER_TYPE
from tests.support.shopee_analytics import CUR_END, CUR_START, seed_shopee_shop

#: each test seeds and materializes the synthetic shop and reads the full Tổng quan path
pytestmark = [pytest.mark.usefixtures("ungated_profit"), pytest.mark.timeout(180)]

#: kpis key -> the stored day columns it is the window sum of
ADDITIVE = {
    "gmv": ("gmv",),
    "orders": ("orders",),
    "cost_ads": ("ads_spend",),
    "profit": ("profit",),
    "cost_cogs": ("cogs",),
    "cost_packaging": ("packaging",),
    "cost_fees": ("fees",),
    "cost_shipping": ("shipping_net",),
    "cost_affiliate": ("affiliate_commission",),
    "cost_offers": ("offer_promo", "offer_voucher", "offer_combo"),
}


async def _rows(session, shop_id) -> list[Any]:
    return list(
        (
            await session.execute(
                select(Day).where(
                    Day.shop_id == shop_id,
                    Day.order_type == ORDER_TYPE,
                    Day.day >= CUR_START,
                    Day.day <= CUR_END,
                    Day.orders.is_not(None),
                )
            )
        )
        .scalars()
        .all()
    )


def _sum(rows: list[Any], cols: tuple[str, ...]) -> D | None:
    vals = [getattr(r, c) for r in rows for c in cols if getattr(r, c) is not None]
    return sum((D(v) for v in vals), D(0)) if vals else None


async def _kpis(session, shop_id) -> dict[str, Any]:
    body = await channel_split.channel_split(
        session, shop_id, period="custom", start=CUR_START, end=CUR_END
    )
    return body["kpis"]


def _close(a: Any, b: D | None, tol: D = D(1)) -> bool:
    return _gap(a, b) <= tol


def _gap(a: Any, b: D | None) -> D:
    """How far a window figure sits from the sum of its days (0 when both are absent)."""
    if a is None or b is None:
        return D(0) if a is None and b is None else D("Infinity")
    return abs(D(str(a)) - b)


async def test_every_additive_component_of_the_window_is_the_sum_of_its_days(session):
    seeded = await seed_shopee_shop(session, rules=True)
    kpis = await _kpis(session, seeded.shop_id)
    rows = await _rows(session, seeded.shop_id)
    assert len(rows) == 7
    for key, cols in ADDITIVE.items():
        assert _close(kpis[key], _sum(rows, cols)), (key, kpis[key], _sum(rows, cols))


async def test_the_window_follows_a_stored_day_that_differs_from_a_line_recompute(session):
    seeded = await seed_shopee_shop(session, rules=True)
    sid = seeded.shop_id
    day = (await _rows(session, sid))[2]
    # the day as stored before its settlement arrived: fees and the voucher differ from today's
    # lines, so its contribution and profit do too (invented figures)
    await session.execute(
        update(Day)
        .where(Day.id == day.id)
        .values(
            fees=Day.fees + D(5000),
            offer_voucher=Day.offer_voucher + D(8000),
            profit=Day.profit - D(5000),
        )
    )
    await session.flush()
    session.expunge_all()
    kpis = await _kpis(session, sid)
    rows = await _rows(session, sid)
    for key, cols in ADDITIVE.items():
        assert _gap(kpis[key], _sum(rows, cols)) <= 1, (key, kpis[key], _sum(rows, cols))
    contribution = (
        _sum(rows, ("net_revenue_known",))
        - _sum(rows, ("cogs", "packaging"))
        - _sum(rows, ("fees", "shipping_net"))
    )
    assert _gap(kpis["contribution"], contribution) <= 1


async def test_the_margins_are_rates_of_the_summed_components(session):
    seeded = await seed_shopee_shop(session, rules=True)
    kpis = await _kpis(session, seeded.shop_id)
    rows = await _rows(session, seeded.shop_id)
    base = _sum(rows, ("net_revenue_known",))
    assert base
    profit = _sum(rows, ("profit",))
    assert profit is not None
    assert abs(D(str(kpis["margin_pct"])) - profit * 100 / base) < D("0.01")
    gross = base - _sum(rows, ("cogs",)) - _sum(rows, ("packaging",))
    assert abs(D(str(kpis["margin_gross_pct"])) - gross * 100 / base) < D("0.01")


async def test_the_overview_profit_is_the_sum_of_the_days_too(session):
    seeded = await seed_shopee_shop(session, rules=True)
    sid = seeded.shop_id
    day = (await _rows(session, sid))[1]
    await session.execute(update(Day).where(Day.id == day.id).values(profit=Day.profit + D(777)))
    await session.flush()
    session.expunge_all()
    ov = await queries.overview(session, sid, period="custom", start=CUR_START, end=CUR_END)
    assert _gap(ov["shop_profit"]["profit"], _sum(await _rows(session, sid), ("profit",))) <= 1
