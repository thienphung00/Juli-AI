"""ETL-B17 A5: the history walk reads orders back past the 90-day connect read, through the
poll's own order step (raw landing + canonical ``order_lines`` in the same job), until TikTok
refuses; a refusal ends only the order reads, the analytics walk goes on.

Synthetic shop and orders; the canonical writer is the real one (``order_lines``).
"""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta
from typing import Any

import pytest
from sqlalchemy import select

from juli_backend.integrations.tiktok import TikTokAPIError
from juli_backend.models.shopee_profit import ShopeeOrderLine
from juli_backend.services.ingest import order_ref
from juli_backend.services.ingest import tiktok_canonical as tc
from tests.support.shop_ingestion_fakes import FakeAnalyticsResource, make_resources
from tests.unit.test_b17_history_walk import _history
from tests.unit.test_shop_ingestion import LATEST, _count_score, _fast, _make_shop
from tests.unit.test_tiktok_canonical_sync_wiring import _order

pytestmark = pytest.mark.asyncio

VN = timedelta(hours=7)


def _ts(day: date) -> int:
    """12:00 VN on ``day``."""
    return int(datetime(day.year, day.month, day.day, 5, 0, tzinfo=UTC).timestamp())


class _WindowOrders:
    """Order search by ``create_time`` window, refusing ranges older than ``refuse_before``."""

    def __init__(self, orders: list[dict[str, Any]], *, refuse_before: int | None = None):
        self._orders = orders
        self.refuse_before = refuse_before
        self.windows: list[tuple[int | None, int | None]] = []

    def search_all(self, **kwargs: Any) -> list[dict]:
        ge, lt = kwargs.get("create_time_from"), kwargs.get("create_time_to")
        self.windows.append((ge, lt))
        if self.refuse_before is not None and ge is not None and ge < self.refuse_before:
            raise TikTokAPIError(36009004, "create_time_ge is out of the supported range")
        return [
            o
            for o in self._orders
            if (ge is None or o["create_time"] >= ge) and (lt is None or o["create_time"] < lt)
        ]


async def _setup(session, monkeypatch, label: str, *, days_back: int, refuse_days: int | None):
    monkeypatch.delenv(tc.ENABLED_ENV, raising=False)
    monkeypatch.setenv(order_ref.ENV_MASTER, "unit-test-order-ref-master-key-b17")
    shop = await _make_shop(session, label=label)
    analytics = FakeAnalyticsResource(
        prefix=label, earliest_data=LATEST - timedelta(days=days_back), products=("p1",), skus=()
    )
    orders = [
        _order(f"8{back:017d}", _ts(LATEST - timedelta(days=back))) for back in range(days_back)
    ]
    refuse = _ts(LATEST - timedelta(days=refuse_days)) if refuse_days is not None else None
    search = _WindowOrders(orders, refuse_before=refuse)
    resources = make_resources(analytics)
    resources.orders = search
    for target in (
        "tests.support.shop_ingestion_fakes.make_resources",
        "tests.unit.test_shop_ingestion.make_resources",
        "tests.unit.test_b17_history_walk.make_resources",
    ):
        monkeypatch.setattr(target, lambda *_a, **_k: resources)
    await _fast(session, shop, analytics, score_fn=_count_score)
    return shop, analytics, search


async def _order_days(session, shop) -> set[date]:
    rows = await session.execute(
        select(ShopeeOrderLine.day).where(
            ShopeeOrderLine.shop_id == shop.id, ShopeeOrderLine.platform == "tiktok"
        )
    )
    return {row[0] for row in rows.all()}


async def test_the_walk_lands_orders_older_than_the_connect_read(session, monkeypatch):
    shop, analytics, search = await _setup(
        session, monkeypatch, "b17ord", days_back=150, refuse_days=None
    )

    result = await _history(session, shop, analytics, max_chunks=20, chunk_days=60)

    assert result.done
    days = await _order_days(session, shop)
    assert min(days) == LATEST - timedelta(days=149)
    # Each history chunk asked for its own create_time window, never the open-ended one.
    history_windows = [w for w in search.windows if w[1] is not None]
    assert history_windows and all(ge < lt for ge, lt in history_windows)


async def test_a_refused_order_range_ends_the_order_reads_not_the_walk(session, monkeypatch):
    shop, analytics, search = await _setup(
        session, monkeypatch, "b17ordr", days_back=150, refuse_days=100
    )

    result = await _history(session, shop, analytics, max_chunks=20, chunk_days=60)

    assert result.done and result.reason == "no_data"
    days = await _order_days(session, shop)
    assert min(days) >= LATEST - timedelta(days=100)
    # analytics walked on past the order refusal
    from tests.unit.test_shop_ingestion import _product_days

    assert min(await _product_days(session, shop.id)) == LATEST - timedelta(days=150)
    refused_calls = [w for w in search.windows if w[0] is not None and w[0] < search.refuse_before]
    assert len(refused_calls) == 1, "one refusal ends the order reads for the run"
