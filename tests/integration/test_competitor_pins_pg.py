"""ETL-I2 competitor pins on a REAL Postgres (``fasttrack/bin/pg-test.sh`` only; the ``session``
fixture is SQLite and has no RLS, roles or grants -- t1 verifier F1).

The writer runs as the route runs it: a ``juli_app`` login, the shop's scope
(``with_shop_scope``), ``CompetitorPinsRepo.set_action`` -> ``INSERT ... ON CONFLICT`` on 161's
expression index ``coalesce(platform_item_id, '')`` (verifier F6) -> ``DO UPDATE`` (163's grant
and policy). Checked:

- a pin, then the same competitor removed and pinned back, is ONE row flipped in place, and
  ``competitor_overrides`` returns it; a whole shop and one of its items are two rows;
- shop B's scope neither sees shop A's pins nor writes one for shop A;
- ``juli_app`` holds UPDATE (163) and still no DELETE;
- 163 downgrades to exactly 161's state (no UPDATE, no update policy) and upgrades again.
"""

from __future__ import annotations

import os
import uuid

import pytest
import pytest_asyncio
from alembic import command
from alembic.config import Config
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from sqlalchemy.pool import NullPool

from juli_backend.core.config.runtime import async_database_url
from juli_backend.database.tenant_context import with_shop_scope
from juli_backend.features.market.repositories.competitor_pins import CompetitorPinsRepo
from juli_backend.models.models import Shop, User
from tests.support.postgres import (
    database_url,
    juli_app_async_sessionmaker,
    owner_sync_engine,
    requires_postgres,
)

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
pytestmark = [pytest.mark.asyncio, requires_postgres]
BEFORE_163 = "161_etl_i1_market_raw"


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


@pytest_asyncio.fixture
async def owner_factory():
    engine = create_async_engine(async_database_url(database_url()), poolclass=NullPool)
    yield async_sessionmaker(engine, expire_on_commit=False)
    await engine.dispose()


async def _shop(make) -> uuid.UUID:
    async with make() as session:
        user = User(id=uuid.uuid4(), phone=f"+8493{uuid.uuid4().int % 10_000_000:07d}")
        session.add(user)
        await session.flush()
        shop = Shop(id=uuid.uuid4(), user_id=user.id, shop_name="Pins PG test shop")
        session.add(shop)
        await session.commit()
        return shop.id


def _privilege(conn, verb: str) -> bool:
    return conn.execute(
        text("SELECT has_table_privilege('juli_app', 'public.shop_competitor_pins', :v)"),
        {"v": verb},
    ).scalar_one()


def _update_policy(conn) -> int:
    return conn.execute(
        text(
            "SELECT count(*) FROM pg_policies WHERE tablename = 'shop_competitor_pins' "
            "AND policyname = 'shop_competitor_pins_update_public' AND cmd = 'UPDATE'"
        )
    ).scalar_one()


async def _set(session, shop_id, competitor: str, item: str | None, action: str):
    async with with_shop_scope(session, shop_id):
        pin = await CompetitorPinsRepo(session).set_action(
            shop_id=shop_id,
            platform="shopee",
            platform_shop_id=competitor,
            platform_item_id=item,
            action=action,
            set_by=None,
        )
        out = (pin.id, pin.action)
    await session.commit()
    return out


async def test_pin_remove_and_pin_back_is_one_row_flipped_in_place_as_juli_app(owner_factory):
    shop = await _shop(owner_factory)
    async with juli_app_async_sessionmaker() as app_factory:
        async with app_factory() as session:
            first = await _set(session, shop, "1000001", None, "pin")
            removed = await _set(session, shop, "1000001", None, "remove")
            back = await _set(session, shop, "1000001", None, "pin")
            item = await _set(session, shop, "1000001", "2000000001", "remove")
        assert first[1] == "pin" and removed == (first[0], "remove") and back == (first[0], "pin")
        assert item[0] != first[0]
        async with app_factory() as session:
            async with with_shop_scope(session, shop):
                overrides = await CompetitorPinsRepo(session).competitor_overrides(shop)
                pins = [(p.platform_shop_id, p.platform_item_id) for p in overrides.pins]
                removals = [(p.platform_shop_id, p.platform_item_id) for p in overrides.removals]
            await session.commit()
    assert pins == [("1000001", None)]
    assert removals == [("1000001", "2000000001")]
    with owner_sync_engine() as engine, engine.connect() as conn:
        rows = conn.execute(
            text("SELECT count(*) FROM public.shop_competitor_pins WHERE shop_id = :s"),
            {"s": shop},
        ).scalar_one()
    assert rows == 2


async def test_another_shops_scope_neither_sees_nor_writes_the_pins(owner_factory):
    shop_a = await _shop(owner_factory)
    shop_b = await _shop(owner_factory)
    async with juli_app_async_sessionmaker() as app_factory:
        async with app_factory() as session:
            await _set(session, shop_a, "1000005", None, "pin")
        async with app_factory() as session:
            async with with_shop_scope(session, shop_b):
                seen = await CompetitorPinsRepo(session).competitor_overrides(shop_a)
                assert seen.pins == [] and seen.removals == []
            await session.commit()
        async with app_factory() as session:
            with pytest.raises(DBAPIError, match="row-level security"):
                async with with_shop_scope(session, shop_b):
                    await CompetitorPinsRepo(session).set_action(
                        shop_id=shop_a,
                        platform="shopee",
                        platform_shop_id="1000005",
                        platform_item_id=None,
                        action="remove",
                        set_by=None,
                    )
            await session.rollback()
    with owner_sync_engine() as engine, engine.connect() as conn:
        action = conn.execute(
            text(
                "SELECT action FROM public.shop_competitor_pins "
                "WHERE shop_id = :s AND platform_shop_id = '1000005'"
            ),
            {"s": shop_a},
        ).scalar_one()
    assert action == "pin"


def test_juli_app_holds_update_with_its_policy_and_still_no_delete():
    with owner_sync_engine() as engine, engine.connect() as conn:
        assert _privilege(conn, "SELECT") is True
        assert _privilege(conn, "INSERT") is True
        assert _privilege(conn, "UPDATE") is True
        assert _privilege(conn, "DELETE") is False
        assert _update_policy(conn) == 1


def test_zz_163_downgrades_to_161_exactly_and_upgrades_again():
    with owner_sync_engine() as engine:
        command.downgrade(_cfg(), BEFORE_163)
        try:
            with engine.connect() as conn:
                assert _privilege(conn, "UPDATE") is False
                assert _privilege(conn, "INSERT") is True
                assert _update_policy(conn) == 0
        finally:
            command.upgrade(_cfg(), "head")
        with engine.connect() as conn:
            assert _privilege(conn, "UPDATE") is True
            assert _update_policy(conn) == 1
