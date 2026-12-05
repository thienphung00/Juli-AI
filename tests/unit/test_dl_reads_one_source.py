"""Đo lường reads the ONE figure (owner #311, #312): a campaign-day's spend is the figure the
dashboards' ads days sum (``loaders.campaign_day_spend``), and a stored day's profit is
``stored.known_profit``. Synthetic days, invented figures."""

from __future__ import annotations

import asyncio
from datetime import date
from decimal import Decimal as D
from types import SimpleNamespace
from typing import Any

import pytest

from juli_backend.services.shopee_analytics import loaders, stored
from juli_backend.services.shopee_recommendations import measure, running

DAY = date(2026, 11, 10)


def _camp(segment: str, extra: dict[str, Any]) -> SimpleNamespace:
    return SimpleNamespace(
        day=DAY, segment=segment, order_type="placed", impressions=D(10), clicks=D(1),
        orders=D(2), gmv=D(200_000), extra={"direct_order": 1, "direct_gmv": 100_000, **extra},
        platform_source=segment,
    )  # fmt: skip


class _FakeRepo:
    rows: list[Any] = []

    def __init__(self, _session: Any) -> None:
        pass

    async def window(self, *_a: Any, **_k: Any) -> list[Any]:
        return self.rows


def test_measured_spend_equals_the_dashboards_connector_day(monkeypatch: pytest.MonkeyPatch):
    rows = [
        _camp("c1", {"cost": 100_000}),
        _camp("c2", {"cost": 40_000}),
        # a row with no `cost` but a CSV-style `ads_expense`: the dashboard day is unknown (T5),
        # Đo lường still counts 0 for the row
        _camp("c3", {"ads_expense": 70_000}),
        SimpleNamespace(**{**_camp("all", {"cost": 1}).__dict__}),
    ]
    _FakeRepo.rows = rows
    monkeypatch.setattr(loaders, "PlatformDailyMetricsRepo", _FakeRepo)
    from juli_backend.services.shopee_analytics.windows import Window

    none: Any = None

    dash = asyncio.run(loaders._connector_ad_days(none, none, Window(DAY, DAY)))
    measured = measure.campaign_days_of(rows, None)
    total = sum(float(measured[k][DAY].spend) for k in measured)
    assert total == 140_000.0
    assert dash[DAY].spend is None  # c3 states no cost: the day's spend is unknown, not 140k
    assert measured["c3"][DAY].spend == 0.0  # before: 70_000 from `ads_expense`


def test_stored_day_profit_is_the_calculation_layers_rule():
    cases: list[Any] = [
        SimpleNamespace(profit=D(-60_000), orders=3, buyer_paid_known=None),
        SimpleNamespace(profit=D(30_000), orders=3, buyer_paid_known=D(100_000)),
        SimpleNamespace(profit=D(-5_000), orders=0, buyer_paid_known=None),
        SimpleNamespace(profit=None, orders=2, buyer_paid_known=D(1)),
    ]
    for row in cases:
        known = stored.known_profit(row)
        assert running.stored_day_profit(row) == (None if known is None else float(known))
    assert stored.no_costed_order(cases[0]) and not stored.no_costed_order(cases[1])
