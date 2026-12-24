"""Migration 161 on a REAL Postgres (``fasttrack/bin/pg-test.sh`` only; the ``session`` fixture is
SQLite and has no RLS, roles or expression indexes).

ETL-I1 / ETL-I2 schema (D596, D599, D601):

- ``market_upload_raw`` is Ops-only: RLS on, ``juli_ops`` SELECT and INSERT only, nothing for
  ``juli_app``; ``source`` is open text and ``origin`` is checked;
- ``shop_competitor_pins`` is tenant-direct: as ``juli_app`` shop B never sees shop A's pin
  and cannot write one for shop A; ``juli_app`` holds SELECT and INSERT only (Q232); one row per
  (shop, platform, competitor shop, item) with a NULL item counted as one value; the privacy
  purge removes the pins with the account (D599);
- the intake itself, from a ``juli_app`` login as production runs it: ``raw_intake.store_raw``
  switches to ``juli_ops`` through ``ops_role`` and the row lands; the same file again is one
  row and answers the first upload's id; two uploads of one file racing each other end as one
  row (the unique key and the savepoint fallback); ``juli_app`` alone cannot read the table
  (verifier F1);
- ``market_listing_snapshots.shop_type`` / ``brand`` are nullable and an existing row keeps
  NULL in both; the downgrade drops exactly what 161 added and the upgrade restores it.
"""

from __future__ import annotations

import asyncio
import os
import uuid
from datetime import UTC, date, datetime, timedelta

import pytest
import pytest_asyncio
from alembic import command
from alembic.config import Config
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError, IntegrityError
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from sqlalchemy.pool import NullPool

from juli_backend.core.config.runtime import async_database_url
from juli_backend.database.tenant_context import with_shop_scope
from juli_backend.features.market.models.market import RAW_SOURCE_MARKET_TOOL, ShopCompetitorPin
from juli_backend.features.market.services import raw_intake
from juli_backend.models.models import Shop, User
from tests.support.postgres import (
    database_url,
    juli_app_async_sessionmaker,
    owner_sync_engine,
    requires_postgres,
)

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
pytestmark = [pytest.mark.asyncio, requires_postgres]
BEFORE_161 = "164_sapi_cmd_platform_not_null"  # D613: 160 -> 164 -> 161


def _cfg() -> Config:
    cfg = Config(os.path.join(REPO_ROOT, "alembic.ini"))
    cfg.set_main_option(
        "script_location", os.path.join(REPO_ROOT, "backend/src/juli_backend/database/migrations")
    )
    return cfg


def _now() -> datetime:
    return datetime.now(UTC).replace(tzinfo=None)


@pytest.fixture(scope="module", autouse=True)
def _migrated():
    command.upgrade(_cfg(), "head")
    yield


@pytest_asyncio.fixture
async def owner_factory():
    engine = create_async_engine(async_database_url(database_url()), poolclass=NullPool)
    yield async_sessionmaker(engine, expire_on_commit=False)
    await engine.dispose()


async def _shop(make) -> tuple[uuid.UUID, uuid.UUID]:
    async with make() as session:
        user = User(id=uuid.uuid4(), phone=f"+8492{uuid.uuid4().int % 10_000_000:07d}")
        session.add(user)
        await session.flush()
        shop = Shop(id=uuid.uuid4(), user_id=user.id, shop_name="Market PG test shop")
        session.add(shop)
        await session.commit()
        return user.id, shop.id


def _privilege(conn, role: str, table: str, verb: str) -> bool:
    return conn.execute(
        text("SELECT has_table_privilege(:r, :t, :v)"),
        {"r": role, "t": f"public.{table}", "v": verb},
    ).scalar_one()


def test_the_raw_table_is_ops_only_and_append_only():
    with owner_sync_engine() as engine, engine.connect() as conn:
        rls = conn.execute(
            text("SELECT relrowsecurity FROM pg_class WHERE relname = 'market_upload_raw'")
        ).scalar_one()
        assert rls is True
        for verb in ("SELECT", "INSERT", "UPDATE", "DELETE"):
            assert _privilege(conn, "juli_app", "market_upload_raw", verb) is False, verb
        assert _privilege(conn, "juli_ops", "market_upload_raw", "SELECT") is True
        assert _privilege(conn, "juli_ops", "market_upload_raw", "INSERT") is True
        assert _privilege(conn, "juli_ops", "market_upload_raw", "UPDATE") is False
        assert _privilege(conn, "juli_ops", "market_upload_raw", "DELETE") is False


def test_source_is_open_text_and_origin_is_checked():
    insert = text(
        "INSERT INTO public.market_upload_raw (id, platform, source, origin, collected_on, "
        "file_sha256, row_count, rows) VALUES (:id, 'shopee', :source, :origin, "
        "DATE '2026-12-23', :sha, 0, '[]'::jsonb)"
    )
    with owner_sync_engine() as engine:
        with engine.begin() as conn:
            row_id = uuid.uuid4()
            conn.execute(
                insert,
                {
                    "id": row_id,
                    "source": "a_future_reader",
                    "origin": "connector",
                    "sha": uuid.uuid4().hex * 2,
                },
            )
            conn.execute(text("DELETE FROM public.market_upload_raw WHERE id = :i"), {"i": row_id})
        with pytest.raises(IntegrityError) as excinfo, engine.begin() as conn:
            conn.execute(
                insert,
                {
                    "id": uuid.uuid4(),
                    "source": "shopeeanalytics_market",
                    "origin": "scraper",
                    "sha": uuid.uuid4().hex * 2,
                },
            )
    assert excinfo.type is IntegrityError


def _store(session, sha: str, *, keyword: str):
    return raw_intake.store_raw(
        session,
        source=RAW_SOURCE_MARKET_TOOL,
        collected_on=date(2026, 12, 23),
        keyword=keyword,
        uploaded_by=uuid.uuid4(),
        file_name="thi-truong-pg-test-2026-12-23.csv",
        file_sha256=sha,
        rows=[{"title": "PG test", "sales_rhythm": None, "price_change_pct": 0}],
        now=_now(),
    )


def _raw_rows(sha: str) -> list[tuple]:
    with owner_sync_engine() as engine, engine.connect() as conn:
        return [
            tuple(r)
            for r in conn.execute(
                text(
                    "SELECT id, keyword, origin, rows FROM public.market_upload_raw "
                    "WHERE file_sha256 = :s"
                ),
                {"s": sha},
            ).all()
        ]


def _drop_raw(sha: str) -> None:
    with owner_sync_engine() as engine, engine.begin() as conn:
        conn.execute(
            text("DELETE FROM public.market_upload_raw WHERE file_sha256 = :s"), {"s": sha}
        )


async def test_juli_app_alone_cannot_read_the_raw_table():
    async with juli_app_async_sessionmaker() as factory:
        async with factory() as session:
            with pytest.raises(DBAPIError, match="permission denied") as excinfo:
                await session.execute(text("SELECT count(*) FROM public.market_upload_raw"))
            await session.rollback()
    assert "market_upload_raw" in str(excinfo.value)


async def test_store_raw_lands_through_ops_role_and_the_same_file_is_one_row():
    sha = uuid.uuid4().hex * 2
    try:
        async with juli_app_async_sessionmaker() as factory:
            async with factory() as session:
                first = await _store(session, sha, keyword="first")
                await session.commit()
            async with factory() as session:
                again = await _store(session, sha, keyword="second")
                await session.commit()
        assert first.duplicate is False and first.rows == 1
        assert again.duplicate is True and again.id == first.id
        rows = _raw_rows(sha)
        assert len(rows) == 1
        row_id, keyword, origin, payload = rows[0]
        assert (row_id, keyword, origin) == (first.id, "first", "upload")
        assert payload == [{"title": "PG test", "sales_rhythm": None, "price_change_pct": 0}]
    finally:
        _drop_raw(sha)


async def test_two_racing_uploads_of_one_file_end_as_one_row():
    """The second insert waits on the unique key, fails, and answers with the first's row."""
    sha = uuid.uuid4().hex * 2
    try:
        async with juli_app_async_sessionmaker() as factory:
            async with factory() as a, factory() as b:
                first = await _store(a, sha, keyword="a")  # inserted, not yet committed
                racing = asyncio.create_task(_store(b, sha, keyword="b"))
                await asyncio.sleep(0.5)
                assert not racing.done(), "the second insert should wait on the unique key"
                await a.commit()
                second = await asyncio.wait_for(racing, timeout=15)
                await b.commit()
        assert first.duplicate is False
        assert second.duplicate is True and second.id == first.id
        assert [r[1] for r in _raw_rows(sha)] == ["a"]
    finally:
        _drop_raw(sha)


def test_the_listing_columns_are_nullable():
    with owner_sync_engine() as engine, engine.connect() as conn:
        cols = dict(
            conn.execute(
                text(
                    "SELECT column_name, is_nullable FROM information_schema.columns "
                    "WHERE table_schema = 'public' AND table_name = 'market_listing_snapshots' "
                    "AND column_name IN ('shop_type', 'brand')"
                )
            ).all()
        )
    assert cols == {"shop_type": "YES", "brand": "YES"}


async def test_pins_rls_keeps_another_shop_out_as_juli_app(owner_factory):
    _, shop_a = await _shop(owner_factory)
    _, shop_b = await _shop(owner_factory)
    async with juli_app_async_sessionmaker() as app_factory:
        async with app_factory() as session:
            async with with_shop_scope(session, shop_a):
                session.add(
                    ShopCompetitorPin(
                        shop_id=shop_a,
                        platform="shopee",
                        platform_shop_id="1000001",
                        action="pin",
                        created_at=_now(),
                        updated_at=_now(),
                    )
                )
                await session.flush()
            await session.commit()
        async with app_factory() as session:
            async with with_shop_scope(session, shop_b):
                seen = await session.scalar(
                    text("SELECT count(*) FROM public.shop_competitor_pins")
                )
            assert seen == 0
        async with app_factory() as session:
            async with with_shop_scope(session, shop_a):
                seen = await session.scalar(
                    text("SELECT count(*) FROM public.shop_competitor_pins")
                )
            assert seen == 1
        async with app_factory() as session:
            with pytest.raises(DBAPIError, match="row-level security"):
                async with with_shop_scope(session, shop_b):
                    session.add(
                        ShopCompetitorPin(
                            shop_id=shop_a,
                            platform="shopee",
                            platform_shop_id="1000002",
                            action="remove",
                            created_at=_now(),
                            updated_at=_now(),
                        )
                    )
                    await session.flush()
            await session.rollback()
    with owner_sync_engine() as engine, engine.connect() as conn:
        assert _privilege(conn, "juli_app", "shop_competitor_pins", "SELECT") is True
        assert _privilege(conn, "juli_app", "shop_competitor_pins", "INSERT") is True
        # 163 (ETL-I2, Q232) adds UPDATE: test_competitor_pins_pg.py checks it
        assert _privilege(conn, "juli_app", "shop_competitor_pins", "UPDATE") is True
        assert _privilege(conn, "juli_app", "shop_competitor_pins", "DELETE") is False


async def test_pins_are_unique_per_competitor_with_a_null_item_as_one_value(owner_factory):
    _, shop = await _shop(owner_factory)
    insert = text(
        "INSERT INTO public.shop_competitor_pins (id, shop_id, platform, platform_shop_id, "
        "platform_item_id, action) VALUES (:id, :s, 'shopee', '1000001', :item, :a)"
    )
    with owner_sync_engine() as engine:
        with engine.begin() as conn:
            conn.execute(insert, {"id": uuid.uuid4(), "s": shop, "item": None, "a": "pin"})
            conn.execute(insert, {"id": uuid.uuid4(), "s": shop, "item": "2000000001", "a": "pin"})
        with pytest.raises(IntegrityError) as duplicate, engine.begin() as conn:
            conn.execute(insert, {"id": uuid.uuid4(), "s": shop, "item": None, "a": "remove"})
        with pytest.raises(IntegrityError) as bad_action, engine.begin() as conn:
            conn.execute(insert, {"id": uuid.uuid4(), "s": shop, "item": "x", "a": "keep"})
    assert duplicate.type is IntegrityError and bad_action.type is IntegrityError


async def test_the_privacy_purge_removes_the_pins_with_the_account(owner_factory):
    user, shop = await _shop(owner_factory)
    with owner_sync_engine() as engine:
        with engine.begin() as conn:
            conn.execute(
                text(
                    "INSERT INTO public.shop_competitor_pins (id, shop_id, platform, "
                    "platform_shop_id, action) VALUES (:id, :s, 'shopee', '1000009', 'pin')"
                ),
                {"id": uuid.uuid4(), "s": shop},
            )
            conn.execute(
                text("UPDATE public.users SET deletion_scheduled_for = :w WHERE id = :u"),
                {"w": _now() - timedelta(days=1), "u": user},
            )
        with engine.begin() as conn:
            conn.execute(text("SELECT * FROM public.privacy_purge_account(:u)"), {"u": user})
        with engine.connect() as conn:
            left = conn.execute(
                text("SELECT count(*) FROM public.shop_competitor_pins WHERE shop_id = :s"),
                {"s": shop},
            ).scalar_one()
    assert left == 0


def test_zz_161_downgrades_and_upgrades_again_and_an_existing_listing_keeps_null():
    """Last in the module: downgrade to 160, seed a listing as it is today, upgrade again."""
    listing = uuid.uuid4()
    with owner_sync_engine() as engine:
        command.downgrade(_cfg(), BEFORE_161)
        with engine.connect() as conn:
            tables = set(
                conn.execute(
                    text(
                        "SELECT tablename FROM pg_tables WHERE schemaname = 'public' AND "
                        "tablename IN ('market_upload_raw', 'shop_competitor_pins')"
                    )
                ).scalars()
            )
            cols = set(
                conn.execute(
                    text(
                        "SELECT column_name FROM information_schema.columns WHERE "
                        "table_name = 'market_listing_snapshots' "
                        "AND column_name IN ('shop_type', 'brand')"
                    )
                ).scalars()
            )
        assert tables == set() and cols == set()
        with engine.begin() as conn:
            conn.execute(
                text(
                    "INSERT INTO public.market_listing_snapshots (id, platform, keyword, sort, "
                    "page, pos, collected_at, platform_item_id, collector, extra) VALUES "
                    "(:id, 'shopee', 'pg test keyword', 'relevance', 1, 1, now(), '2000000001', "
                    "'pg-test', '{}'::jsonb)"
                ),
                {"id": listing},
            )
        command.upgrade(_cfg(), "head")
        try:
            with engine.connect() as conn:
                row = conn.execute(
                    text(
                        "SELECT keyword, shop_type, brand FROM public.market_listing_snapshots "
                        "WHERE id = :id"
                    ),
                    {"id": listing},
                ).one()
                assert tuple(row) == ("pg test keyword", None, None)
                assert _privilege(conn, "juli_ops", "market_upload_raw", "INSERT") is True
                assert _privilege(conn, "juli_app", "shop_competitor_pins", "INSERT") is True
        finally:
            with engine.begin() as conn:
                conn.execute(
                    text("DELETE FROM public.market_listing_snapshots WHERE id = :id"),
                    {"id": listing},
                )
