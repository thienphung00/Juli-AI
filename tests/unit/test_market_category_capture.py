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
