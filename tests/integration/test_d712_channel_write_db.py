"""D712 + GAP-channel-split-daily-writer on Postgres: the channel tables' one writer
(``materialize._write_channels``) rewrites a day whose overview S5's marker distrusts (gold
gmv / orders / aov NULL), and the week's channel window leaves that day out exactly as the
headline does. The marker is patched (S5's function is not on the tip yet). Synthetic shop.
"""

from __future__ import annotations

import os
from contextlib import asynccontextmanager
from datetime import date, timedelta
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine

from juli_backend.core.config.runtime import async_database_url
from juli_backend.facts.channel_days import CHANNELS
from juli_backend.models.shopee_metrics import (
    ProductChannelMetricsDaily,
    ShopChannelMetricsDaily,
    ShopeeShopMetricsDaily,
)
from juli_backend.services.shopee_analytics import channel_split, materialize
from tests.support.postgres import requires_postgres
from tests.support.shopee_analytics import seed_shopee_shop

pytestmark = [requires_postgres]

DAY = date(2026, 10, 4)


@asynccontextmanager
async def pg_session():
    engine = create_async_engine(async_database_url(os.environ["DATABASE_URL"]))
    conn = await engine.connect()
    outer = await conn.begin()
    session = AsyncSession(
        bind=conn, expire_on_commit=False, join_transaction_mode="create_savepoint"
    )
    try:
        yield session
    finally:
        await session.close()
        await outer.rollback()
        await conn.close()
        await engine.dispose()


async def _marker(_s: Any, *, shop_id: Any, platform: str, start: date, end: date) -> set[date]:
    return {DAY} if start <= DAY <= end else set()


async def test_a_null_overview_day_is_written_and_left_out_of_the_week(monkeypatch):
    async with pg_session() as session:
        seeded = await seed_shopee_shop(session, rules=True)
        sid = seeded.shop_id
        monkeypatch.setattr(materialize, "untrusted_overview_days", _marker)
        await materialize.rebuild_days(session, sid, [DAY])
        await materialize.rebuild_days(session, sid, [DAY])  # the rewrite replaces, never adds
        g = ShopeeShopMetricsDaily
        gold = await session.scalar(
            select(g).where(g.shop_id == sid, g.day == DAY, g.order_type == "confirmed")
        )
        assert gold is not None
        assert (gold.gmv, gold.orders, gold.complete) == (None, None, False)
        shop_ch = (
            await session.scalars(
                select(ShopChannelMetricsDaily.channel).where(
                    ShopChannelMetricsDaily.shop_id == sid, ShopChannelMetricsDaily.day == DAY
                )
            )
        ).all()
        assert sorted(shop_ch) == ["affiliate"]  # only the lines' channel stays known
        p = ProductChannelMetricsDaily
        product_keys = (
            await session.execute(
                select(p.item_id, p.channel, p.discounted).where(p.shop_id == sid, p.day == DAY)
            )
        ).all()
        assert len(product_keys) == len(set(product_keys))  # the second rebuild replaced them
        start, end = DAY - timedelta(days=3), DAY + timedelta(days=3)
        known = (
            await session.execute(
                select(g.gmv, g.orders).where(
                    g.shop_id == sid,
                    g.order_type == "confirmed",
                    g.day >= start,
                    g.day <= end,
                    g.gmv.is_not(None),
                )
            )
        ).all()
        assert len(known) == 6
        win = await channel_split.load_channel_window(session, sid, start, end)
        assert win is not None
        assert sum(win.gmv[ch] for ch in CHANNELS) == sum(r.gmv for r in known)
        assert sum(win.orders[ch] for ch in CHANNELS) == sum(r.orders for r in known)
