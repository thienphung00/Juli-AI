"""Batch 7 C1 (b6-gap-ladder-columns-unwritten): the stored shop day writes the ladder columns
(net_revenue_known, cogs, packaging, fees, shipping_net and the offer / affiliate parts), the
whole-day sums of ``ladder.components_of``; a shop day with no order stores 0, never NULL.
Synthetic shop only."""

from __future__ import annotations

from decimal import Decimal as D

import pytest
from sqlalchemy import select

from juli_backend.models.shopee_metrics import ShopeeShopMetricsDaily
from juli_backend.services.shopee_analytics import loaders, service
from juli_backend.services.shopee_analytics.windows import Window
from juli_backend.services.shopee_profit.ladder import components_of
from tests.support.shopee_analytics import CUR_END, CUR_START, seed_shopee_shop

pytestmark = pytest.mark.usefixtures("ungated_profit")

LADDER = (
    "net_revenue_known",
    "cogs",
    "packaging",
    "fees",
    "shipping_net",
    "affiliate_commission",
    "offer_promo",
    "offer_voucher",
    "offer_combo",
)


async def test_the_stored_shop_days_write_every_ladder_column(session):
    seeded = await seed_shopee_shop(session, rules=True)
    sid = seeded.shop_id
    t = ShopeeShopMetricsDaily
    rows = (
        (await session.execute(select(t).where(t.shop_id == sid, t.order_type == "confirmed")))
        .scalars()
        .all()
    )
    assert len(rows) > 0
    assert [c for c in LADDER if any(getattr(r, c) is None for r in rows)] == []


async def test_the_stored_ladder_columns_add_up_to_the_window_components(session):
    seeded = await seed_shopee_shop(session, rules=True)
    sid = seeded.shop_id
    ctx = await loaders.load_context(session, sid)
    view = await service.load_view(session, sid, ctx, Window(CUR_START, CUR_END))
    expected = components_of(view.pairs)
    t = ShopeeShopMetricsDaily
    rows = (
        (
            await session.execute(
                select(t).where(t.shop_id == sid, t.day >= CUR_START, t.day <= CUR_END)
            )
        )
        .scalars()
        .all()
    )
    assert expected["net_revenue_known"] != 0
    for col in LADDER:
        stored = sum((getattr(r, col) or D(0) for r in rows), D(0))
        assert abs(stored - expected[col]) <= len(rows), col  # whole đồng per day
