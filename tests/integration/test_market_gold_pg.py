"""Migration 166 and the market step on a REAL Postgres (``fasttrack/bin/pg-test.sh`` only; the
``session`` fixture is SQLite: no roles, no RLS, no advisory lock).

ETL-I3 (D495, D568, D602, D659):

- the three gold tables are Ops-only: RLS on, ``juli_ops`` SELECT / INSERT / UPDATE / DELETE,
  nothing for ``juli_app``; 166 goes down and up cleanly;
- the step, from a ``juli_app`` login as production runs it (seeds in the shop's scope, the gold
  through ``ops_role``): two shops' chains AT ONCE over the same day write each key once, and
  the rows equal a single run's; a rerun on the same input writes nothing (A3, A4);
- ``write_market_search`` merges ``extra`` key by key on a same-key repost (t2 F1, A6);
- SCA-M1 (D671): Cạnh Tranh posted through the SCA-B1 ingest function as ``juli_app`` in each
  shop's scope; two shops with DIFFERENT matches, chains at once, give the same gold as one
  shop alone (the step reads no per-shop table, M1-A3); the item in both sources is one seller;
  a rerun writes nothing (M1-A4).

Each test works on its own far-future day, so no other test's listings share it. Every keyword,
title, id and price is invented.
"""

from __future__ import annotations

import asyncio
import os
import uuid
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from types import SimpleNamespace
from typing import Any

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import text

from juli_backend.workers import shop_chain
from tests.support.postgres import (
    juli_app_async_sessionmaker,
    owner_sync_engine,
    requires_postgres,
)

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
pytestmark = [pytest.mark.asyncio, requires_postgres]
TABLES = ("market_product_groups", "market_keyword_demand", "market_category_bands")
BRAND = "Thương Hiệu Mẫu"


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
    """A day no other test writes listings on (2031-2058)."""
    return date(2031, 1, 1) + timedelta(days=uuid.uuid4().int % 10_000)


def _privilege(conn, role: str, table: str, verb: str) -> bool:
    return conn.execute(
        text("SELECT has_table_privilege(:r, :t, :v)"),
        {"r": role, "t": f"public.{table}", "v": verb},
    ).scalar_one()


def _shop_with_seed(conn, keyword: str) -> uuid.UUID:
    from sqlalchemy.orm import Session

    from juli_backend.models.models import Shop, User
    from juli_backend.models.shop_keywords import ShopKeywordSeed

    session = Session(bind=conn)
    user = User(id=uuid.uuid4(), phone=f"+8493{uuid.uuid4().int % 10_000_000:07d}")
    session.add(user)
    session.flush()
    shop = Shop(id=uuid.uuid4(), user_id=user.id, shop_name="Market gold PG shop")
    session.add(shop)
    session.flush()
    session.add(
        ShopKeywordSeed(
            id=uuid.uuid4(),
            shop_id=shop.id,
            platform="shopee",
            keyword=keyword,
            pattern="common_phrase",
            item_ids=["1001"],
            role="chinh",
            item_scope="1001",
        )
    )
    session.flush()
    return shop.id


def _listing(conn, keyword: str, day: date, pos: int, **over: Any) -> None:
    collected = datetime.combine(day, datetime.min.time()) + timedelta(hours=2)
    values: dict[str, Any] = {
        "id": uuid.uuid4(),
        "keyword": keyword,
        "pos": pos,
        "collected_at": collected,
        "item": f"{day:%y%m%d}{pos:03d}",
        "shop": f"7{pos:03d}",
        "title": f"Nước rửa chén {BRAND} hương chanh 750ml",
        "price": Decimal("50000"),
        "shop_type": "other",
        "brand": BRAND,
        "extra": '{"is_ad": false, "category_path": ["300001", "300003"]}',
        "created_at": collected + timedelta(minutes=5),
    }
    values.update(over)
    conn.execute(
        text(
            "INSERT INTO public.market_listing_snapshots (id, platform, keyword, sort, page, pos, "
            "collected_at, platform_item_id, platform_shop_id, title, price, shop_type, brand, "
            "collector, extra, created_at) VALUES (:id, 'shopee', :keyword, 'relevancy', 1, :pos, "
            ":collected_at, :item, :shop, :title, :price, :shop_type, :brand, 'extension', "
            "CAST(:extra AS jsonb), :created_at)"
        ),
        values,
    )


def _shop_without_seed(conn) -> uuid.UUID:
    from sqlalchemy.orm import Session

    from juli_backend.models.models import Shop, User

    session = Session(bind=conn)
    user = User(id=uuid.uuid4(), phone=f"+8495{uuid.uuid4().int % 10_000_000:07d}")
    session.add(user)
    session.flush()
    shop = Shop(id=uuid.uuid4(), user_id=user.id, shop_name="Market SC PG shop", platform="shopee")
    session.add(shop)
    session.flush()
    return shop.id


async def _post_sc(factory, shop_id: uuid.UUID, rows: list[Any], day: date) -> None:
    from juli_backend.database.tenant_context import with_shop_scope
    from juli_backend.services.ingest.sc_advisor import store_competing

    read_at = datetime.combine(day, datetime.min.time()) + timedelta(hours=3)
    async with factory() as session:
        async with with_shop_scope(session, shop_id):
            await store_competing(
                session,
                shop_id,
                rows,
                read_on=day,
                read_at=read_at,
                source_version="0.3.53",
                now=read_at,
            )
        await session.commit()


def _cleanup_sc(items: list[str], shops: list[uuid.UUID]) -> None:
    with owner_sync_engine() as engine, engine.begin() as conn:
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


def _gold(day: date) -> dict[str, list[tuple[Any, ...]]]:
    out: dict[str, list[tuple[Any, ...]]] = {}
    with owner_sync_engine() as engine, engine.connect() as conn:
        for table in TABLES:
            cols = [
                r[0]
                for r in conn.execute(
                    text(
                        "SELECT column_name FROM information_schema.columns WHERE table_schema = "
                        "'public' AND table_name = :t AND column_name NOT IN ('id', 'built_at') "
                        "ORDER BY column_name"
                    ),
                    {"t": table},
                )
            ]
            select_list = ", ".join(f"{c}::text" for c in cols)
            rows = conn.execute(
                text(f"SELECT {select_list} FROM public.{table} WHERE day = :d"),  # nosec B608
                {"d": day},
            ).fetchall()
            # NULL sorts first: a no-brand group has brand NULL beside text brands
            out[table] = sorted(
                (tuple(r) for r in rows),
                key=lambda r: tuple((v is not None, v or "") for v in r),
            )
    return out


def _built_at(day: date) -> list[Any]:
    with owner_sync_engine() as engine, engine.connect() as conn:
        return sorted(
            conn.execute(
                text(
                    "SELECT built_at FROM public.market_product_groups WHERE day = :d UNION ALL "
                    "SELECT built_at FROM public.market_keyword_demand WHERE day = :d"
                ),
                {"d": day},
            ).scalars()
        )


def _delete_day(table: str) -> Any:
    assert table in TABLES
    return text(f"DELETE FROM public.{table} WHERE day = :d")  # nosec B608


def _cleanup(day: date, shops: list[uuid.UUID]) -> None:
    lo = datetime.combine(day, datetime.min.time()) - timedelta(days=1)
    with owner_sync_engine() as engine, engine.begin() as conn:
        for table in TABLES:
            conn.execute(_delete_day(table), {"d": day})
        conn.execute(
            text(
                "DELETE FROM public.market_listing_snapshots WHERE collected_at >= :lo "
                "AND collected_at < :hi"
            ),
            {"lo": lo, "hi": lo + timedelta(days=3)},
        )
        for shop in shops:
            conn.execute(
                text("DELETE FROM public.shop_keyword_seeds WHERE shop_id = :s"), {"s": shop}
            )


async def _step(factory, shop_id: uuid.UUID, now: datetime) -> dict[str, Any]:
    ctx = shop_chain.new_context(shop_id, "shopee", mode=shop_chain.MODE_CATCHUP)
    return await shop_chain.run_step("market", factory, ctx, now=now)


# =========================================================================== A10: schema


def test_the_gold_tables_are_ops_only():
    with owner_sync_engine() as engine, engine.connect() as conn:
        for table in TABLES:
            rls = conn.execute(
                text("SELECT relrowsecurity FROM pg_class WHERE relname = :t"), {"t": table}
            ).scalar_one()
            assert rls is True, table
            for verb in ("SELECT", "INSERT", "UPDATE", "DELETE"):
                assert _privilege(conn, "juli_ops", table, verb) is True, (table, verb)
                assert _privilege(conn, "juli_app", table, verb) is False, (table, verb)
            comment = conn.execute(
                text("SELECT obj_description(CAST(:t AS regclass), 'pg_class')"),
                {"t": f"public.{table}"},
            ).scalar_one()
            assert comment.startswith("grain: "), table


def test_166_goes_down_and_up_cleanly():
    cfg = _cfg()
    command.downgrade(cfg, "163_etl_i2_pins_update")
    with owner_sync_engine() as engine, engine.connect() as conn:
        for table in TABLES:
            assert conn.execute(text("SELECT to_regclass(:t)"), {"t": table}).scalar() is None
    command.upgrade(cfg, "head")
    with owner_sync_engine() as engine, engine.connect() as conn:
        for table in TABLES:
            assert conn.execute(text("SELECT to_regclass(:t)"), {"t": table}).scalar() == table


# =========================================================================== A3 / A4: the step


async def test_two_shops_at_once_write_each_key_once_and_a_rerun_writes_nothing():
    day = _own_day()
    kw_a, kw_b = f"nước rửa chén {uuid.uuid4().hex[:6]}", f"nước giặt {uuid.uuid4().hex[:6]}"
    now = datetime.combine(day, datetime.min.time(), tzinfo=UTC) + timedelta(hours=12)
    with owner_sync_engine() as engine, engine.begin() as conn:
        shop_a, shop_b = _shop_with_seed(conn, kw_a), _shop_with_seed(conn, kw_b)
        for keyword, base in ((kw_a, 1), (kw_b, 11)):
            _listing(conn, keyword, day, base, shop_type="official", price=Decimal("52000"))
            _listing(conn, keyword, day, base + 1, price=Decimal("48000"))
            _listing(
                conn,
                keyword,
                day,
                base + 2,
                title=f"NƯỚC RỬA CHÉN {BRAND.upper()} HƯƠNG CHANH 750 ML",
            )
            _listing(conn, keyword, day, base + 3, brand=None, title="Nước rửa chén 500ml")
    try:
        async with juli_app_async_sessionmaker() as factory:
            runs = await asyncio.gather(_step(factory, shop_a, now), _step(factory, shop_b, now))
            built = [r["market"] for r in runs if not r["market"]["skipped"]]
            assert len(built) >= 1  # the second waits on the day's lock, then finds it built
            first = _gold(day)
            assert len(first["market_keyword_demand"]) == 2
            stamps = _built_at(day)

            again = await asyncio.gather(_step(factory, shop_a, now), _step(factory, shop_b, now))
            assert all(r["market"]["skipped"] for r in again)
            assert _gold(day) == first
            assert _built_at(day) == stamps

        with owner_sync_engine() as engine, engine.begin() as conn:  # one run from empty
            for table in TABLES:
                conn.execute(_delete_day(table), {"d": day})
        async with juli_app_async_sessionmaker() as factory:
            await _step(factory, shop_a, now)
        assert _gold(day) == first
        with owner_sync_engine() as engine, engine.connect() as conn:
            for table, key in (
                ("market_product_groups", "group_key"),
                ("market_keyword_demand", "keyword"),
                ("market_category_bands", "category_leaf"),
            ):
                dupes = conn.execute(
                    text(
                        f"SELECT count(*) FROM (SELECT {key} FROM public.{table} "  # nosec B608
                        f"WHERE day = :d GROUP BY platform, {key} HAVING count(*) > 1) x"
                    ),
                    {"d": day},
                ).scalar_one()
                assert dupes == 0, table
            sellers = conn.execute(
                text(
                    "SELECT seller_count FROM public.market_product_groups WHERE day = :d "
                    "AND brand = :b AND net_size = '750ml'"
                ),
                {"d": day, "b": BRAND},
            ).scalar_one()
            assert sellers == 6  # three per keyword, one product
    finally:
        _cleanup(day, [shop_a, shop_b])


async def test_the_step_skips_with_no_new_input():
    day = _own_day()
    kw = f"nước lau sàn {uuid.uuid4().hex[:6]}"
    with owner_sync_engine() as engine, engine.begin() as conn:
        shop = _shop_with_seed(conn, kw)
    try:
        async with juli_app_async_sessionmaker() as factory:
            ctx = await _step(factory, shop, datetime.combine(day, datetime.min.time(), tzinfo=UTC))
        assert ctx["market"]["skipped"] is True
        assert all(rows == [] for rows in _gold(day).values())
    finally:
        _cleanup(day, [shop])


# =========================================================================== A6: t2 F1


def _row(**over: Any) -> SimpleNamespace:
    base: dict[str, Any] = {
        "keyword": over.pop("keyword"),
        "category": None,
        "sort": "relevancy",
        "page": 1,
        "pos": 1,
        "is_ad": False,
        "item_id": "88001",
        "shop_id": "77001",
        "title": "Găng tay Mẫu 100 cái",
        "price": Decimal("1000"),
        "price_min": None,
        "price_max": None,
        "price_before_discount": None,
        "discount_pct": None,
        "rating": None,
        "sold_text": None,
        "sold_monthly": None,
        "sold_lifetime": None,
        "shop_title": None,
        "image_id": None,
        "shop_type": None,
        "seller_flag": None,
        "brand": None,
        "category_path": None,
    }
    base.update(over)
    return SimpleNamespace(**base)


async def test_a_repost_keeps_the_stored_extra_keys_on_postgres():
    from juli_backend.services.ingest import market

    day = _own_day()
    kw = f"găng tay {uuid.uuid4().hex[:6]}"
    captured = datetime.combine(day, datetime.min.time(), tzinfo=UTC) + timedelta(hours=3)
    body = SimpleNamespace(period=SimpleNamespace(end=day))
    provenance = {"source": "extension", "captured_at": captured, "source_version": "0.3.48"}
    full = _row(
        keyword=kw, shop_type="official", seller_flag="OFFICIAL_SHOP", category_path=["300001"]
    )
    try:
        async with juli_app_async_sessionmaker() as factory:
            for row in (full, _row(keyword=kw, price=Decimal("1001"))):
                async with factory() as session:
                    await market.write_market_search(session, [row], body, provenance)
                    await session.commit()
        with owner_sync_engine() as engine, engine.connect() as conn:
            price, flag, path = conn.execute(
                text(
                    "SELECT price, extra->>'seller_flag', extra->'category_path' FROM "
                    "public.market_listing_snapshots WHERE keyword = :k"
                ),
                {"k": kw},
            ).one()
        assert price == Decimal("1001")
        assert (flag, path) == ("OFFICIAL_SHOP", ["300001"])
    finally:
        _cleanup(day, [])


# =========================================================================== SCA-M1: Cạnh Tranh


async def test_two_shops_with_different_matches_at_once_merge_cạnh_tranh_identically():
    from juli_backend.services.ingest.schemas import ShopeeScCompetingProductRow

    day = _own_day()
    both, only_a, only_b = (f"{day:%y%m%d}{n}" for n in ("901", "902", "903"))
    kw = f"nước rửa chén sc {uuid.uuid4().hex[:6]}"
    now = datetime.combine(day, datetime.min.time(), tzinfo=UTC) + timedelta(hours=12)

    def match(own: str, shop: str, item: str, **over: Any) -> ShopeeScCompetingProductRow:
        values: dict[str, Any] = {
            "own_itemid": own,
            "shopid": shop,
            "itemid": item,
            "title": f"Sản phẩm tương tự mẫu {item}",
            "price": 45_000 * 100_000,
            "price_min": 45_000 * 100_000,
            "price_max": 55_000 * 100_000,
            "units_sold": 120,
        }
        values.update(over)
        return ShopeeScCompetingProductRow(**values)

    with owner_sync_engine() as engine, engine.begin() as conn:
        shop_a, shop_b = _shop_with_seed(conn, kw), _shop_without_seed(conn)
        _listing(conn, kw, day, 1, item=both, shop="7901", shop_type="official")
    try:
        async with juli_app_async_sessionmaker() as factory:
            await _post_sc(factory, shop_a, [match("1001", "7901", both),
                                             match("1001", "7902", only_a)], day)  # fmt: skip
            await _post_sc(factory, shop_b, [match("2002", "7903", only_b, price=None)], day)
            runs = await asyncio.gather(_step(factory, shop_a, now), _step(factory, shop_b, now))
            assert sum(not r["market"]["skipped"] for r in runs) >= 1
            first = _gold(day)
            stamps = _built_at(day)
            again = await asyncio.gather(_step(factory, shop_a, now), _step(factory, shop_b, now))
            assert all(r["market"]["skipped"] for r in again)
            assert _gold(day) == first and _built_at(day) == stamps

        with owner_sync_engine() as engine, engine.connect() as conn:
            sellers = conn.execute(
                text(
                    "SELECT s->>'shop_id', s->>'shop_type', s->>'source', s->>'price' FROM "
                    "public.market_product_groups g, jsonb_array_elements(g.sellers) s "
                    "WHERE g.day = :d ORDER BY 1"
                ),
                {"d": day},
            ).fetchall()
        assert [tuple(r) for r in sellers] == [
            ("7901", "official", "both", "50000.0000"),  # the I2 card's values win
            ("7902", None, "sc", "45000.0000"),
            ("7903", None, "sc", "45000.0000"),  # price NULL: the range's low end
        ]

        with owner_sync_engine() as engine, engine.begin() as conn:  # shop B alone, from empty
            for table in TABLES:
                conn.execute(_delete_day(table), {"d": day})
        async with juli_app_async_sessionmaker() as factory:
            await _step(factory, shop_b, now)
        assert _gold(day) == first
    finally:
        _cleanup(day, [shop_a, shop_b])
        _cleanup_sc([both, only_a, only_b], [shop_a, shop_b])
