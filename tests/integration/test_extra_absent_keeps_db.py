"""t6a (batch-1227-connector-0357, S1 ruling 2026-12-30): an absent key in a later post means "not
stated": the earlier stated figure stays, never a wipe, never 0 (owner 0357 scope, 2026-12-28).

On real Postgres, as ``juli_app`` under RLS, through the gateway: the ``extra`` JSONB merges key by
key on every stream (day and period path), on ``platform_product_flags`` and ``sku_metrics_daily``;
a re-post of the same market capture keeps the card fields it does not state; and
``shop_metrics_daily.detail.cancelled_*`` survives the gold rebuild. Synthetic tenants and numbers
only; every test writes its own day.
"""

from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal
from types import SimpleNamespace

import pytest
from sqlalchemy import text

from juli_backend.database.tenant_context import with_shop_scope
from juli_backend.services.ingest import market
from juli_backend.services.ingest.schemas import ShopeeMarketSearchRow
from juli_backend.services.shopee_analytics import materialize
from tests.integration.test_ingest_two_tenant import juli_app_session
from tests.integration.test_shopee_precedence_db import _body, _post, _query
from tests.support.postgres import juli_app_async_sessionmaker, requires_postgres

pytestmark = [requires_postgres]

EARLY = "2026-11-02T07:00:00+07:00"
LATE = "2026-11-03T07:00:00+07:00"
LATER = "2026-11-03T09:00:00+07:00"

DAY_ROW = (
    "SELECT gmv::int, (extra->>'cancelled_sales')::int, (extra->>'cancelled_orders')::int, "
    "(extra->>'returned_sales')::int, source_version FROM public.platform_daily_metrics "
    "WHERE dataset = 'shop_overview' AND day = :day AND order_type = 'confirmed'"
)


def _overview(day: str, captured_at: str, version: str, **fields) -> dict:
    body = _body(
        [{"date": day, **fields}],
        source="extension",
        day=day,
        captured_at=captured_at,
        order_type="confirmed",
    )
    body["source_version"] = version
    return body


async def test_day_non_ads_post_without_cancelled_keeps_stored(shopee_tenants):
    """A1: the 0.3.46 shape -- a later, equal-rank post of the same day with figures but no
    cancelled / returned keys keeps the stored keys; its own figures win."""
    a, _b = shopee_tenants
    day = "2026-10-14"
    stated = {"cancelled_sales": 50000, "cancelled_orders": 2, "returned_sales": 7000}
    await _post(a.shop_id, "shop_overview", _overview(day, EARLY, "0.3.45", sales=900, **stated))
    await _post(a.shop_id, "shop_overview", _overview(day, LATE, "0.3.46", sales=1000, orders=9))
    rows = await _query(a.shop_id, DAY_ROW, day=date.fromisoformat(day))
    assert [tuple(r) for r in rows] == [(1000, 50000, 2, 7000, "0.3.46")]


async def test_day_post_stating_cancelled_updates(shopee_tenants):
    """A1: a later post that states the key updates it (the winner's key replaces)."""
    a, _b = shopee_tenants
    day = "2026-10-15"
    await _post(
        a.shop_id,
        "shop_overview",
        _overview(day, EARLY, "0.3.45", sales=900, cancelled_sales=50000, cancelled_orders=2),
    )
    await _post(a.shop_id, "shop_overview", _overview(day, LATE, "0.3.46", sales=1000))
    await _post(
        a.shop_id,
        "shop_overview",
        _overview(day, LATER, "0.3.47", sales=1000, cancelled_sales=60000, cancelled_orders=3),
    )
    rows = await _query(a.shop_id, DAY_ROW, day=date.fromisoformat(day))
    assert [tuple(r) for r in rows] == [(1000, 60000, 3, None, "0.3.47")]


PERIOD_ROW = (
    "SELECT gmv::int, (extra->>'cancelled_sales')::int, source_version "
    "FROM public.platform_period_metrics WHERE dataset = 'shop_overview_period' "
    "AND period_start = :start AND order_type = 'confirmed'"
)


def _period(captured_at: str, version: str, **fields) -> dict:
    body = _body(
        [fields],
        source="extension",
        day="2026-09-01",
        end="2026-09-30",
        granularity="period",
        captured_at=captured_at,
        order_type="confirmed",
    )
    body["source_version"] = version
    return body


async def test_period_post_without_key_keeps_stored(shopee_tenants):
    """A2: the period path keeps a key a later equal-rank post does not state."""
    a, _b = shopee_tenants
    await _post(
        a.shop_id,
        "shop_overview_period",
        _period(EARLY, "0.3.45", sales=30000, cancelled_sales=4000),
    )
    await _post(a.shop_id, "shop_overview_period", _period(LATE, "0.3.46", sales=31000))
    rows = await _query(a.shop_id, PERIOD_ROW, start=date(2026, 9, 1))
    assert [tuple(r) for r in rows] == [(31000, 4000, "0.3.46")]


ADS_ROW = (
    "SELECT impressions::int, (extra->>'cpc')::int, (extra->>'daily_budget')::int "
    "FROM public.platform_daily_metrics WHERE dataset = 'ads_campaign_daily' AND day = :day "
    "AND stream = 'ads'"
)


async def test_ads_rows_merge_unchanged(shopee_tenants):
    """A3 regression (D560 unchanged): an equal-rank later ads post without cpc keeps it, and an
    equal-rank OLDER post only adds a key the row lacks (every other column stays)."""
    a, _b = shopee_tenants
    day = "2026-10-16"

    def campaign(captured_at: str, **fields) -> dict:
        row = {"date": day, "campaign_id": "9101", "campaign_name": "Synthetic campaign", **fields}
        return _body(
            [row], source="extension", day=day, captured_at=captured_at, order_type="placed"
        )

    await _post(a.shop_id, "ads_campaign_daily", campaign(LATE, impression=1100, cpc=1300))
    await _post(a.shop_id, "ads_campaign_daily", campaign(LATER, impression=1200))
    await _post(a.shop_id, "ads_campaign_daily", campaign(EARLY, impression=1, daily_budget=9000))
    rows = await _query(a.shop_id, ADS_ROW, day=date.fromisoformat(day))
    assert [tuple(r) for r in rows] == [(1200, 1300, 9000)]


async def test_detail_cancelled_survives_materialize(shopee_tenants):
    """A6: after the A1 scenario the gold rebuild still states the day's cancelled figures."""
    a, _b = shopee_tenants
    day = "2026-10-17"
    await _post(
        a.shop_id,
        "shop_overview",
        _overview(
            day, EARLY, "0.3.45", sales=900, orders=8, cancelled_sales=50000, cancelled_orders=2
        ),
    )
    await _post(a.shop_id, "shop_overview", _overview(day, LATE, "0.3.46", sales=1000, orders=9))
    async with juli_app_async_sessionmaker() as factory, factory() as session:
        async with with_shop_scope(session, a.shop_id):
            await materialize.rebuild_days(session, a.shop_id, [date.fromisoformat(day)])
            await session.commit()
    rows = await _query(
        a.shop_id,
        "SELECT detail::jsonb->>'cancelled_gmv', detail::jsonb->>'cancelled_orders' "
        "FROM public.shop_metrics_daily WHERE day = :day AND order_type = 'confirmed'",
        day=date.fromisoformat(day),
    )
    assert [tuple(r) for r in rows] == [("50000", "2")]


FLAG_ROW = (
    "SELECT extra->>'rank', extra->>'score' FROM public.platform_product_flags "
    "WHERE item_id = '5501' AND flag = 'new_product'"
)


async def test_product_flags_extra_keeps_absent_key(shopee_tenants):
    """A4: a later flag post without a key keeps it; a stated key updates."""
    a, _b = shopee_tenants

    def flags(captured_at: str, extra: dict) -> dict:
        return _body(
            [{"item_id": "5501", "flag": "new_product", "extra": extra}],
            source="extension",
            day="2026-10-01",
            end="2026-10-07",
            granularity="period",
            captured_at=captured_at,
        )

    await _post(a.shop_id, "product_flags", flags(EARLY, {"rank": 3, "score": 7}))
    await _post(a.shop_id, "product_flags", flags(LATE, {"score": 8}))
    rows = await _query(a.shop_id, FLAG_ROW)
    assert [tuple(r) for r in rows] == [("3", "8")]


SKU_ROW = (
    "SELECT placed_sales::int, (extra->>'repeat_rate')::numeric, (extra->>'repeat_days')::int "
    "FROM public.sku_metrics_daily WHERE item_id = '6601' AND model_id = '7701' AND day = :day"
)


async def test_sku_performance_extra_keeps_absent_key(shopee_tenants):
    """A4: a later SKU-day post without an ``extra`` key keeps it; its own figures win."""
    a, _b = shopee_tenants
    day = "2026-10-18"

    def sku(captured_at: str, sales: int, extra: dict) -> dict:
        row = {"date": day, "item_id": "6601", "model_id": "7701", "placed_sales": sales}
        body = _body(
            [{**row, "extra": extra}], source="extension", day=day, captured_at=captured_at
        )
        body["source_version"] = "0.3.57"  # sku_performance is read by Connector 0.3.43+
        return body

    await _post(
        a.shop_id, "sku_performance", sku(EARLY, 500, {"repeat_rate": 0.25, "repeat_days": 9})
    )
    await _post(a.shop_id, "sku_performance", sku(LATE, 600, {"repeat_days": 10}))
    rows = await _query(a.shop_id, SKU_ROW, day=date.fromisoformat(day))
    assert [tuple(r) for r in rows] == [(600, Decimal("0.25"), 10)]


SKU_CHANGED = (
    "SELECT updated_at FROM public.sku_metrics_daily "
    "WHERE item_id = '6601' AND model_id = '7701' AND day = :day"
)


async def test_sku_change_time_follows_the_merged_extra(shopee_tenants):
    """The change time reads the MERGED extra: a winning post that drops a key and changes no
    figure changes nothing (updated_at kept); one that adds a key moves it."""
    a, _b = shopee_tenants
    day = "2026-10-19"

    def sku(captured_at: str, extra: dict) -> dict:
        row = {"date": day, "item_id": "6601", "model_id": "7701", "placed_sales": 500}
        body = _body(
            [{**row, "extra": extra}], source="extension", day=day, captured_at=captured_at
        )
        body["source_version"] = "0.3.57"
        return body

    async def changed_at():
        (row,) = await _query(a.shop_id, SKU_CHANGED, day=date.fromisoformat(day))
        return row[0]

    await _post(a.shop_id, "sku_performance", sku(EARLY, {"repeat_rate": 0.25, "repeat_days": 9}))
    first = await changed_at()
    await _post(a.shop_id, "sku_performance", sku(LATE, {"repeat_days": 9}))
    assert await changed_at() == first  # merged extra == stored: no change
    await _post(a.shop_id, "sku_performance", sku(LATER, {"repeat_days": 9, "new_key": 1}))
    assert await changed_at() > first  # a key really added: a change


async def test_market_listing_same_capture_repost_keeps_stated_fields():
    """A5: a re-post of the SAME capture (same key, ``collected_at`` included) that omits a card's
    rating / sold figures keeps the stored ones; a stated field updates. A later capture is a new
    snapshot row (nothing carried over)."""
    keyword = f"t6a-{datetime.now().strftime('%H%M%S%f')}"
    captured = datetime(2031, 6, 13, 3, 0)
    body = SimpleNamespace(period=SimpleNamespace(end=date(2031, 6, 13)))
    provenance = {"source": "extension", "captured_at": captured, "source_version": "0.3.57"}
    full = ShopeeMarketSearchRow(
        keyword=keyword,
        pos=1,
        item_id="8801",
        title="Synthetic card",
        price=Decimal(120000),
        rating=Decimal("4.8"),
        sold_monthly=40,
        sold_text="40",
    )
    thin = ShopeeMarketSearchRow(
        keyword=keyword, pos=1, item_id="8801", title="Synthetic card", price=Decimal(125000)
    )
    later = {**provenance, "captured_at": datetime(2031, 6, 14, 3, 0)}
    try:
        async with juli_app_async_sessionmaker() as factory:
            for rows, prov in (([full], provenance), ([thin], provenance), ([thin], later)):
                async with factory() as session:
                    await market.write_market_search(session, rows, body, prov)
                    await session.commit()
        async with juli_app_session() as session:
            from juli_backend.core.ops_access import ops_role

            async with ops_role(session):
                got = (
                    await session.execute(
                        text(
                            "SELECT collected_at, price::int, rating, sold_monthly, sold_text "
                            "FROM public.market_listing_snapshots WHERE keyword = :k "
                            "ORDER BY collected_at"
                        ),
                        {"k": keyword},
                    )
                ).all()
    finally:
        from tests.integration.test_c0356_market_version_pg import _cleanup

        _cleanup([keyword])
    assert [tuple(r) for r in got] == [
        (captured, 125000, Decimal("4.8"), 40, "40"),
        (datetime(2031, 6, 14, 3, 0), 125000, None, None, None),
    ]


@pytest.mark.parametrize("dataset", ["shop_overview"])
async def test_explicit_null_open_extra_key_wins_by_rank(shopee_tenants, dataset):
    """Ruling 4: a key the winning post states as null (open ``extra`` only; typed figures never
    arrive null) replaces the stored value, as D560 does today."""
    a, _b = shopee_tenants
    day = "2026-10-19"
    first = _overview(day, EARLY, "0.3.45", sales=900, cancelled_sales=50000)
    first["rows"][0]["extra"] = {"open_figure": 5}
    later = _overview(day, LATE, "0.3.46", sales=1000)
    later["rows"][0]["extra"] = {"open_figure": None}
    await _post(a.shop_id, dataset, first)
    await _post(a.shop_id, dataset, later)
    rows = await _query(
        a.shop_id,
        "SELECT extra ? 'open_figure', extra->'open_figure', (extra->>'cancelled_sales')::int "
        "FROM public.platform_daily_metrics WHERE dataset = 'shop_overview' AND day = :day",
        day=date.fromisoformat(day),
    )
    assert [(r[0], r[1], r[2]) for r in rows] == [(True, None, 50000)]
