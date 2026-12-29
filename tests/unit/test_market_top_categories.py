"""ETL-I2 category half, M4 (D753, D754; S1 round 3): the plan's ``categories``.

- The ingest route (L0) asks a ``TopCategories`` reader (a Protocol in ``services/ingest``); the
  L3 implementation over the 30-day gold units (``services/metrics/top_categories``) is bound at
  the app wiring (``api/app.create_app``, L6). Unbound, the reader answers ``[]``.
- Route with a fake reader: Connector >= 0.3.57 gets the fake's categories, an older one ``[]``
  and the reader is never asked.
- The real reader on seeded rows: most units first, then GMV, then the lowest catid; a shop with
  fewer than 3 leaves gets fewer; a shop with no sales gets none (no category page planned).
- The 12-page day (D754): with n categories the due keywords drop to at most 12 - n.
"""

from __future__ import annotations

import uuid
from datetime import date, datetime, timedelta
from decimal import Decimal

from juli_backend.models.shop_keywords import ShopKeywordSeed
from juli_backend.models.shopee_metrics import RESIDUAL_ITEM, ShopeeProductMetricsDaily
from juli_backend.models.shopee_profit import PlatformItemSnapshot
from juli_backend.services.ingest import market
from juli_backend.services.ingest import top_categories as tc
from tests.support.builders import make_tenant

TODAY = date(2026, 12, 28)


class _Fake:
    def __init__(self, cat_ids: list[str]) -> None:
        self.cat_ids = cat_ids
        self.calls = 0

    async def top_leaf_categories(self, session, shop_id, *, today, limit=3):
        self.calls += 1
        return [tc.CategoryRef(cat_id=c) for c in self.cat_ids[:limit]]


def _seed(shop_id: uuid.UUID, keyword: str, item: str) -> ShopKeywordSeed:
    now = datetime(2026, 12, 1, 3, 0)
    return ShopKeywordSeed(
        id=uuid.uuid4(),
        shop_id=shop_id,
        platform="shopee",
        keyword=keyword,
        pattern="common_phrase",
        item_ids=[item],
        role="chinh" if keyword.endswith("0") else "phu",
        item_scope=item,
        enabled=True,
        created_at=now,
        updated_at=now,
    )


async def _plan(session, monkeypatch, version: str, fake: _Fake, n_keywords: int = 1) -> dict:
    from juli_backend.services.ingest.rate_limit import InMemoryRateGate, set_ingest_rate_gate
    from tests.support.api import client_for
    from tests.unit.test_ingest_gateway import _paired_client, _shopee_tenant

    monkeypatch.delenv(market.ENV_FLAG, raising=False)
    monkeypatch.delenv(market.ENV_SHOPS, raising=False)
    set_ingest_rate_gate(InMemoryRateGate())
    user, shop = await _shopee_tenant(session)
    for n in range(n_keywords):
        # 3 keywords per product (MAX_KEYWORDS_PER_PRODUCT)
        session.add(_seed(shop.id, f"từ khóa mẫu {n:02d}", str(5000 + n // 3)))
    await session.commit()
    app, code = await _paired_client(session, shop, user)
    app.dependency_overrides[tc.get_top_categories] = lambda: fake
    async with client_for(app) as ext:
        paired = await ext.post("/v1/ingest/pair", json={"code": code, "platform": "shopee"})
        assert paired.status_code == 200, paired.text
        headers = {
            "Authorization": f"Bearer {paired.json()['token']}",
            "X-Connector-Version": version,
        }
        res = await ext.get("/v1/ingest/market/keywords", headers=headers)
    assert res.status_code == 200, res.text
    return res.json()


# -- the route, with a fake reader ---------------------------------------------------------------


async def test_a_0_3_57_connector_gets_the_readers_categories(session, monkeypatch):
    fake = _Fake(["100017", "100018"])
    answer = await _plan(session, monkeypatch, "0.3.57", fake)
    assert answer["categories"] == [
        {"cat_id": "100017", "name": None},
        {"cat_id": "100018", "name": None},
    ]
    assert fake.calls == 1


async def test_an_older_connector_gets_no_categories_and_the_reader_is_not_asked(
    session, monkeypatch
):
    fake = _Fake(["100017"])
    answer = await _plan(session, monkeypatch, "0.3.56", fake)
    assert answer["categories"] == []
    assert fake.calls == 0


# -- the 12-page day (D754) -----------------------------------------------------------------------


def test_categories_take_the_last_pages_of_the_12_page_day():
    due = [f"k{n:02d}" for n in range(12)]
    assert market.capped_due(due, 3) == due[:9]
    assert market.capped_due(due, 1) == due[:11]
    assert market.capped_due(due, 0) == due
    assert market.capped_due(due[:5], 3) == due[:5]


async def test_the_plan_drops_keywords_to_12_minus_the_categories(session, monkeypatch):
    answer = await _plan(
        session, monkeypatch, "0.3.57", _Fake(["100017", "100018", "100019"]), n_keywords=12
    )
    assert len(answer["categories"]) == 3
    assert len(answer["due_keywords"]) == 9


async def test_a_shop_with_no_category_keeps_every_due_keyword(session, monkeypatch):
    answer = await _plan(session, monkeypatch, "0.3.57", _Fake([]), n_keywords=12)
    assert answer["categories"] == []
    assert len(answer["due_keywords"]) == 12


# -- the real L3 reader on seeded rows ------------------------------------------------------------


async def _shop(session):
    _user, shop = await make_tenant(session, platform="shopee", tiktok_shop_id=None)
    return shop


async def _product(session, shop, item: str, leaf: str | None, *sales: tuple[int, int, int]):
    """``sales``: (days before TODAY, units, GMV)."""
    if leaf is not None:
        session.add(
            PlatformItemSnapshot(
                shop_id=shop.id,
                platform="shopee",
                item_id=item,
                variation_id="",
                captured_at=datetime(2026, 12, 20),
                category_path=["100", "200", leaf],
                source="extension",
                source_rank=2,
            )
        )
    for ago, units, gmv in sales:
        session.add(
            ShopeeProductMetricsDaily(
                shop_id=shop.id,
                day=TODAY - timedelta(days=ago),
                order_type="confirmed",
                item_id=item,
                gmv=Decimal(gmv),
                orders=units,
                units=units,
                source="extension",
            )
        )
    await session.flush()


async def _top(session, shop) -> list[str]:
    from juli_backend.services.metrics.top_categories import GoldTopCategories

    refs = await GoldTopCategories().top_leaf_categories(session, shop.id, today=TODAY)
    return [r.cat_id for r in refs]


async def test_the_reader_ranks_units_then_gmv_then_catid(session):
    shop = await _shop(session)
    await _product(session, shop, "1", "300", (1, 4, 400), (2, 3, 300))  # 300: 7 units, 700
    await _product(session, shop, "2", "100", (3, 7, 900))  # 100: 7 units, 900: first
    await _product(session, shop, "3", "200", (4, 7, 700))  # 200: 7 units, 700: before 300
    await _product(session, shop, "4", "400", (5, 2, 9_999))  # fewer units: out of the 3
    await _product(session, shop, "5", "500", (40, 99, 99_000))  # 40 days ago: not counted
    await _product(session, shop, "6", None, (1, 50, 5_000))  # no known leaf: not counted
    await _product(session, shop, "7", "700", (0, 80, 8_000))  # today: not a complete day
    await _product(session, shop, RESIDUAL_ITEM, None, (1, 60, 6_000))
    assert await _top(session, shop) == ["100", "200", "300"]


async def test_a_shop_with_fewer_than_3_leaves_gets_fewer(session):
    shop = await _shop(session)
    await _product(session, shop, "1", "300", (1, 4, 400))
    await _product(session, shop, "2", "300", (2, 1, 100))
    await _product(session, shop, "3", "100", (3, 2, 200))
    assert await _top(session, shop) == ["300", "100"]


async def test_a_shop_with_no_sales_gets_no_category(session):
    shop = await _shop(session)
    await _product(session, shop, "1", "300")
    assert await _top(session, shop) == []


# -- the wiring ------------------------------------------------------------------------------------


async def test_the_app_binds_the_gold_reader_and_unbound_answers_nothing(session):
    from juli_backend.api.app import create_app
    from juli_backend.services.metrics.top_categories import GoldTopCategories

    tc.bind(None)
    unbound = tc.get_top_categories()
    assert await unbound.top_leaf_categories(session, uuid.uuid4(), today=TODAY) == []
    create_app()
    assert isinstance(tc.get_top_categories(), GoldTopCategories)
