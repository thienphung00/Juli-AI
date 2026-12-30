"""GAP-pins-source-version: a pinned competitor's earlier card comes from a capture posted by
Connector 0.3.56 or newer when the keyword has one in the window (older captures flagged organic
cards as ads), and from any capture only when it has none, the same preference as
``MarketListingsReadRepo.latest_page1``. SQLite; the source.
"""

from __future__ import annotations

from datetime import datetime, timedelta

from juli_backend.features.market.repositories.pinned_cards import PinnedCardsReadRepo
from juli_backend.models.market import MarketListingSnapshot

SINCE = datetime(2026, 12, 1)
OLD_AT = datetime(2026, 12, 20, 3)
NEW_AT = datetime(2026, 12, 27, 3)
PINNED_SHOP = "77001"


def _card(
    keyword: str,
    at: datetime,
    pos: int,
    version: str | None,
    *,
    shop: str = PINNED_SHOP,
    item: str | None = None,
    is_ad: bool = False,
) -> MarketListingSnapshot:
    extra: dict = {"is_ad": is_ad}
    if version is not None:
        extra["source_version"] = version
    return MarketListingSnapshot(
        platform="shopee", keyword=keyword, sort="relevancy", page=1, pos=pos, collected_at=at,
        platform_item_id=item or f"{keyword}-{pos}-{at:%d}", platform_shop_id=shop,
        collector="extension", extra=extra,
    )  # fmt: skip


async def _earlier(session, keywords: list[str]) -> list[tuple[str, datetime]]:
    rows = await PinnedCardsReadRepo(session).earlier_cards(
        keywords, platform="shopee", shop_ids=[PINNED_SHOP], item_ids=[], since=SINCE
    )
    return [(r.keyword, r.collected_at) for r in rows]


async def test_a_fixed_capture_is_used_and_an_older_version_one_is_left_out(session):
    # the old-version capture is NEWER here, so only the version decides
    session.add_all([_card("k", OLD_AT, 1, "0.3.56"), _card("k", NEW_AT, 1, "0.3.55")])
    await session.flush()
    assert await _earlier(session, ["k"]) == [("k", OLD_AT)]


async def test_with_no_fixed_capture_every_capture_in_the_window_counts(session):
    session.add_all([_card("k", OLD_AT, 1, "0.3.48"), _card("k", NEW_AT, 1, None)])
    await session.flush()
    assert await _earlier(session, ["k"]) == [("k", NEW_AT), ("k", OLD_AT)]


async def test_each_keyword_chooses_on_its_own_captures(session):
    session.add_all(
        [
            _card("a", NEW_AT, 1, "0.3.56"),
            _card("a", OLD_AT, 1, "0.3.50"),
            _card("b", NEW_AT, 1, "0.3.50"),
            _card("b", OLD_AT, 1, "0.3.49"),
        ]
    )
    await session.flush()
    assert sorted(await _earlier(session, ["a", "b"])) == [
        ("a", NEW_AT),
        ("b", OLD_AT),
        ("b", NEW_AT),
    ]


async def test_a_fixed_capture_without_the_pinned_shop_leaves_the_keyword_empty(session):
    # S1 2026-12-29: the fixed page is the truth; the pin was not on it, so no old card is used
    session.add_all(
        [
            _card("k", NEW_AT, 1, "0.3.56", shop="99999"),
            _card("k", OLD_AT, 1, "0.3.55"),
        ]
    )
    await session.flush()
    assert await _earlier(session, ["k"]) == []


async def test_a_fixed_all_ads_capture_also_leaves_the_keyword_empty(session):
    # a 0.3.56 page whose cards were all ads (zero organic cards) still counts as the capture
    session.add_all(
        [
            _card("k", NEW_AT, 1, "0.3.56", shop="99999", is_ad=True),
            _card("k", NEW_AT, 2, "0.3.56", shop="99998", is_ad=True),
            _card("k", OLD_AT, 1, "0.3.55"),
        ]
    )
    await session.flush()
    assert await _earlier(session, ["k"]) == []


async def test_one_older_card_spoils_its_capture(session):
    session.add_all(
        [
            _card("k", NEW_AT, 1, "0.3.56"),
            _card("k", NEW_AT, 2, "0.3.55", shop="99999"),
            _card("k", OLD_AT, 1, "0.3.50"),
        ]
    )
    await session.flush()
    assert await _earlier(session, ["k"]) == [("k", NEW_AT), ("k", OLD_AT)]


async def test_a_missing_or_malformed_version_counts_as_older(session):
    session.add_all(
        [
            _card("k", NEW_AT, 1, "abc"),
            _card("k", NEW_AT - timedelta(days=1), 1, "0.3"),
            _card("k", OLD_AT, 1, None),
        ]
    )
    await session.flush()
    assert len(await _earlier(session, ["k"])) == 3


async def test_the_version_compare_is_numeric(session):
    # "0.3.100" sorts before "0.3.56" as a string; numerically it is newer
    session.add_all([_card("k", OLD_AT, 1, "0.3.100"), _card("k", NEW_AT, 1, "0.3.9")])
    await session.flush()
    assert await _earlier(session, ["k"]) == [("k", OLD_AT)]


async def test_a_fixed_capture_before_the_window_does_not_count(session):
    # unlike latest_page1 (no window), only captures since ``since`` decide: here none is fixed
    session.add_all(
        [_card("k", SINCE - timedelta(days=1), 1, "0.3.56"), _card("k", OLD_AT, 1, "0.3.55")]
    )
    await session.flush()
    assert await _earlier(session, ["k"]) == [("k", OLD_AT)]


async def test_a_category_capture_never_counts_as_a_keywords_fixed_capture(session):
    category = _card("k", NEW_AT, 1, "0.3.57")
    category.keyword, category.capture_kind, category.category_id = None, "category", "100017"
    session.add_all([category, _card("k", OLD_AT, 1, "0.3.55")])
    await session.flush()
    assert await _earlier(session, ["k"]) == [("k", OLD_AT)]
