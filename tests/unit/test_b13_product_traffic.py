"""ETL-B13: TikTok product traffic one day at a time.

- A2: the per-product read (A-33, 202509) sends ``granularity=1D``; TikTok's default is ``ALL``
  (one aggregate interval for the window), which the daily store drops.
- A3 (gap G7): a multi-day history window stores product traffic for EVERY day in it, through
  the real writer (ETL consumer -> ``analytics_performance_intervals``), never a test fill.
- G-SPEED 0: the product list is read once per day; per-product calls stay one per window.
"""

from __future__ import annotations

from datetime import timedelta
from unittest.mock import MagicMock

import pytest
from sqlalchemy import select

from juli_backend.integrations.tiktok import analytics_shop_product_performance_path
from juli_backend.integrations.tiktok.resources.analytics import AnalyticsResource
from juli_backend.models.models import AnalyticsPerformanceInterval
from tests.support.shop_ingestion_fakes import FakeAnalyticsResource
from tests.unit.test_b17_history_walk import _history
from tests.unit.test_shop_ingestion import LATEST, _count_score, _fast, _make_shop


def test_the_per_product_read_asks_for_daily_intervals():
    client = MagicMock()
    client.get.return_value = {"performance": {"intervals": []}}
    AnalyticsResource(client).get_product_performance(
        product_id="1729000000000000001", start_date_ge="2026-06-01", end_date_lt="2026-07-01"
    )
    (path,) = client.get.call_args.args
    params = client.get.call_args.kwargs["params"]
    assert path == analytics_shop_product_performance_path("1729000000000000001")
    assert params["granularity"] == "1D"
    assert params["version"] == "202509"


@pytest.mark.asyncio
async def test_a_thirty_day_history_chunk_stores_thirty_daily_product_rows_with_traffic(session):
    shop = await _make_shop(session, label="b13g7")
    analytics = FakeAnalyticsResource(prefix="b13", earliest_data=LATEST - timedelta(days=200))
    await _fast(session, shop, analytics, score_fn=_count_score)

    result = await _history(session, shop, analytics, max_chunks=1)

    ((start, end),) = result.chunks
    assert (end - start).days == 30
    details = [
        c for c in analytics.calls["get_product_performance"] if c["start"] == start.isoformat()
    ]
    assert details and all(c["granularity"] == "1D" for c in details)

    rows = (
        await session.execute(
            select(
                AnalyticsPerformanceInterval.tiktok_product_id,
                AnalyticsPerformanceInterval.start_date,
                AnalyticsPerformanceInterval.end_date,
                AnalyticsPerformanceInterval.impressions,
            ).where(
                AnalyticsPerformanceInterval.shop_id == shop.id,
                AnalyticsPerformanceInterval.grain == "product",
                AnalyticsPerformanceInterval.start_date >= start,
                AnalyticsPerformanceInterval.start_date < end,
            )
        )
    ).all()
    assert len(rows) == 30 * len(analytics.products)
    assert all((r.end_date - r.start_date).days == 1 for r in rows)
    assert all(r.impressions is not None and r.impressions > 0 for r in rows)
    per_product = {r.tiktok_product_id for r in rows}
    assert per_product == {analytics.pid(p) for p in analytics.products}


# -- A1: the list's views and clicks in the columns (the list stays on 202605, Q191 c) -----


class _ListTraffic(FakeAnalyticsResource):
    """A-34 202605 rows carry ``total_performance.product_impressions`` / ``product_clicks``;
    the A-33 detail answers no interval at all for ``silent`` products (a day the detail has
    no traffic)."""

    def __init__(self, *, silent: frozenset[str] = frozenset(), **kwargs):
        super().__init__(**kwargs)
        self.silent = silent

    def list_product_performance_all(self, *, start_date_ge: str, end_date_lt: str) -> list[dict]:
        rows = super().list_product_performance_all(
            start_date_ge=start_date_ge, end_date_lt=end_date_lt
        )
        for row in rows:
            row["total_performance"].update(
                product_impressions=777, product_clicks=33, add_cart_count=4
            )
        return rows

    def get_product_performance(self, *, product_id, start_date_ge, end_date_lt, **kwargs):
        answer = super().get_product_performance(
            product_id=product_id,
            start_date_ge=start_date_ge,
            end_date_lt=end_date_lt,
            **kwargs,
        )
        if product_id in {self.pid(p) for p in self.silent}:
            answer["performance"]["intervals"] = []
        return answer


async def _one_day(session, shop, analytics):
    from juli_backend.workers.services.polling.analytics_range import sync_analytics_range
    from tests.support.shop_ingestion_fakes import FakeRateLimiter
    from tests.unit.test_shop_ingestion import Handoffs, _no_sleep

    await sync_analytics_range(
        resource=analytics,
        rate_limiter=FakeRateLimiter(),
        handoff_fn=Handoffs(session),
        app_id="app",
        shop_id=shop.tiktok_shop_id,
        start=LATEST,
        end_exclusive=LATEST + timedelta(days=1),
        sleep=_no_sleep,
    )
    rows = await session.execute(
        select(
            AnalyticsPerformanceInterval.tiktok_product_id,
            AnalyticsPerformanceInterval.impressions,
            AnalyticsPerformanceInterval.clicks,
        ).where(
            AnalyticsPerformanceInterval.shop_id == shop.id,
            AnalyticsPerformanceInterval.grain == "product",
            AnalyticsPerformanceInterval.start_date == LATEST,
        )
    )
    return {r.tiktok_product_id: (r.impressions, r.clicks) for r in rows.all()}


@pytest.mark.asyncio
async def test_list_views_and_clicks_land_in_the_columns_when_the_detail_has_none(session):
    shop = await _make_shop(session, label="b13list")
    analytics = _ListTraffic(prefix="b13l", products=("p1",), skus=(), silent=frozenset({"p1"}))

    stored = await _one_day(session, shop, analytics)

    assert stored == {analytics.pid("p1"): (777, 33)}


@pytest.mark.asyncio
async def test_the_detail_traffic_wins_over_the_list(session):
    shop = await _make_shop(session, label="b13wins")
    analytics = _ListTraffic(prefix="b13w", products=("p1",), skus=())

    stored = await _one_day(session, shop, analytics)

    impressions, clicks = stored[analytics.pid("p1")]
    assert impressions == 100, "A-33 detail impressions, not the list's 777"
    assert clicks != 33


def test_a_list_page_without_a_products_key_reads_as_no_products(monkeypatch):
    """PLATFORM probe 2026-12-20: with 0 products the 202605 list answers WITHOUT a
    ``products`` key (202611 sends an empty list). Both read as an empty list, never an error."""
    from juli_backend.integrations.tiktok.client import TikTokClient

    client = TikTokClient(app_key="k", app_secret="s", access_token="t", shop_cipher="c")
    pages = [
        {"latest_available_date": "2026-12-19", "next_page_token": "", "total_count": 0},
        {
            "latest_available_date": "2026-12-18",
            "next_page_token": "",
            "products": [],
            "total_count": 0,
        },
    ]
    monkeypatch.setattr(client, "get", lambda path, params=None, **_k: pages.pop(0))
    resource = AnalyticsResource(client)
    for _ in range(2):
        assert (
            resource.list_product_performance_all(
                start_date_ge="2026-12-19", end_date_lt="2026-12-20"
            )
            == []
        )
