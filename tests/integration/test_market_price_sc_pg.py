"""SCA-U1 readers on a REAL Postgres (``fasttrack/bin/pg-test.sh`` only; the ``session`` fixture
is SQLite: no roles, no RLS, no JSONB).

- U1-A9 (D568, D671 Q2): ``sc_competitor_matches`` is read as ``juli_app`` in the shop's own
  scope; another shop's matches never come back, even when asked for by that shop's id (RLS);
- the shared facts and the gold groups are read under ``ops_role`` from a ``juli_app`` login,
  as production runs it, and the gold item filter (``jsonb_array_elements``) finds the group
  of an item.

Each test works on its own far-future day. Every id, title and price is invented.
"""

from __future__ import annotations

import json
import os
import uuid
from datetime import date, datetime, timedelta
from decimal import Decimal
from typing import Any

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import text

from tests.support.postgres import (
    juli_app_async_sessionmaker,
    owner_sync_engine,
    requires_postgres,
)

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
pytestmark = [pytest.mark.asyncio, requires_postgres]
MICRO = 100_000
OWN = "1002"


def _cfg() -> Config:
    cfg = Config(os.path.join(REPO_ROOT, "alembic.ini"))
    cfg.set_main_option(
        "script_location", os.path.join(REPO_ROOT, "backend/src/juli_backend/database/migrations")
    )
    return cfg


@pytest.fixture(scope="module", autouse=True)
def _migrated():
    command.upgrade(_cfg(), "head")
    yield


def _own_day() -> date:
    return date(2031, 1, 1) + timedelta(days=uuid.uuid4().int % 10_000)


def _shop(conn) -> uuid.UUID:
    from sqlalchemy.orm import Session

    from juli_backend.models.models import Shop, User

    session = Session(bind=conn)
    user = User(id=uuid.uuid4(), phone=f"+8496{uuid.uuid4().int % 10_000_000:07d}")
    session.add(user)
    session.flush()
    shop = Shop(id=uuid.uuid4(), user_id=user.id, shop_name="Market price SC PG", platform="shopee")
    session.add(shop)
    session.flush()
    return shop.id


def _match(item: str, price: int | None, **over: Any) -> Any:
    from juli_backend.services.ingest.schemas import ShopeeScCompetingProductRow

    values: dict[str, Any] = {
        "own_itemid": OWN,
        "shopid": "88" + item[-3:],
        "itemid": item,
        "title": f"Nước rửa chén mẫu {item} 500ml",
        "price": None if price is None else price * MICRO,
        "units_sold": 40,
    }
    values.update(over)
    return ShopeeScCompetingProductRow(**values)


async def _post(factory, shop_id: uuid.UUID, rows: list[Any], day: date) -> None:
    from juli_backend.database.tenant_context import with_shop_scope
    from juli_backend.services.ingest.sc_advisor import store_competing

    read_at = datetime.combine(day, datetime.min.time()) + timedelta(hours=3)
    async with factory() as session:
        async with with_shop_scope(session, shop_id):
            await store_competing(
                session, shop_id, rows, read_on=day, read_at=read_at,
                source_version="0.3.53", now=read_at,
            )  # fmt: skip
        await session.commit()


def _gold_row(conn, day: date, key: str, items: list[str]) -> None:
    sellers = [{"shop_id": "77001", "shop_type": None, "items": items, "price": None,
                "sold_monthly": None}]  # fmt: skip
    conn.execute(
        text(
            "INSERT INTO public.market_product_groups (id, platform, day, group_key, model, "
            "pack_count, listing_count, seller_count, sellers, keywords, input_created_max, "
            "built_at) VALUES (:id, 'shopee', :day, :key, 'm', 1, :n, 1, CAST(:sellers AS jsonb), "
            "'[]'::jsonb, :at, :at)"
        ),
        {
            "id": uuid.uuid4(),
            "day": day,
            "key": key,
            "n": len(items),
            "sellers": json.dumps(sellers),
            "at": datetime.combine(day, datetime.min.time()),
        },
    )


def _cleanup(day: date, items: list[str], shops: list[uuid.UUID]) -> None:
    with owner_sync_engine() as engine, engine.begin() as conn:
        conn.execute(text("DELETE FROM public.market_product_groups WHERE day = :d"), {"d": day})
        for table in ("sc_competitor_facts", "sc_competitor_products"):
            conn.execute(
                text(f"DELETE FROM public.{table} WHERE competitor_item_id = ANY(:i)"),  # nosec B608
                {"i": items},
            )
        for table in ("sc_competitor_matches", "sc_read_log"):
            conn.execute(
                text(f"DELETE FROM public.{table} WHERE shop_id = ANY(:s)"),  # nosec B608
                {"s": shops},
            )


async def test_u1_a9_matches_are_read_in_the_shops_own_scope_and_the_shared_reads_work():
    from juli_backend.database.tenant_context import with_shop_scope
    from juli_backend.repositories.sc_advisor import ScCompetitorMatchesRepo
    from juli_backend.services.shopee_builder import market_price as mp

    day = _own_day()
    a1, a2, b1 = (f"{day:%y%m%d}{n}" for n in ("801", "802", "809"))
    with owner_sync_engine() as engine, engine.begin() as conn:
        shop_a, shop_b = _shop(conn), _shop(conn)
        _gold_row(conn, day, "g-pg-dish", ["5550001", a2])
    try:
        async with juli_app_async_sessionmaker() as factory:
            await _post(factory, shop_a, [_match(a1, 70_000), _match(a2, None,
                        price_min=150_000 * MICRO, units_sold=None)], day)  # fmt: skip
            await _post(factory, shop_b, [_match(b1, 10_000)], day)
            async with factory() as session:
                async with with_shop_scope(session, shop_a):
                    repo = ScCompetitorMatchesRepo(session)
                    # ids read before the rollback below expires the ORM rows
                    own = [m.competitor_item_id for m in await repo.newest_week(shop_a, OWN)]
                    # RLS: shop B's rows are invisible in shop A's scope, even asked by B's id
                    foreign = await repo.newest_week(shop_b, OWN)
                    cards, groups = await mp.read_competitors(
                        session, shop_a, OWN, search_ids=["5550001"], today=day
                    )
                await session.rollback()
        assert own == [a1, a2]
        assert foreign == []
        by_id = {c.item_id: c for c in cards}
        assert set(by_id) == {a1, a2}
        assert by_id[a1].price == Decimal(70_000) and by_id[a1].units_sold == 40
        assert by_id[a2].price is None and by_id[a2].price_min == Decimal(150_000)
        assert by_id[a2].units_sold is None
        assert groups == {"5550001": frozenset({"g-pg-dish"}), a2: frozenset({"g-pg-dish"})}
    finally:
        _cleanup(day, [a1, a2, b1], [shop_a, shop_b])


async def test_p9_a_shops_pins_are_read_in_its_own_scope_and_never_another_shops():
    """D599: ``shop_competitor_pins`` is tenant-direct (RLS 161): the pins read behind the
    market price pool come back for the scope's shop only, as ``juli_app``."""
    from juli_backend.database.tenant_context import with_shop_scope
    from juli_backend.features.market.facade import CompetitorPinsRepo

    with owner_sync_engine() as engine, engine.begin() as conn:
        shop_a, shop_b = _shop(conn), _shop(conn)
    try:
        async with juli_app_async_sessionmaker() as factory:
            async with factory() as session:
                async with with_shop_scope(session, shop_a):
                    await CompetitorPinsRepo(session).set_action(
                        shop_id=shop_a, platform="shopee", platform_shop_id="pg-a-pin",
                        platform_item_id=None, action="pin", set_by=None,
                    )  # fmt: skip
                await session.commit()
            async with factory() as session:
                async with with_shop_scope(session, shop_b):
                    await CompetitorPinsRepo(session).set_action(
                        shop_id=shop_b, platform="shopee", platform_shop_id="pg-b-remove",
                        platform_item_id="pg-b-item", action="remove", set_by=None,
                    )  # fmt: skip
                await session.commit()
            async with factory() as session:
                async with with_shop_scope(session, shop_a):
                    repo = CompetitorPinsRepo(session)
                    mine = await repo.competitor_overrides(shop_a)
                    theirs = await repo.competitor_overrides(shop_b)  # RLS: not visible
                    pins = [p.platform_shop_id for p in mine.pins]
                    removals = [r.platform_shop_id for r in mine.removals]
                    foreign = (len(theirs.pins), len(theirs.removals))
                await session.rollback()
        assert pins == ["pg-a-pin"] and removals == []
        assert foreign == (0, 0)
    finally:
        with owner_sync_engine() as engine, engine.begin() as conn:
            conn.execute(
                text("DELETE FROM public.shop_competitor_pins WHERE shop_id = ANY(:s)"),
                {"s": [shop_a, shop_b]},
            )
