"""ETL-G4 t2 on Postgres: Chat's typed reads of the five agent tables, as juli_app under one shop's
scope, equal a direct SQL over ``order_lines`` for the same shop and window (G4-R3), on a Shopee
and a TikTok shop (E19: the TikTok channel reads ``unknown``). Synthetic shops and figures only.

The tables are filled by the one writer (``scripts/rebuild_agent_tables.py``) from the same lines
the t1 tests use; the reads then run through ``gold_reads.read_agent`` on a row-level-security
session, so a grant or policy gap shows here, and the Postgres types (sum of int is a bigint /
numeric) are converted as the SQLite unit tests assume.
"""

from __future__ import annotations

import asyncio
from datetime import date
from decimal import Decimal

import pytest
from sqlalchemy import text

from juli_backend.database.tenant_context import with_shop_scope
from juli_backend.services.analytics_agent import gold_reads
from juli_backend.services.analytics_agent.gold_reads import ReadScope, ReadWindow
from juli_backend.services.metrics.registry import Platform
from tests.integration.test_g4_agent_tables_db import (
    BASIS,
    D1,
    D2,
    _main,
    _seed_lines,
    _shop,
    _url,
)
from tests.support.postgres import juli_app_async_sessionmaker, requires_postgres

pytestmark = [requires_postgres]

WINDOW = ReadWindow(D1, D2)
_LINES = "SELECT * FROM public.order_lines WHERE shop_id = :s AND " + BASIS
_ORDERS = "SELECT order_ref, sum(deal_price * qty) AS v FROM (" + _LINES + ") l GROUP BY order_ref"


async def _rebuild(shop_id) -> int:
    """The one writer, through its CLI entry point; ``main`` calls ``asyncio.run``, so it runs in a
    worker thread (no event loop there) instead of inside this test's loop."""
    return await asyncio.to_thread(_main(), ["--shop", str(shop_id), "--database-url", _url()])


def _scalar(owner_engine, sql: str, shop_id) -> Decimal:
    with owner_engine.connect() as conn:
        return Decimal(conn.execute(text(sql), {"s": shop_id}).scalar_one())  # nosec B608 - fixed


@pytest.mark.parametrize("platform", ["shopee", "tiktok"])
async def test_g4_r3_the_typed_reads_equal_the_direct_sql(owner_engine, platform):
    shop_id = _shop(owner_engine, platform)
    _seed_lines(owner_engine, shop_id, platform)
    assert await _rebuild(shop_id) == 0
    orders = _scalar(owner_engine, "SELECT count(*) FROM (" + _ORDERS + ") o", shop_id)
    gmv = _scalar(owner_engine, "SELECT sum(v) FROM (" + _ORDERS + ") o", shop_id)
    units = _scalar(owner_engine, "SELECT sum(qty) FROM (" + _LINES + ") l", shop_id)
    scope = ReadScope(shop_id, Platform(platform), None)
    async with juli_app_async_sessionmaker() as factory, factory() as session:
        async with with_shop_scope(session, shop_id):
            baskets = await gold_reads.read_basket_mix(session, WINDOW, scope, top=None)
            bands = await gold_reads.read_order_value_bands(session, WINDOW, scope)
            hours = await gold_reads.read_sales_by_hour(session, WINDOW, scope)
            pairs = await gold_reads.read_product_pairs(session, WINDOW, scope, top=None)
            packs = await gold_reads.read_pack_prices(session, WINDOW, scope, top=None)
            later = await gold_reads.read_order_value_bands(
                session, ReadWindow(date(2030, 1, 1), date(2030, 1, 31)), scope
            )
    assert Decimal(baskets.totals["orders"]) == orders
    assert Decimal(bands.totals["orders"]) == orders and bands.totals["gmv"] == gmv
    assert Decimal(hours.totals["orders"]) == orders
    assert Decimal(sum(r["units"] for r in hours.rows)) == units
    assert sum((r["gmv"] for r in packs.rows), Decimal(0)) == gmv
    assert Decimal(sum(r["units"] for r in packs.rows)) == units
    assert all(isinstance(r["orders"], int) for r in (*baskets.rows, *pairs.rows, *bands.rows))
    assert later.rows == () and later.totals["orders"] is None  # a window with no row: unknown
    channels = hours.totals["channels"]
    if platform == "tiktok":  # E19: the channel is unknown, never guessed
        assert channels == {"ttlk": 0, "other": 0, "unknown": int(orders)}
    else:
        assert channels["unknown"] == 0 and channels["ttlk"] + channels["other"] == int(orders)
    assert baskets.scope.platform is Platform(platform) and baskets.scope.shop_id == shop_id


async def test_g4_r3_the_reads_of_one_shop_never_see_another_shops_rows(owner_engine):
    mine, other = _shop(owner_engine), _shop(owner_engine)
    for shop_id in (mine, other):
        _seed_lines(owner_engine, shop_id, "shopee")
        assert await _rebuild(shop_id) == 0
    orders = _scalar(owner_engine, "SELECT count(*) FROM (" + _ORDERS + ") o", mine)
    async with juli_app_async_sessionmaker() as factory, factory() as session:
        async with with_shop_scope(session, mine):
            got = await gold_reads.read_order_value_bands(
                session, WINDOW, ReadScope(mine, Platform.shopee, None)
            )
    assert Decimal(got.totals["orders"]) == orders  # not twice
