"""Migration 173 and the category capture on a REAL Postgres (``fasttrack/bin/pg-test.sh`` only;
the ``session`` fixture is SQLite and is built from the model, not from the migrations).

ETL-I2 category half (S1 Q2, migration rules 1-4):

- M1 (additive, S1 round 2): after 173 both market snapshot tables carry ``capture_kind`` (NOT
  NULL, default 'keyword') and ``category_id``; ``keyword`` is nullable; the two CHECKs and one
  partial unique index per table (category rows) exist; ``uq_market_listing_snapshots_card``
  and ``uq_market_keyword_snapshots_key`` are still there; the CHECKs refuse a keyword row
  without a keyword and a category row without a category id;
- M3: ``write_market_search`` from a ``juli_app`` login (as production runs it) exercises every
  ``ON CONFLICT`` path for both kinds: a keyword page and a category page are stored, a repost
  of each upserts (one row per card, one summary per page), never a duplicate;
- M2 (last in the module): with a keyword row AND a category row present, the downgrade to 169
  deletes the category rows, keeps the keyword row, leaves both original constraints by name,
  drops the category indexes, sets ``keyword`` NOT NULL and drops the columns; the upgrade to
  head runs again (upgrade -> downgrade -> upgrade).

Synthetic keywords and category ids only.
"""

from __future__ import annotations

import asyncio
import os
import uuid
from datetime import UTC, date, datetime
from decimal import Decimal
from types import SimpleNamespace
from typing import Any

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError

from tests.support.postgres import (
    database_url,
    juli_app_async_sessionmaker,
    owner_sync_engine,
    requires_postgres,
)

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
pytestmark = [pytest.mark.asyncio, requires_postgres]
BEFORE_173 = "169_r5_decision_cards"
TABLES = ("market_listing_snapshots", "market_keyword_snapshots")
ORIGINAL = {
    "market_listing_snapshots": "uq_market_listing_snapshots_card",
    "market_keyword_snapshots": "uq_market_keyword_snapshots_key",
}
CATEGORY_INDEX = {
    "market_listing_snapshots": "uq_market_listing_snapshots_category_card",
    "market_keyword_snapshots": "uq_market_keyword_snapshots_category_key",
}
DAY = date(2026, 12, 20)
COLUMNS = (
    "SELECT column_name, is_nullable, column_default FROM information_schema.columns "
    "WHERE table_schema = 'public' AND table_name = :t "
    "AND column_name IN ('keyword', 'capture_kind', 'category_id') ORDER BY column_name"
)
CONSTRAINTS = (
    "SELECT conname FROM pg_constraint WHERE conrelid = ('public.' || :t)::regclass "
    "AND contype IN ('u', 'c') ORDER BY conname"
)
INDEXES = (
    "SELECT indexname, indexdef FROM pg_indexes WHERE schemaname = 'public' "
    "AND tablename = :t AND indexname LIKE 'uq_%' ORDER BY indexname"
)


def _cfg() -> Config:
    from juli_backend.core.config.runtime import sync_database_url

    cfg = Config(os.path.join(REPO_ROOT, "alembic.ini"))
    cfg.set_main_option(
        "script_location", os.path.join(REPO_ROOT, "backend/src/juli_backend/database/migrations")
    )
    cfg.set_main_option("sqlalchemy.url", sync_database_url(database_url()))
    return cfg


@pytest.fixture(scope="module", autouse=True)
def _migrated():
    command.upgrade(_cfg(), "head")
    yield


def _marker() -> tuple[str, str]:
    tag = uuid.uuid4().hex[:8]
    return f"m173 kw {tag}", f"9{int(tag, 16) % 10**8:08d}"


def _cleanup(keyword: str, category_id: str) -> None:
    with owner_sync_engine() as engine, engine.begin() as conn:
        for table in TABLES:
            conn.execute(
                # nosec B608 - table is a module constant
                text(f"DELETE FROM public.{table} WHERE keyword = :k OR category_id = :c"),  # nosec
                {"k": keyword, "c": category_id},
            )


def _card(**over: Any) -> SimpleNamespace:
    base: dict[str, Any] = {
        "keyword": None,
        "category": "100017",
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


def _category_card(category_id: str, **over: Any) -> SimpleNamespace:
    # inferred until S5's category-page capture: same card fields as a keyword page
    return _card(capture_kind="category", category_id=category_id, **over)


async def test_173_up_adds_the_columns_checks_and_category_key_and_keeps_the_old_ones():
    with owner_sync_engine() as engine, engine.connect() as conn:
        for table in TABLES:
            columns = [tuple(r) for r in conn.execute(text(COLUMNS), {"t": table}).all()]
            assert columns == [
                ("capture_kind", "NO", "'keyword'::character varying"),
                ("category_id", "YES", None),
                ("keyword", "YES", None),
            ]
            names = [r[0] for r in conn.execute(text(CONSTRAINTS), {"t": table}).all()]
            assert f"ck_{table}_capture_kind" in names
            assert f"ck_{table}_capture_subject" in names
            assert ORIGINAL[table] in names
            indexes = dict(conn.execute(text(INDEXES), {"t": table}).all())
            partial = {n: d for n, d in indexes.items() if " WHERE " in d}
            assert list(partial) == [CATEGORY_INDEX[table]]
            assert partial[CATEGORY_INDEX[table]].startswith("CREATE UNIQUE INDEX")
            assert partial[CATEGORY_INDEX[table]].endswith(
                "WHERE ((capture_kind)::text = 'category'::text)"
            )
            mixed = conn.execute(
                text(
                    f"SELECT count(*) FROM public.{table} WHERE keyword IS NULL "  # nosec B608
                    "AND capture_kind = 'keyword'"
                )
            ).scalar_one()
            assert mixed == 0


SUMMARY_INSERT = (
    "INSERT INTO public.market_keyword_snapshots (id, platform, keyword, capture_kind, "
    "category_id, sort, collected_on, pages, n_cards, n_shops, extra) VALUES "
    "(gen_random_uuid(), 'shopee', :k, :kind, :c, 'relevancy', :d, 1, 1, 1, '{}')"
)


@pytest.mark.parametrize(
    ("kind", "with_keyword", "with_category"),
    [
        ("keyword", False, False),  # a keyword row without a keyword
        ("category", False, False),  # a category row without a category id
        ("category", True, True),  # a category row that also names a keyword
        ("keyword", True, True),  # a keyword row that also names a category id
    ],
)
async def test_the_checks_refuse_a_row_that_is_not_its_kind(kind, with_keyword, with_category):
    keyword, category_id = _marker()
    with pytest.raises(IntegrityError) as refused:
        with owner_sync_engine() as engine, engine.begin() as conn:
            conn.execute(
                text(SUMMARY_INSERT),
                {
                    "k": keyword if with_keyword else None,
                    "kind": kind,
                    "c": category_id if with_category else None,
                    "d": DAY,
                },
            )
    assert "ck_market_keyword_snapshots_capture_subject" in str(refused.value)


LISTING_INSERT = (
    "INSERT INTO public.market_listing_snapshots (id, platform, keyword, capture_kind, "
    "category_id, sort, page, pos, collected_at, platform_item_id, collector, extra) VALUES "
    "(gen_random_uuid(), 'shopee', :k, :kind, :c, 'relevancy', 1, 1, :at, '1', 'test', '{}')"
)


@pytest.mark.parametrize(
    ("kind", "with_keyword", "with_category"),
    [
        ("keyword", False, False),  # a keyword card without a keyword
        ("category", False, False),  # a category card without a category id
        ("category", True, True),  # a category card that also names a keyword
        ("keyword", True, True),  # a keyword card that also names a category id
    ],
)
async def test_the_listing_checks_refuse_a_card_that_is_not_its_kind(
    kind, with_keyword, with_category
):
    keyword, category_id = _marker()
    with pytest.raises(IntegrityError) as refused:
        with owner_sync_engine() as engine, engine.begin() as conn:
            conn.execute(
                text(LISTING_INSERT),
                {
                    "k": keyword if with_keyword else None,
                    "kind": kind,
                    "c": category_id if with_category else None,
                    "at": datetime(2026, 12, 20, 3),
                },
            )
    assert "ck_market_listing_snapshots_capture_subject" in str(refused.value)


async def _post(rows: list[Any], hour: int) -> None:
    from juli_backend.services.ingest import market

    body = SimpleNamespace(period=SimpleNamespace(end=DAY))
    provenance = {
        "source": "extension",
        "captured_at": datetime(2026, 12, 20, hour, tzinfo=UTC),
        "source_version": "0.3.57",
    }
    async with juli_app_async_sessionmaker() as factory:
        async with factory() as session:
            await market.write_market_search(session, rows, body, provenance)
            await session.commit()


async def test_both_kinds_are_stored_and_a_repost_of_each_upserts():
    keyword, category_id = _marker()
    try:
        for price in (Decimal("1000"), Decimal("1200")):
            await _post([_card(keyword=keyword, price=price)], 3)
            await _post([_category_card(category_id, price=price)], 3)
        with owner_sync_engine() as engine, engine.connect() as conn:
            listings = conn.execute(
                text(
                    "SELECT capture_kind, keyword, category_id, price "
                    "FROM public.market_listing_snapshots "
                    "WHERE keyword = :k OR category_id = :c ORDER BY capture_kind"
                ),
                {"k": keyword, "c": category_id},
            ).all()
            summaries = conn.execute(
                text(
                    "SELECT capture_kind, keyword, category_id, n_cards, median_price_page1 "
                    "FROM public.market_keyword_snapshots "
                    "WHERE keyword = :k OR category_id = :c ORDER BY capture_kind"
                ),
                {"k": keyword, "c": category_id},
            ).all()
        assert [tuple(r) for r in listings] == [
            ("category", None, category_id, Decimal("1200.0000")),
            ("keyword", keyword, None, Decimal("1200.0000")),
        ]
        assert [tuple(r) for r in summaries] == [
            ("category", None, category_id, 1, Decimal("1200.0000")),
            ("keyword", keyword, None, 1, Decimal("1200.0000")),
        ]
    finally:
        _cleanup(keyword, category_id)


async def test_zz_173_down_with_both_kinds_present_deletes_category_rows_keeps_keys():
    """Alembic runs in a thread: its env must not share this test's event loop."""
    from tests.support.migration_tail import versions_head

    keyword, category_id = _marker()
    await _post([_card(keyword=keyword)], 4)
    await _post([_category_card(category_id), _category_card(category_id, pos=2)], 4)
    try:
        state = await asyncio.to_thread(_round_trip_173, keyword)
    finally:
        command.upgrade(_cfg(), "head")
        _cleanup(keyword, category_id)
    assert state["category_before"] == {
        "market_listing_snapshots": 2,
        "market_keyword_snapshots": 1,
    }
    assert state["rows_lost"] == state["category_before"]
    assert state["keyword_rows_after"] == {
        "market_listing_snapshots": 1,
        "market_keyword_snapshots": 1,
    }
    assert state["keyword_nullable"] == {
        "market_listing_snapshots": "NO",
        "market_keyword_snapshots": "NO",
    }
    assert state["columns_left"] == {"market_listing_snapshots": [], "market_keyword_snapshots": []}
    assert state["unique"] == {
        "market_listing_snapshots": (
            "uq_market_listing_snapshots_card",
            "UNIQUE (platform, keyword, sort, page, pos, collected_at)",
        ),
        "market_keyword_snapshots": (
            "uq_market_keyword_snapshots_key",
            "UNIQUE (platform, keyword, sort, collected_on)",
        ),
    }
    assert state["partial_left"] == {"market_listing_snapshots": [], "market_keyword_snapshots": []}
    assert state["up_again"] == versions_head()


def _one(conn, sql: str, **params: Any) -> Any:
    return conn.execute(text(sql), params).scalar_one()


def _round_trip_173(keyword: str) -> dict[str, Any]:
    cfg = _cfg()
    keys = ("category_before", "rows_lost", "keyword_rows_after", "keyword_nullable")
    state: dict[str, Any] = {k: {} for k in (*keys, "columns_left", "unique", "partial_left")}
    total: dict[str, int] = {}
    with owner_sync_engine() as engine, engine.connect() as conn:
        for table in TABLES:
            total[table] = _one(conn, f"SELECT count(*) FROM public.{table}")  # nosec B608
            state["category_before"][table] = _one(
                conn,
                f"SELECT count(*) FROM public.{table} "  # nosec B608
                "WHERE capture_kind = 'category'",
            )
    command.downgrade(cfg, BEFORE_173)
    with owner_sync_engine() as engine, engine.connect() as conn:
        for table in TABLES:
            state["rows_lost"][table] = total[table] - _one(
                conn,
                f"SELECT count(*) FROM public.{table}",  # nosec B608
            )
            state["keyword_rows_after"][table] = _one(
                conn,
                f"SELECT count(*) FROM public.{table} WHERE keyword = :k",  # nosec B608
                k=keyword,
            )
            state["keyword_nullable"][table] = _one(
                conn,
                "SELECT is_nullable FROM information_schema.columns WHERE table_schema = "
                "'public' AND table_name = :t AND column_name = 'keyword'",
                t=table,
            )
            state["columns_left"][table] = [
                r[0]
                for r in conn.execute(
                    text(
                        "SELECT column_name FROM information_schema.columns WHERE table_schema "
                        "= 'public' AND table_name = :t AND column_name IN ('capture_kind', "
                        "'category_id')"
                    ),
                    {"t": table},
                ).all()
            ]
            (state["unique"][table],) = [
                tuple(r)
                for r in conn.execute(
                    text(
                        "SELECT conname, pg_get_constraintdef(oid) FROM pg_constraint "
                        "WHERE conrelid = ('public.' || :t)::regclass AND contype = 'u'"
                    ),
                    {"t": table},
                ).all()
            ]
            state["partial_left"][table] = [
                r[0]
                for r in conn.execute(
                    text(
                        "SELECT indexname FROM pg_indexes WHERE schemaname = 'public' "
                        "AND tablename = :t AND indexdef LIKE '%capture_kind%'"
                    ),
                    {"t": table},
                ).all()
            ]
    command.upgrade(cfg, "head")
    with owner_sync_engine() as engine, engine.connect() as conn:
        state["up_again"] = _one(conn, "SELECT version_num FROM alembic_version")
    return state
