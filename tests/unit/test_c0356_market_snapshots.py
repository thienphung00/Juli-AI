"""c0356 t4 (a)+(b): a captured keyword with no organic card gets an explicit record, and a
failed last-collected read is surfaced, not turned into "everything is due". SQLite, every value
synthetic."""

from __future__ import annotations

import logging
from datetime import date
from types import SimpleNamespace
from typing import Any, cast

from sqlalchemy import select

from juli_backend.models.market import MarketKeywordSnapshot
from juli_backend.services.ingest import market
from tests.domains.market_forecast.test_shopee_market_search import (
    KW,
    _body,
    _card,
    _seed,
)
from tests.unit.test_shopee_file_datasets import _ingest, _shop

TODAY = date(2026, 12, 27)
FIXED = "0.3.56"


def _row(keyword: str, sort: str = "relevancy", *, is_ad: bool, pos: int = 1, **over: Any):
    base = {
        "keyword": keyword,
        "sort": sort,
        "page": 1,
        "pos": pos,
        "is_ad": is_ad,
        "price": 1000,
        "sold_monthly": 5,
        "shop_id": f"s{pos}",
        "category": None,
        "discount_pct": None,
        "price_before_discount": None,
    }
    return SimpleNamespace(**{**base, **over})


def test_all_ad_keyword_gets_a_no_usable_cards_record():
    rows = [_row("kw-a", is_ad=True, pos=1), _row("kw-a", is_ad=True, pos=2)]
    (record,) = market.keyword_summaries(rows, TODAY, source_version=FIXED)
    assert record["keyword"] == "kw-a"
    assert record["n_cards"] == 0
    assert record["n_shops"] == 0
    assert record["median_price_page1"] is None
    assert record["sold_monthly_median"] is None
    assert record["extra"]["reason"] == market.REASON_NO_ORGANIC_CARDS
    assert record["extra"]["source_version"] == FIXED


def test_a_keyword_with_an_organic_card_has_no_such_record():
    rows = [_row("kw-b", is_ad=True, pos=1), _row("kw-b", is_ad=False, pos=2)]
    (summary,) = market.keyword_summaries(rows, TODAY, source_version=FIXED)
    assert summary["n_cards"] == 1
    assert "reason" not in summary["extra"]


def test_record_is_per_keyword_and_sort():
    rows = [
        _row("kw-c", "relevancy", is_ad=True),
        _row("kw-c", "sales", is_ad=False),
    ]
    out = {(s["keyword"], s["sort"]): s["n_cards"] for s in market.keyword_summaries(rows, TODAY)}
    assert out == {("kw-c", "relevancy"): 0, ("kw-c", "sales"): 1}


async def test_the_all_ad_post_writes_the_record_and_it_is_not_due(session):
    shop = await _shop(session)
    await _seed(session, shop)
    rows = [_card(1, 1000, is_ad=True), _card(2, 2000, is_ad=True)]
    await _ingest(session, shop, "market_search", {**_body(rows), "source_version": FIXED})
    record = (await session.execute(select(MarketKeywordSnapshot))).scalar_one()
    assert record.n_cards == 0
    assert record.extra["reason"] == market.REASON_NO_ORGANIC_CARDS
    state = await market.last_collected(session, [KW])
    assert state.error is None
    assert market.due([KW], state.days, date(2026, 10, 31)) == []


async def test_a_later_organic_read_of_the_same_day_replaces_the_record(session):
    shop = await _shop(session)
    await _seed(session, shop)
    ads = {
        **_body([_card(1, 1000, is_ad=True)]),
        "source_version": FIXED,
        "captured_at": "2026-10-30T09:15:00+07:00",
    }
    await _ingest(session, shop, "market_search", ads)
    later = {
        **_body([_card(1, 1000), _card(2, 3000)]),
        "source_version": FIXED,
        "captured_at": "2026-10-30T09:45:00+07:00",
    }
    await _ingest(session, shop, "market_search", later)
    row = (await session.execute(select(MarketKeywordSnapshot))).scalar_one()
    assert row.n_cards == 2
    assert "reason" not in row.extra


async def test_a_later_all_ad_post_of_the_same_day_keeps_the_real_read(session):
    """A no-usable-cards record never replaces a real read of the same keyword and day."""
    shop = await _shop(session)
    await _seed(session, shop)
    real = {
        **_body([_card(1, 1000), _card(2, 3000)]),
        "source_version": FIXED,
        "captured_at": "2026-10-30T09:15:00+07:00",
    }
    await _ingest(session, shop, "market_search", real)
    later_ads = {
        **_body([_card(1, 1000, is_ad=True)]),
        "source_version": FIXED,
        "captured_at": "2026-10-30T09:45:00+07:00",
    }
    await _ingest(session, shop, "market_search", later_ads)
    row = (await session.execute(select(MarketKeywordSnapshot))).scalar_one()
    assert row.n_cards == 2
    assert "reason" not in row.extra


async def test_a_failed_last_collected_read_is_logged_and_returned(caplog):
    class Broken:
        def begin_nested(self):
            raise RuntimeError("boom")

    with caplog.at_level(logging.WARNING):
        state = await market.last_collected(cast(Any, Broken()), ["kw-a"])
    assert state.days == {}
    assert state.error == "RuntimeError"
    assert any("last_collected" in r.getMessage() for r in caplog.records)


async def test_the_route_answers_no_due_keyword_and_the_error_when_the_read_fails(
    session, monkeypatch
):
    from tests.domains.market_forecast.test_shopee_market_search import (
        KEYWORDS_URL,
        _auth,
        _computer,
        _version,
    )
    from tests.support.api import client_for

    _shop_row, app, code = await _computer(session)

    async def broken(_session, _keywords):
        return market.LastCollected(days={}, prefix_days={}, error="RuntimeError")

    monkeypatch.setattr(market, "last_collected", broken)
    async with client_for(app) as ext:
        headers = {**await _auth(ext, code), **_version(FIXED)}
        resp = await ext.get(KEYWORDS_URL, headers=headers)
    assert resp.status_code == 200
    body = resp.json()
    assert body["due_keywords"] == []
    assert body["last_collected_error"] == "RuntimeError"
