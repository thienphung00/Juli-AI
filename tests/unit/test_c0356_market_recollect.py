"""c0356 t4 (c): a market capture posted by a Connector below 0.3.56 counts as NOT collected
(its ``isAd`` flagged organic cards), so it is re-collected: never-collected first, then oldest.
SQLite; the numeric compare on a real Postgres is in
tests/integration/test_c0356_market_version_pg.py.
"""

from __future__ import annotations

from datetime import date, datetime, timedelta

import pytest
from sqlalchemy import select

from juli_backend.models.market import MarketKeywordSnapshot, MarketListingSnapshot
from juli_backend.repositories.shopee_analytics import MarketListingsReadRepo
from juli_backend.services.ingest import market, min_version
from tests.domains.market_forecast.test_shopee_market_search import KW, _body, _card, _seed
from tests.unit.test_shopee_file_datasets import _ingest, _shop

TODAY = date(2026, 12, 27)
DAY = date(2026, 12, 25)


def _snap(keyword: str, version: str | None, day: date = DAY) -> MarketKeywordSnapshot:
    extra: dict = {"unit": "vnd"}
    if version is not None:
        extra["source_version"] = version
    return MarketKeywordSnapshot(
        platform="shopee", keyword=keyword, sort="relevancy", collected_on=day, pages=1,
        n_cards=5, n_shops=3, extra=extra,
    )  # fmt: skip


def test_the_cut_is_one_constant():
    assert min_version.VERSION_0_3_56 == (0, 3, 56)
    assert market.is_fixed_capture("0.3.56")
    assert market.is_fixed_capture("0.3.100")
    assert market.is_fixed_capture("v0.4.0")
    for old in ("0.3.55", "0.3.9", "", None, "abc", "0.3"):
        assert not market.is_fixed_capture(old)


async def test_a_prefix_snapshot_is_due_and_a_fixed_one_is_not(session):
    session.add_all([_snap("old", "0.3.55"), _snap("new", "0.3.56"), _snap("bare", None)])
    await session.flush()
    state = await market.last_collected(session, ["old", "new", "bare", "never"])
    assert state.error is None
    assert state.days == {"new": DAY}
    assert state.prefix_days == {"old": DAY, "bare": DAY}
    assert market.due(["old", "new", "bare", "never"], state.days, TODAY, state.prefix_days) == [
        "old",
        "bare",
        "never",
    ]


async def test_numeric_not_string_compare(session):
    session.add_all([_snap("a", "0.3.100"), _snap("b", "0.3.55"), _snap("c", "0.3.9")])
    await session.flush()
    state = await market.last_collected(session, ["a", "b", "c"])
    assert set(state.days) == {"a"}
    assert set(state.prefix_days) == {"b", "c"}


async def test_a_fixed_row_beats_an_older_prefix_row_of_the_same_keyword(session):
    session.add_all(
        [_snap("k", "0.3.55", date(2026, 12, 26)), _snap("k", "0.3.56", date(2026, 12, 20))]
    )
    await session.flush()
    state = await market.last_collected(session, ["k"])
    assert state.days == {"k": date(2026, 12, 20)}
    assert state.prefix_days == {}  # a keyword with a fixed snapshot is not a prefix one


def test_due_order_never_first_then_oldest_within_the_cap():
    kws = [f"k{i:02d}" for i in range(20)]
    days = {}
    prefix = {k: date(2026, 12, 1 + i) for i, k in enumerate(kws[:15])}  # k00 oldest
    got = market.due_ordered(kws, days, TODAY, prefix)
    assert got[:5] == kws[15:]  # never collected first
    assert got[5:] == kws[:15]  # then the oldest first
    assert len(market.run_batch(got)) == market.SA_MAX_KEYWORDS_PER_RUN == 12
    assert market.run_batch(got)[-1] == "k06"


@pytest.mark.parametrize("version", ["0.3.55", "0.3.56"])
async def test_the_post_stores_its_version_on_the_keyword_snapshot(session, version):
    shop = await _shop(session)
    await _seed(session, shop)
    await _ingest(
        session, shop, "market_search", {**_body([_card(1, 1000)]), "source_version": version}
    )
    row = (await session.execute(select(MarketKeywordSnapshot))).scalar_one()
    assert row.extra["source_version"] == version
    state = await market.last_collected(session, [KW])
    assert (KW in state.days) is (version == "0.3.56")


async def test_the_route_lists_a_prefix_keyword_as_due(session):
    from tests.domains.market_forecast.test_shopee_market_search import (
        KEYWORDS_URL,
        _auth,
        _computer,
        _version,
    )
    from tests.support.api import client_for

    shop, app, code = await _computer(session)
    session.add(_snap(KW, "0.3.55", date.today()))
    await session.commit()
    async with client_for(app) as ext:
        headers = {**await _auth(ext, code), **_version("0.3.56")}
        body = (await ext.get(KEYWORDS_URL, headers=headers)).json()
    assert body["due_keywords"] == [KW]
    assert body["last_collected_error"] is None


def _listing(keyword: str, at: datetime, pos: int, version: str | None) -> MarketListingSnapshot:
    extra: dict = {"is_ad": False}
    if version is not None:
        extra["source_version"] = version
    return MarketListingSnapshot(
        platform="shopee", keyword=keyword, sort="relevancy", page=1, pos=pos, collected_at=at,
        platform_item_id=f"i{pos}", collector="extension", extra=extra,
    )  # fmt: skip


async def test_latest_page1_prefers_a_fixed_capture_over_a_newer_prefix_one(session):
    fixed_at = datetime(2026, 12, 27, 3)
    prefix_at = fixed_at + timedelta(days=1)
    session.add_all(
        [_listing("k", fixed_at, 1, "0.3.56"), _listing("k", fixed_at, 2, "0.3.100")]
        + [_listing("k", prefix_at, 1, "0.3.55"), _listing("k", prefix_at, 2, None)]
    )
    await session.flush()
    out = await MarketListingsReadRepo(session).latest_page1(["k"])
    at, cards = out["k"]
    assert at == fixed_at
    assert [c.pos for c in cards] == [1, 2]


async def test_latest_page1_still_returns_prefix_captures_when_that_is_all_there_is(session):
    old = datetime(2026, 12, 20, 3)
    new = old + timedelta(days=3)
    session.add_all([_listing("k", old, 1, "0.3.55"), _listing("k", new, 1, None)])
    await session.flush()
    out = await MarketListingsReadRepo(session).latest_page1(["k", "absent"])
    assert out["k"][0] == new
    assert "absent" not in out


@pytest.mark.parametrize("stored", [356, ["0.3.56"], {"v": "0.3.56"}, 0.356, True])
def test_a_non_string_stored_version_counts_as_older_and_never_raises(stored):
    """A stored ``extra.source_version`` that is not a string is malformed: older, not a crash."""
    assert market.is_fixed_capture(stored) is False
