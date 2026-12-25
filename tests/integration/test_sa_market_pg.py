"""ETL-I4 phase 2 on a REAL Postgres (``fasttrack/bin/pg-test.sh`` only; the SQLite ``session``
fixture ignores ``ops_role``, roles and RLS: t1 verify F1).

The Connector's ShopeeAnalytics market post and the keyword answer's SA due list, run as the
deployed runtime role ``juli_app`` inside the shop's tenant scope, as the ingest route runs them:

- an ``ok`` post for the shop's own seed lands one ``market_upload_raw`` row (origin
  ``connector``) through ``store_raw``, which switches to ``juli_ops`` for the insert; the same
  post again is the same row;
- the SA due list reads the Ops-only table through the same ``ops_role`` path as
  ``market.last_collected``;
- ``juli_app`` gains no privilege on ``market_upload_raw`` (A6).

Every value is invented.
"""

from __future__ import annotations

import uuid
from datetime import UTC, date, datetime

import pytest
import pytest_asyncio
from alembic import command
from alembic.config import Config
from sqlalchemy import text
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from sqlalchemy.pool import NullPool

from juli_backend.core.config.runtime import async_database_url
from juli_backend.database.tenant_context import with_shop_scope
from juli_backend.models.models import Shop, User
from juli_backend.models.shop_keywords import ShopKeywordSeed
from juli_backend.services.ingest import market
from juli_backend.services.ingest import shopeeanalytics_market as sa
from juli_backend.services.ingest.schemas import SaMarketPost
from tests.support.consent import grant_service_consent
from tests.support.postgres import (
    database_url,
    juli_app_async_sessionmaker,
    owner_sync_engine,
    requires_postgres,
)

pytestmark = [pytest.mark.asyncio, requires_postgres]
REPO = __file__.rsplit("/tests/", 1)[0]
DAY = date(2026, 12, 23)
NOW = datetime(2026, 12, 23, 5, 0, 0)


def _cfg() -> Config:
    cfg = Config(f"{REPO}/alembic.ini")
    cfg.set_main_option("script_location", f"{REPO}/backend/src/juli_backend/database/migrations")
    return cfg


@pytest.fixture(scope="module", autouse=True)
def _migrated():
    command.upgrade(_cfg(), "head")
    yield


@pytest.fixture(autouse=True)
def _switches(monkeypatch):
    for name in (market.ENV_FLAG, market.ENV_SHOPS, sa.ENV_FLAG):
        monkeypatch.delenv(name, raising=False)


@pytest_asyncio.fixture
async def owner_factory():
    engine = create_async_engine(async_database_url(database_url()), poolclass=NullPool)
    yield async_sessionmaker(engine, expire_on_commit=False)
    await engine.dispose()


async def _shop_with_seed(make, keyword: str) -> uuid.UUID:
    async with make() as session:
        user = User(id=uuid.uuid4(), phone=f"+8493{uuid.uuid4().int % 10_000_000:07d}")
        session.add(user)
        await session.flush()
        shop = Shop(id=uuid.uuid4(), user_id=user.id, shop_name="SA PG test shop")
        session.add(shop)
        await session.flush()
        await grant_service_consent(session, shop.id)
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
        await session.commit()
        return shop.id


def _post(keyword: str) -> SaMarketPost:
    row = {
        "itemId": "2000000001",
        "shopId": "1000001",
        "shopName": "Cửa hàng thử",
        "productName": "Sản phẩm thử",
        "productLink": "https://shopee.vn/product/1000001/2000000001",
        "price": 150000,
        "priceMin": None,
        "priceMax": None,
        "priceCv": None,
        "daysTracked": 0,
        "sold7d": None,
    }
    return SaMarketPost.model_validate(
        {
            "dataset": "shopeeanalytics_market",
            "keyword": keyword,
            "collected_at": DAY.isoformat(),
            "captured_at": datetime(2026, 12, 23, 3, 0, tzinfo=UTC).isoformat(),
            "source_version": "0.3.48",
            "outcome": "ok",
            "data": {"sanPham": [row]},
        }
    )


def _stored(keyword: str) -> list[tuple]:
    with owner_sync_engine() as engine, engine.connect() as conn:
        return [
            tuple(r)
            for r in conn.execute(
                text(
                    "SELECT id, source, origin, collected_on, row_count, rows "
                    "FROM public.market_upload_raw WHERE keyword = :k"
                ),
                {"k": keyword},
            ).all()
        ]


def _drop(keyword: str) -> None:
    with owner_sync_engine() as engine, engine.begin() as conn:
        conn.execute(
            text("DELETE FROM public.market_upload_raw WHERE keyword = :k"), {"k": keyword}
        )


async def test_an_ok_post_lands_through_the_ingest_role_path_once(owner_factory):
    keyword = f"pg sa test {uuid.uuid4().hex[:8]}"
    shop_id = await _shop_with_seed(owner_factory, keyword)
    try:
        async with juli_app_async_sessionmaker() as factory:
            async with factory() as session:
                async with with_shop_scope(session, shop_id):
                    first = await sa.ingest(session, shop_id=shop_id, post=_post(keyword), now=NOW)
                await session.commit()
            async with factory() as session:
                async with with_shop_scope(session, shop_id):
                    again = await sa.ingest(session, shop_id=shop_id, post=_post(keyword), now=NOW)
                await session.commit()
        assert first.stored is True and first.duplicate is False
        assert again.duplicate is True and again.raw_id == first.raw_id
        rows = _stored(keyword)
        assert len(rows) == 1
        row_id, source, origin, collected_on, count, payload = rows[0]
        assert (row_id, source, origin, collected_on, count) == (
            first.raw_id,
            "shopeeanalytics_market",
            "connector",
            DAY,
            1,
        )
        # G-REAL on the stored payload: nulls stay null, the untracked row keeps days_tracked 0
        assert payload[0]["price_min"] is None and payload[0]["sold_7d"] is None
        assert payload[0]["days_tracked"] == 0 and payload[0]["title"] == "Sản phẩm thử"
    finally:
        _drop(keyword)


async def test_the_sa_due_list_reads_the_ops_only_table_as_juli_app(owner_factory):
    keyword = f"pg sa due {uuid.uuid4().hex[:8]}"
    shop_id = await _shop_with_seed(owner_factory, keyword)
    try:
        async with juli_app_async_sessionmaker() as factory:
            async with factory() as session:
                async with with_shop_scope(session, shop_id):
                    before = await market.sa_last_collected(session, [keyword])
                    await sa.ingest(session, shop_id=shop_id, post=_post(keyword), now=NOW)
                await session.commit()
            async with factory() as session:
                async with with_shop_scope(session, shop_id):
                    after = await market.sa_last_collected(session, [keyword])
                    # the tenant scope still works after the ops block (the role was restored)
                    seeds = await market.shop_keywords(session, shop_id)
                await session.commit()
        assert before == {}
        assert after == {keyword: DAY}
        assert market.sa_due([keyword], after, DAY) == []
        assert seeds == {"1001": [keyword]}
    finally:
        _drop(keyword)


def test_juli_app_gains_no_privilege_on_the_raw_table():
    with owner_sync_engine() as engine, engine.connect() as conn:
        for verb in ("SELECT", "INSERT", "UPDATE", "DELETE"):
            granted = conn.execute(
                text("SELECT has_table_privilege('juli_app', 'public.market_upload_raw', :v)"),
                {"v": verb},
            ).scalar_one()
            assert granted is False, verb
