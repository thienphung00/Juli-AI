"""c0356 t4 on a REAL Postgres (``fasttrack/bin/pg-test.sh`` only; the ``session`` fixture is
SQLite: no roles, no JSONB): the Connector-version cut is read from the stored ``extra`` and
compared NUMERICALLY (0.3.55 < 0.3.56 < 0.3.100), never as a string, by

- ``market.last_collected`` / ``market.due`` (a snapshot below 0.3.56, with no version or with a
  malformed one is NOT collected), and
- ``MarketListingsReadRepo.latest_page1`` (prefers a >= 0.3.56 capture, falls back to the newest).

Runs as ``juli_app`` as production does (reads through ``ops_role``). Every keyword is invented
and unique per test; rows are removed at the end.
"""

from __future__ import annotations

import json
import uuid
from datetime import UTC, date, datetime
from types import SimpleNamespace
from typing import Any

import pytest
from sqlalchemy import text

from juli_backend.repositories.shopee_analytics import MarketListingsReadRepo
from juli_backend.services.ingest import market
from juli_backend.services.ops.access import ops_role
from tests.support.postgres import (
    juli_app_async_sessionmaker,
    owner_sync_engine,
    requires_postgres,
)

pytestmark = [pytest.mark.asyncio, requires_postgres]
TODAY = date(2031, 6, 15)
DAY = date(2031, 6, 13)


def _keyword() -> str:
    return f"c0356-{uuid.uuid4().hex[:12]}"


def _snapshot(conn, keyword: str, extra: dict[str, Any], day: date = DAY) -> None:
    conn.execute(
        text(
            "INSERT INTO public.market_keyword_snapshots (id, platform, keyword, sort, "
            "collected_on, pages, n_cards, n_shops, extra) VALUES (:id, 'shopee', :k, "
            "'relevancy', :d, 1, 5, 3, CAST(:e AS jsonb))"
        ),
        {"id": uuid.uuid4(), "k": keyword, "d": day, "e": json.dumps(extra)},
    )


def _listing(conn, keyword: str, at: datetime, pos: int, extra: dict[str, Any]) -> None:
    conn.execute(
        text(
            "INSERT INTO public.market_listing_snapshots (id, platform, keyword, sort, page, pos, "
            "collected_at, platform_item_id, collector, extra) VALUES (:id, 'shopee', :k, "
            "'relevancy', 1, :pos, :at, :item, 'extension', CAST(:e AS jsonb))"
        ),
        {
            "id": uuid.uuid4(),
            "k": keyword,
            "pos": pos,
            "at": at,
            "item": f"i{pos}",
            "e": json.dumps(extra),
        },
    )


def _cleanup(keywords: list[str]) -> None:
    with owner_sync_engine() as engine, engine.begin() as conn:
        for table in ("market_keyword_snapshots", "market_listing_snapshots"):
            conn.execute(
                text(f"DELETE FROM public.{table} WHERE keyword = ANY(:k)"),  # nosec B608
                {"k": keywords},
            )


async def test_last_collected_and_due_compare_versions_numerically():
    cases = {
        "ok-100": {"source_version": "0.3.100"},
        "ok-56": {"source_version": "0.3.56"},
        "old-55": {"source_version": "0.3.55"},
        "old-9": {"source_version": "0.3.9"},
        "missing": {"unit": "vnd"},
        "malformed": {"source_version": "latest"},
        "non-string": {"source_version": 356},
    }
    kws = {name: _keyword() for name in cases}
    with owner_sync_engine() as engine, engine.begin() as conn:
        for name, extra in cases.items():
            _snapshot(conn, kws[name], extra)
    try:
        async with juli_app_async_sessionmaker() as factory, factory() as session:
            ordered = list(kws.values())
            state = await market.last_collected(session, ordered)
        assert state.error is None
        assert set(state.days) == {kws["ok-100"], kws["ok-56"]}
        assert set(state.prefix_days) == {kws[n] for n in cases if not n.startswith("ok")}
        due = market.due_ordered(ordered, state.days, TODAY, state.prefix_days)
        assert set(due) == set(state.prefix_days)  # every pre-fix one is due, no fixed one is
    finally:
        _cleanup(list(kws.values()))


async def test_the_no_usable_cards_record_written_by_the_post_counts_as_collected():
    keyword = _keyword()
    row = SimpleNamespace(
        keyword=keyword, category=None, sort="relevancy", page=1, pos=1, is_ad=True,
        item_id="88001", shop_id="77001", title="t", price=1000, discount_pct=None,
        rating=None, sold_text=None, sold_monthly=None, sold_lifetime=None, shop_type=None,
        brand=None, shop_title=None, image_id=None, seller_flag=None, category_path=None,
        price_min=None, price_max=None, price_before_discount=None,
    )  # fmt: skip
    body = SimpleNamespace(period=SimpleNamespace(end=DAY))
    prov = {
        "source": "extension",
        "source_version": "0.3.56",
        "captured_at": datetime(2031, 6, 13, 3, tzinfo=UTC),
    }
    try:
        async with juli_app_async_sessionmaker() as factory:
            async with factory() as session:
                await market.write_market_search(session, [row], body, prov)
                await session.commit()
            async with factory() as session:
                state = await market.last_collected(session, [keyword])
        assert state.error is None
        assert state.days == {keyword: DAY}
        with owner_sync_engine() as engine, engine.connect() as conn:
            n, extra = conn.execute(
                text("SELECT n_cards, extra FROM public.market_keyword_snapshots WHERE keyword=:k"),
                {"k": keyword},
            ).one()
        assert n == 0
        assert extra["reason"] == market.REASON_NO_ORGANIC_CARDS
        assert extra["source_version"] == "0.3.56"
    finally:
        _cleanup([keyword])


def _post_row(keyword: str, pos: int, item: str, is_ad: bool) -> SimpleNamespace:
    return SimpleNamespace(
        keyword=keyword, category=None, sort="relevancy", page=1, pos=pos, is_ad=is_ad,
        item_id=item, shop_id="77001", title="t", price=1000 * pos, discount_pct=None,
        rating=None, sold_text=None, sold_monthly=None, sold_lifetime=None, shop_type=None,
        brand=None, shop_title=None, image_id=None, seller_flag=None, category_path=None,
        price_min=None, price_max=None, price_before_discount=None,
    )  # fmt: skip


async def test_a_later_all_ad_post_of_the_same_day_keeps_the_real_read_on_postgres():
    """The upsert's guard (a no-usable-cards record never replaces a real read of the same
    keyword and day) holds in real Postgres SQL, not only on SQLite."""
    keyword = _keyword()
    body = SimpleNamespace(period=SimpleNamespace(end=DAY))

    def prov(hour: int) -> dict[str, Any]:
        return {
            "source": "extension",
            "source_version": "0.3.56",
            "captured_at": datetime(2031, 6, 13, hour, tzinfo=UTC),
        }

    real = [_post_row(keyword, 1, "88011", False), _post_row(keyword, 2, "88012", False)]
    all_ad = [_post_row(keyword, 1, "88013", True)]
    try:
        async with juli_app_async_sessionmaker() as factory:
            async with factory() as session:
                await market.write_market_search(session, real, body, prov(3))
                await session.commit()
            async with factory() as session:
                await market.write_market_search(session, all_ad, body, prov(4))
                await session.commit()
        with owner_sync_engine() as engine, engine.connect() as conn:
            n, extra = conn.execute(
                text("SELECT n_cards, extra FROM public.market_keyword_snapshots WHERE keyword=:k"),
                {"k": keyword},
            ).one()
        assert n == 2
        assert "reason" not in extra
    finally:
        _cleanup([keyword])


async def test_latest_page1_prefers_a_fixed_capture_and_falls_back_to_the_newest():
    mixed, only_old = _keyword(), _keyword()
    fixed_at, prefix_at = datetime(2031, 6, 10, 3), datetime(2031, 6, 14, 3)
    with owner_sync_engine() as engine, engine.begin() as conn:
        for pos, version in ((1, "0.3.100"), (2, "0.3.56")):
            _listing(conn, mixed, fixed_at, pos, {"source_version": version})
        for pos, extra in ((1, {"source_version": "0.3.55"}), (2, {})):
            _listing(conn, mixed, prefix_at, pos, extra)
        _listing(conn, only_old, fixed_at, 1, {"source_version": "0.3.9"})
        _listing(conn, only_old, prefix_at, 1, {"source_version": "0.3.55"})
    try:
        async with juli_app_async_sessionmaker() as factory, factory() as session:
            async with ops_role(session):
                out = await MarketListingsReadRepo(session).latest_page1([mixed, only_old, "none"])
        assert out[mixed][0] == fixed_at
        assert [c.pos for c in out[mixed][1]] == [1, 2]
        assert out[only_old][0] == prefix_at  # nothing fixed: the newest, never excluded
        assert "none" not in out
    finally:
        _cleanup([mixed, only_old])
