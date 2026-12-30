"""ETL-I2 category half (M3): ``write_market_search`` stores a category page (``capture_kind``
'category', ``category_id``, no keyword), a re-post of the same page upserts, and a keyword post
stores what it stored before (``capture_kind`` 'keyword', no ``category_id``).

SQLite schema from the model (the partial unique indexes carry ``sqlite_where``); the Postgres
proof of the same paths is ``tests/integration/test_market_category_pg.py``.
"""

from __future__ import annotations

from datetime import UTC, date, datetime
from decimal import Decimal
from types import SimpleNamespace
from typing import Any

from sqlalchemy import select

from juli_backend.models.market import MarketKeywordSnapshot, MarketListingSnapshot
from juli_backend.services.ingest import market

DAY = date(2026, 12, 20)
BODY = SimpleNamespace(period=SimpleNamespace(end=DAY))


def _prov(hour: int) -> dict[str, Any]:
    return {
        "source": "extension",
        "captured_at": datetime(2026, 12, 20, hour, tzinfo=UTC),
        "source_version": "0.3.57",
    }


def _card(**over: Any) -> SimpleNamespace:
    base: dict[str, Any] = {
        "keyword": "găng tay mẫu",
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
        "sold_monthly": Decimal("30"),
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


def _category_card(**over: Any) -> SimpleNamespace:
    # inferred until S5's category-page capture: same card fields as a keyword page
    return _card(keyword=None, capture_kind="category", category_id="100017", **over)


async def _listings(session) -> list[tuple]:
    rows = (
        await session.execute(
            select(
                MarketListingSnapshot.capture_kind,
                MarketListingSnapshot.category_id,
                MarketListingSnapshot.keyword,
                MarketListingSnapshot.pos,
                MarketListingSnapshot.price,
            ).order_by(MarketListingSnapshot.capture_kind, MarketListingSnapshot.pos)
        )
    ).all()
    return [tuple(r) for r in rows]


async def _summaries(session) -> list[tuple]:
    rows = (
        await session.execute(
            select(
                MarketKeywordSnapshot.capture_kind,
                MarketKeywordSnapshot.category_id,
                MarketKeywordSnapshot.keyword,
                MarketKeywordSnapshot.n_cards,
                MarketKeywordSnapshot.median_price_page1,
            ).order_by(MarketKeywordSnapshot.capture_kind)
        )
    ).all()
    return [tuple(r) for r in rows]


async def test_a_category_page_is_stored_with_its_kind_and_id_and_no_keyword(session):
    cards = [_category_card(pos=1), _category_card(pos=2, item_id="88002", price=Decimal("3000"))]
    await market.write_market_search(session, cards, BODY, _prov(3))
    await session.flush()
    assert await _listings(session) == [
        ("category", "100017", None, 1, Decimal("1000")),
        ("category", "100017", None, 2, Decimal("3000")),
    ]
    assert await _summaries(session) == [("category", "100017", None, 2, Decimal("2000"))]


async def test_a_repost_of_the_same_category_page_upserts_and_never_duplicates(session):
    await market.write_market_search(session, [_category_card()], BODY, _prov(3))
    await session.flush()
    await market.write_market_search(
        session, [_category_card(price=Decimal("1200"))], BODY, _prov(3)
    )
    await session.flush()
    session.expire_all()
    assert await _listings(session) == [("category", "100017", None, 1, Decimal("1200"))]
    assert await _summaries(session) == [("category", "100017", None, 1, Decimal("1200"))]


async def test_a_keyword_page_is_stored_as_before_and_the_kinds_never_collide(session):
    await market.write_market_search(session, [_card()], BODY, _prov(3))
    await market.write_market_search(session, [_category_card()], BODY, _prov(3))
    await session.flush()
    assert await _listings(session) == [
        ("category", "100017", None, 1, Decimal("1000")),
        ("keyword", None, "găng tay mẫu", 1, Decimal("1000")),
    ]
    assert await _summaries(session) == [
        ("category", "100017", None, 1, Decimal("1000")),
        ("keyword", None, "găng tay mẫu", 1, Decimal("1000")),
    ]


def test_keyword_summaries_of_a_keyword_page_are_unchanged():
    out = market.keyword_summaries([_card()], DAY)
    assert len(out) == 1
    assert sorted(k for k in out[0] if k != "id") == [
        "category",
        "collected_on",
        "extra",
        "keyword",
        "median_price_page1",
        "n_cards",
        "n_shops",
        "pages",
        "platform",
        "share_discounted",
        "sold_monthly_median",
        "sold_monthly_p75",
        "sort",
    ]
    assert out[0]["keyword"] == "găng tay mẫu"


# =========================================================================== R2: readers
# Every keyword reader of the two tables ignores category captures (migration 173, S1 round 2).


async def _seed_both(session) -> None:
    await market.write_market_search(session, [_card()], BODY, _prov(3))
    await market.write_market_search(
        session, [_category_card(item_id="88009", title="Thẻ danh mục mẫu")], BODY, _prov(3)
    )
    await session.flush()


async def test_market_gold_new_days_counts_keyword_pages_only(session):
    from juli_backend.features.market.services import market_gold

    await _seed_both(session)
    days = await market_gold.new_days(
        session, ["găng tay mẫu"], platform="shopee", now=datetime(2026, 12, 21, tzinfo=UTC)
    )
    assert days == [DAY]


async def test_market_gold_latest_listings_ignore_category_cards(session):
    from juli_backend.features.market.services import market_gold

    await _seed_both(session)
    found = await market_gold._latest_listings(
        session, [("77001", "88001"), ("77001", "88009")], platform="shopee", day=DAY
    )
    assert sorted(found) == [("77001", "88001")]


async def test_market_gold_rebuild_day_reads_keyword_pages_only(session):
    from juli_backend.features.market.services import market_gold

    await market.write_market_search(session, [_category_card()], BODY, _prov(3))
    await session.flush()
    built = await market_gold.rebuild_day(
        session, DAY, platform="shopee", now=datetime(2026, 12, 21, tzinfo=UTC)
    )
    assert built == (0, 0)


async def test_pinned_earlier_cards_ignore_category_cards(session):
    from juli_backend.features.market.repositories.pinned_cards import PinnedCardsReadRepo

    await _seed_both(session)
    cards = await PinnedCardsReadRepo(session).earlier_cards(
        ["găng tay mẫu"],
        platform="shopee",
        shop_ids=["77001"],
        item_ids=[],
        since=datetime(2026, 12, 1),
    )
    assert [c.platform_item_id for c in cards] == ["88001"]


async def test_listing_reads_split_by_kind(session):
    from juli_backend.repositories import MarketListingsReadRepo

    await _seed_both(session)
    repo = MarketListingsReadRepo(session)
    keyword_page = await repo.latest_page1(["găng tay mẫu"])
    assert [c.platform_item_id for c in keyword_page["găng tay mẫu"][1]] == ["88001"]
    assert await repo.top_titles(["găng tay mẫu"]) == {"găng tay mẫu": ["Găng tay Mẫu 100 cái"]}
    category_page = await repo.latest_page1_category(["100017", "999"], platform="shopee")
    assert list(category_page) == ["100017"]
    assert [c.platform_item_id for c in category_page["100017"][1]] == ["88009"]


async def test_ingest_reads_count_keyword_pages_only(session):
    await market.write_market_search(
        session, [_category_card(item_id="88009", shop_id="77009", category="555")], BODY, _prov(3)
    )
    await session.flush()
    assert await market.last_collected(session, ["găng tay mẫu"]) == market.LastCollected()
    assert await market.category_of_item(session, item_id="88009", shop_id="77009") is None


# =========================================================================== R2: intake


def _post_row(**over: Any) -> dict[str, Any]:
    # inferred until S5's category-page capture: same card fields as a keyword page
    row: dict[str, Any] = {
        "sort": "relevancy",
        "page": 1,
        "pos": 1,
        "item_id": "9001",
        "shop_id": "501",
        "title": "Găng tay",
        "price": 100000,
    }
    row.update(over)
    return row


def _schema_errors(**over: Any) -> list[str]:
    from pydantic import ValidationError

    from juli_backend.services.ingest.schemas import ShopeeMarketSearchRow

    try:
        ShopeeMarketSearchRow.model_validate({**_post_row(**over)})
    except ValidationError as exc:
        return [str(e["msg"]) for e in exc.errors()]
    return []


def test_the_row_schema_takes_a_category_card_and_keeps_keyword_cards_as_they_were():
    from juli_backend.services.ingest.schemas import ShopeeMarketSearchRow

    category = ShopeeMarketSearchRow.model_validate(
        {**_post_row(capture_kind="category", category_id="100017")}
    )
    keyword = ShopeeMarketSearchRow.model_validate({**_post_row(keyword="găng tay")})
    assert (category.capture_kind, category.category_id, category.keyword) == (
        "category",
        "100017",
        None,
    )
    assert (keyword.capture_kind, keyword.category_id, keyword.keyword) == (None, None, "găng tay")
    assert keyword.key() == ("găng tay", "relevancy", 1, 1)
    assert category.key() != keyword.key()


def test_the_row_schema_refuses_a_card_that_is_not_its_kind():
    msg = (
        "Value error, a keyword card has a keyword and no category_id; a category card the reverse"
    )
    assert _schema_errors() == [msg]
    assert _schema_errors(capture_kind="keyword") == [msg]
    assert _schema_errors(capture_kind="category") == [msg]
    assert _schema_errors(capture_kind="category", category_id="1", keyword="x") == [msg]
    assert _schema_errors(keyword="x", category_id="1") == [msg]


async def _own_product(session, shop, item: str, path: list[str]) -> None:
    from juli_backend.models.shopee_profit import PlatformItemSnapshot

    session.add(
        PlatformItemSnapshot(
            shop_id=shop.id,
            platform="shopee",
            item_id=item,
            variation_id="",
            captured_at=datetime(2026, 10, 29),
            category_path=path,
            source="extension",
            source_rank=2,
        )
    )
    await session.flush()


def _category_post(version: str, category_id: str) -> dict[str, Any]:
    return {
        "source": "extension",
        "source_version": version,
        "captured_at": "2026-10-30T09:30:00+07:00",
        "period": {"start": "2026-10-30", "end": "2026-10-30", "granularity": "period"},
        "rows": [_post_row(capture_kind="category", category_id=category_id)],
    }


async def test_the_gateway_stores_a_category_page_of_one_of_the_shops_own_leaves(
    session, monkeypatch
):
    from tests.unit.test_shopee_file_datasets import _ingest, _shop

    monkeypatch.delenv(market.ENV_FLAG, raising=False)
    monkeypatch.delenv(market.ENV_SHOPS, raising=False)
    shop = await _shop(session)
    await _own_product(session, shop, "1001", ["100", "200", "100017"])
    await _ingest(session, shop, "market_search", _category_post("0.3.57", "100017"))
    await session.flush()
    assert await _listings(session) == [("category", "100017", None, 1, Decimal("100000"))]


async def test_the_gateway_refuses_a_category_the_shop_was_never_offered(session, monkeypatch):
    from juli_backend.services.ingest.gateway import IngestRejected
    from tests.unit.test_shopee_file_datasets import _ingest, _shop

    monkeypatch.delenv(market.ENV_FLAG, raising=False)
    monkeypatch.delenv(market.ENV_SHOPS, raising=False)
    shop = await _shop(session)
    await _own_product(session, shop, "1001", ["100", "200", "100017"])
    try:
        await _ingest(session, shop, "market_search", _category_post("0.3.57", "100200"))
        refused = None
    except IngestRejected as exc:
        refused = (exc.status, exc.code)
    assert refused == (422, "market_category_unknown")


async def test_the_gateway_refuses_a_category_page_from_a_connector_below_0_3_57(
    session, monkeypatch
):
    from juli_backend.services.ingest.gateway import IngestRejected
    from tests.unit.test_shopee_file_datasets import _ingest, _shop

    monkeypatch.delenv(market.ENV_FLAG, raising=False)
    monkeypatch.delenv(market.ENV_SHOPS, raising=False)
    shop = await _shop(session)
    await _own_product(session, shop, "1001", ["100", "200", "100017"])
    try:
        await _ingest(session, shop, "market_search", _category_post("0.3.56", "100017"))
        refused = None
    except IngestRejected as exc:
        refused = (exc.status, exc.code)
    assert refused == (403, "market_search_version")


# =========================================================================== R3 (M4): the plan


def test_main_categories_are_the_three_leaves_selling_the_most_units():
    leaves = {"i1": "300", "i2": "300", "i3": "100", "i4": "200", "i5": "400", "i6": "500"}
    sales = {
        "i1": (4, Decimal("40")),  # leaf 300: 4 + 3 = 7 units
        "i2": (3, Decimal("30")),
        "i3": (7, Decimal("90")),  # leaf 100: 7 units, more GMV than 300: ahead of it
        "i4": (7, Decimal("70")),  # leaf 200: 7 units, the same GMV as 300: catid breaks the tie
        "i5": (2, Decimal("999")),  # leaf 400: fewer units, GMV does not lift it
        "i6": (0, Decimal("0")),  # leaf 500: sold nothing
        "i7": (50, Decimal("500")),  # no known leaf: not counted
    }
    assert market.main_categories(sales, leaves) == ["100", "200", "300"]
    assert market.main_categories({"i6": (0, Decimal("0"))}, leaves) == []
