"""SCA-U2 (C15) on a REAL Postgres (``fasttrack/bin/pg-test.sh`` only; the ``session`` fixture is
SQLite and has no RLS): Chat's keyword read returns the scoped shop's rows of the newest read
week, never another shop's, never an older week, and a named category shows only itself.

The reader is the production one (``ServiceData.sc_keywords``) run as ``juli_app`` in the shop's
scope (``with_shop_scope``), as the route runs it.
"""

from __future__ import annotations

import uuid
from contextlib import asynccontextmanager
from datetime import date, datetime

import pytest_asyncio
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from sqlalchemy.pool import NullPool

from juli_backend.core.config.runtime import async_database_url
from juli_backend.database.tenant_context import with_shop_scope
from juli_backend.models.models import Shop, User
from juli_backend.models.sc_advisor import ScKeywordSnapshot
from juli_backend.services.analytics_agent import now_answers as na
from juli_backend.services.analytics_agent.data_service import ServiceData
from tests.support.consent import grant_service_consent
from tests.support.postgres import database_url, juli_app_async_sessionmaker, requires_postgres

pytestmark = [requires_postgres]
OLD_WEEK, NEW_WEEK = date(2026, 12, 14), date(2026, 12, 21)
LATEST = date(2026, 12, 22)


@pytest_asyncio.fixture
async def owner_factory():
    engine = create_async_engine(async_database_url(database_url()), poolclass=NullPool)
    yield async_sessionmaker(engine, expire_on_commit=False)
    await engine.dispose()


async def _shop(make) -> uuid.UUID:
    async with make() as session:
        user = User(id=uuid.uuid4(), phone=f"+8494{uuid.uuid4().int % 10_000_000:07d}")
        session.add(user)
        await session.flush()
        shop = Shop(id=uuid.uuid4(), user_id=user.id, shop_name="SCA U2 shop", platform="shopee")
        session.add(shop)
        await session.flush()
        await grant_service_consent(session, shop.id)
        await session.commit()
        return shop.id


def _row(shop: uuid.UUID, week: date, cat: str, name: str, rank: int, word: str, n: int):
    return ScKeywordSnapshot(
        shop_id=shop,
        l1_cat_id=cat,
        l1_cat_name=name,
        rank=rank,
        keyword=word,
        search_cnt=n,
        read_on=week,
        read_week=week,
        collected_at=datetime.combine(week, datetime.min.time()),
    )


async def _seed(make, shop_a: uuid.UUID, shop_b: uuid.UUID) -> None:
    async with make() as session:
        session.add_all(
            [
                _row(shop_a, OLD_WEEK, "100", "Thời trang nữ", 1, "áo cũ", 111),
                _row(shop_a, NEW_WEEK, "100", "Thời trang nữ", 2, "váy xoè", 9100),
                _row(shop_a, NEW_WEEK, "100", "Thời trang nữ", 1, "áo thun", 12000),
                _row(shop_a, NEW_WEEK, "200", "Đồ gia dụng", 1, "nồi chiên", 8000),
                _row(shop_b, NEW_WEEK, "100", "Thời trang nữ", 1, "của shop khác", 99999),
                _row(shop_b, date(2026, 12, 28), "300", "Khác", 1, "tuần mới hơn", 5),
            ]
        )
        await session.commit()


def _reader(app_factory, scope_shop: uuid.UUID):
    @asynccontextmanager
    async def factory():
        async with app_factory() as session:
            async with with_shop_scope(session, scope_shop):
                yield session

    return factory


async def test_keywords_are_the_scoped_shops_newest_week_in_rank_order(owner_factory):
    shop_a, shop_b = await _shop(owner_factory), await _shop(owner_factory)
    await _seed(owner_factory, shop_a, shop_b)
    async with juli_app_async_sessionmaker() as app_factory:
        cats = await ServiceData(_reader(app_factory, shop_a), shop_a).sc_keywords()
    assert [(c["l1_cat_id"], [k["keyword"] for k in c["keywords"]]) for c in cats] == [
        ("100", ["áo thun", "váy xoè"]),
        ("200", ["nồi chiên"]),
    ]
    assert [k["search_cnt"] for k in cats[0]["keywords"]] == [12000, 9100]
    assert {c["read_on"] for c in cats} == {NEW_WEEK.isoformat()}  # the older week is not there


async def test_another_shops_rows_never_appear_even_when_its_week_is_newer(owner_factory):
    shop_a, shop_b = await _shop(owner_factory), await _shop(owner_factory)
    await _seed(owner_factory, shop_a, shop_b)
    async with juli_app_async_sessionmaker() as app_factory:
        cats = await ServiceData(_reader(app_factory, shop_a), shop_a).sc_keywords()
        # shop B's scope asking for shop A's rows: RLS returns none
        blind = await ServiceData(_reader(app_factory, shop_b), shop_a).sc_keywords()
    words = {k["keyword"] for c in cats for k in c["keywords"]}
    assert not words & {"của shop khác", "tuần mới hơn"}
    assert blind == []


async def test_a_named_category_shows_only_that_category(owner_factory):
    shop_a, shop_b = await _shop(owner_factory), await _shop(owner_factory)
    await _seed(owner_factory, shop_a, shop_b)
    async with juli_app_async_sessionmaker() as app_factory:
        cats = await ServiceData(_reader(app_factory, shop_a), shop_a).sc_keywords()
    (one,) = await na.keywords_answer(cats, "từ khoá tìm kiếm nhiều nhất ngành đồ gia dụng", LATEST)
    assert [r["label_vi"] for r in one["rows"]] == ["nồi chiên"]
    assert one["title_vi"].endswith("Đồ gia dụng")
    assert one["window_vi"] == "Đọc ngày 21/12"


async def test_a_shop_with_no_read_has_no_rows(owner_factory):
    shop = await _shop(owner_factory)
    async with juli_app_async_sessionmaker() as app_factory:
        assert await ServiceData(_reader(app_factory, shop), shop).sc_keywords() == []
