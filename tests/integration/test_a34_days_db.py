"""R4-A34: ``facts.a34_days`` on real Postgres (the unit ``session`` fixture is SQLite).

What only Postgres proves: the SKU rows are summed by the database per (product, start, end),
the product read loads only the listed columns, and the window / grain filters hold.
Synthetic rows only; rolled back at the end.
"""

from __future__ import annotations

import os
import uuid
from contextlib import asynccontextmanager
from datetime import date, datetime, timedelta
from decimal import Decimal
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine

from juli_backend.core.config.runtime import async_database_url
from juli_backend.facts import a34_days
from juli_backend.models.models import AnalyticsPerformanceInterval
from tests.support.builders import make_tenant
from tests.support.postgres import requires_postgres

pytestmark = [requires_postgres]

DAY = date(2026, 10, 15)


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


def _row(shop_id: uuid.UUID, product: str, day: date, grain: str, tag: str, **kw: Any) -> Any:
    return AnalyticsPerformanceInterval(
        id=uuid.uuid4(),
        shop_id=shop_id,
        snapshot_key=f"t:{grain}:{product}:{day.isoformat()}:{tag}",
        grain=grain,
        start_date=day,
        end_date=day + timedelta(days=1),
        tiktok_product_id=product,
        update_time=datetime(2026, 10, 1),
        **kw,
    )


async def test_day_rows_sum_sku_rows_in_postgres_and_read_product_rows() -> None:
    async with pg_session() as session:
        _user, shop = await make_tenant(session)
        session.add_all(
            [
                _row(
                    shop.id,
                    "p1",
                    DAY,
                    "product",
                    "-",
                    gmv=Decimal(100),
                    sku_orders=5,
                    items_sold=6,
                    impressions=50,
                    clicks=4,
                ),
                _row(shop.id, "p1", DAY, "sku", "a", gmv=Decimal(30), sku_orders=3, items_sold=3),
                _row(shop.id, "p1", DAY, "sku", "b", gmv=Decimal(40), sku_orders=4, items_sold=5),
                _row(shop.id, "p1", DAY + timedelta(days=30), "product", "-", gmv=Decimal(1)),
            ]
        )
        await session.flush()
        products, skus = await a34_days.load_product_day_rows(
            session, shop.id, DAY, DAY + timedelta(days=1)
        )
        assert [(p.start_date, p.gmv, p.sku_orders) for p in products] == [(DAY, Decimal(100), 5)]
        assert len(skus) == 1
        assert (skus[0].tiktok_product_id, skus[0].sku_orders, skus[0].items_sold) == ("p1", 7, 8)
        assert Decimal(str(skus[0].gmv)) == Decimal(70)

        rows = await a34_days.load_product_rows(session, shop.id, ["p1"], DAY, DAY)
        assert [(r.start_date, r.gmv) for r in rows] == [(DAY, Decimal(100))]
