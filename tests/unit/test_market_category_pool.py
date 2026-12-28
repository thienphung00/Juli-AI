"""ETL-I2 category half (M5): the product's own leaf-category capture is one more capture in the
market-price pool. ``competitors_for`` runs on it as on a keyword page (the same top 10 distinct
groups, pins, removals); a category card that duplicates a keyword card (same item or group)
counts once; with no category capture the payload is exactly the keyword-only one; the seller
view never names the category. Fixtures marked as inferred follow the keyword card shape.
"""

from __future__ import annotations

import json
import uuid
from types import SimpleNamespace
from typing import Any

import pytest

from juli_backend.models.market import MarketListingSnapshot
from juli_backend.models.shop_keywords import ShopKeywordSeed
from juli_backend.models.shopee_profit import PlatformItemSnapshot
from juli_backend.services.shopee_builder import market_price as mp
from tests.domains.market_forecast.test_shopee_market_price import CAPTURED, KW
from tests.support.shopee_reco import seed_reco_shop
from tests.unit.test_market_competitors import _compute, _page, _row
from tests.unit.test_market_price_sc import NOW, _capture, _service

CAT = "100017"


@pytest.fixture
async def reco(session):
    seeded = await seed_reco_shop(session)
    session.add(
        ShopKeywordSeed(
            id=uuid.uuid4(),
            shop_id=seeded.shop_id,
            platform="shopee",
            keyword=KW,
            pattern="common_phrase",
            item_ids=["1002"],
            role="chinh",
            item_scope="1002",
        )
    )
    await session.commit()
    return seeded


def _cat_row(pos: int, price: int, *, item: str | None = None, shop: str | None = None):
    # inferred until S5's category-page capture: same card fields as a keyword page
    row = _row(pos, price, item=item or str(9000 + pos), shop=shop or f"c{pos}")
    return SimpleNamespace(**{**vars(row), "keyword": None, "capture_kind": "category"})


def _cat_page(n: int) -> list[SimpleNamespace]:
    return [_cat_row(i, 80_000 + i * 1_000) for i in range(1, n + 1)]


def _with_category(cards: list[Any], **over: Any) -> dict[str, Any]:
    return _compute(_page(3), category_captures={CAT: (CAPTURED, cards)}, **over)


def test_the_category_capture_joins_the_pool():
    assert _compute(_page(3))["market"]["n_similar"] == 3
    out = _with_category(_cat_page(4))
    assert out["market"]["n_similar"] == 7
    assert out["keyword"] == KW


def test_the_category_capture_keeps_its_own_top_10():
    out = _compute(_page(12), category_captures={CAT: (CAPTURED, _cat_page(12))})
    assert out["market"]["n_similar"] == 20


def test_a_category_card_that_duplicates_a_keyword_card_counts_once():
    same_item = _cat_row(1, 81_000, item="7001", shop="s1")  # the keyword page's item 7001
    same_group = _cat_row(2, 82_000, item="9902")  # another listing of 7002's product group
    fresh = _cat_row(3, 83_000, item="9903")
    out = _with_category([same_item, same_group, fresh], groups={"7002": {"g2"}, "9902": {"g2"}})
    assert out["market"]["n_similar"] == 4
    assert sorted(c["item_id"] for c in out["closest"]) == ["7001", "7002", "7003", "9903"]


def test_no_category_capture_gives_exactly_the_keyword_only_payload():
    plain = _compute(_page(5))
    assert _compute(_page(5), category_captures={}) == plain
    assert "categories" not in plain


def test_the_category_capture_is_dated_and_summarised_without_its_id():
    out = _with_category(_cat_page(4))
    assert out["categories"] == [
        {
            "collected_on": "2026-11-03",
            "age_days": 2,
            "stale": False,
            "n_cards": 4,
            "n_ads": 0,
            "n_similar": 4,
        }
    ]
    assert CAT not in json.dumps(mp.seller_view(out), ensure_ascii=False, default=str)


async def test_market_price_reads_the_products_own_leaf_category_capture(session, reco):
    await _capture(session)
    before = await _service(session, reco.shop_id)
    session.add(
        PlatformItemSnapshot(
            shop_id=reco.shop_id,
            platform="shopee",
            item_id="1002",
            variation_id="",
            captured_at=NOW,
            category_path=["100", "200", CAT],
            source="extension",
            source_rank=2,
        )
    )
    for card in _cat_page(4):
        session.add(
            MarketListingSnapshot(
                id=uuid.uuid4(),
                platform="shopee",
                keyword=None,
                capture_kind="category",
                category_id=CAT,
                sort="relevancy",
                page=1,
                pos=card.pos,
                collected_at=CAPTURED,
                platform_item_id=card.platform_item_id,
                platform_shop_id=card.platform_shop_id,
                title=card.title,
                price=card.price,
                sold_monthly=card.sold_monthly,
                collector="extension",
                extra=card.extra,
            )
        )
    await session.commit()
    after = await _service(session, reco.shop_id)
    assert after["market"]["n_similar"] == before["market"]["n_similar"] + 4
    assert after["categories"][0]["n_similar"] == 4
