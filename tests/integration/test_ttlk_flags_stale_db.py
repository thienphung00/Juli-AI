"""GAP-ttlk-flags-stale on Postgres, as the app role under shop scope (RLS): the affiliate
report's coverage is read in the channel cells' own query (no extra statement), each shop sees
its own coverage only, and a shop with none reads ``None`` (not another shop's)."""

from __future__ import annotations

from datetime import date

from sqlalchemy import select

from juli_backend.database.tenant_context import with_shop_scope
from juli_backend.models.shopee_metrics import ShopeeShopMetricsDaily
from juli_backend.services.shopee_analytics import channel_split
from tests.integration.test_ingest_two_tenant import juli_app_session
from tests.support.affiliate_coverage import affiliate_coverage
from tests.support.postgres import requires_postgres

pytestmark = [requires_postgres]

A_END, B_END = date(2026, 12, 14), date(2027, 1, 1)


async def _add(shop_id, *rows) -> None:
    async with juli_app_session() as session:
        async with with_shop_scope(session, shop_id):
            session.add_all(rows)
        await session.commit()


async def _coverage(shop_id):
    async with juli_app_session() as session:
        async with with_shop_scope(session, shop_id):
            return await session.scalar(select(channel_split._affiliate_coverage(shop_id)))


async def test_each_shop_reads_its_own_affiliate_coverage(shopee_tenants):
    a, b = shopee_tenants
    assert await _coverage(a.shop_id) is None  # never posted: None, so only commission decides
    await _add(a.shop_id, affiliate_coverage(a.shop_id, end=A_END))
    await _add(b.shop_id, affiliate_coverage(b.shop_id, end=B_END))
    assert await _coverage(a.shop_id) == A_END
    assert await _coverage(b.shop_id) == B_END


async def test_the_cells_query_runs_with_the_coverage_column(shopee_tenants):
    a, _b = shopee_tenants
    await _add(
        a.shop_id,
        affiliate_coverage(a.shop_id, end=A_END),
        ShopeeShopMetricsDaily(shop_id=a.shop_id, day=A_END, order_type="confirmed", gmv=100),
    )
    async with juli_app_session() as session:
        async with with_shop_scope(session, a.shop_id):
            got = await channel_split.load_channel_day_cells(session, a.shop_id, A_END, A_END)
    assert got == {}  # a data day with no current channel cell: absent, and the SQL ran
