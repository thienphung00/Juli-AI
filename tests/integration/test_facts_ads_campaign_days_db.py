"""GAP-r4-sc-ads-extra on Postgres: ``facts.ads_campaign_days`` reads the report row's ``extra``
JSONB as the readers always did (a missing key is None, a non-numeric value stays non-numeric,
the placed row is the campaign-day). The unit tests run on SQLite, whose JSON column is text."""

from __future__ import annotations

import random
from datetime import date, datetime, timedelta
from decimal import Decimal, InvalidOperation
from typing import Any

import pytest
from sqlalchemy import insert

from juli_backend.database.tenant_context import with_shop_scope
from juli_backend.facts import ads_campaign_days as facts
from juli_backend.models.ingest import PlatformDailyMetric
from juli_backend.repositories import PlatformDailyMetricsRepo
from juli_backend.services.shopee_recommendations import measure
from tests.integration.test_ingest_two_tenant import juli_app_session
from tests.support.postgres import requires_postgres

pytestmark = [requires_postgres]

STAMP = datetime(2026, 11, 10, 5, 0)


def _row(shop_id: Any, day: date, segment: str, order_type: str, **kw: Any) -> dict[str, Any]:
    return {
        "shop_id": shop_id,
        "platform": "shopee",
        "dataset": facts.ADS_DAILY,
        "item_id": "",
        "stream": "ads",
        "source": "connector",
        "source_rank": 1,
        "source_version": "0.3.57",
        "confidence": "high",
        "captured_at": STAMP,
        "updated_at": STAMP,
        "day": day,
        "segment": segment,
        "order_type": order_type,
        "orders": Decimal(5),
        "gmv": Decimal(800),
        "impressions": Decimal(1000),
        "clicks": Decimal(50),
        **kw,
    }


async def test_the_loader_and_campaign_days_of_on_jsonb_rows(shopee_tenants, owner_engine):
    a, _b = shopee_tenants
    d1 = date(2024, 1, 1) + timedelta(days=random.randrange(300))
    d2 = d1 + timedelta(days=1)
    rows = [
        _row(a.shop_id, d1, "c1", "paid", extra={"cost": 999, "direct_order": 9}),
        _row(
            a.shop_id,
            d1,
            "c1",
            "placed",
            extra={"cost": 100, "daily_budget": 1000, "direct_order": 4, "direct_gmv": 400},
        ),  # fmt: skip
        _row(a.shop_id, d2, "c1", "placed", extra={"daily_budget": 500, "direct_order": 2}),
        _row(a.shop_id, d1, "c2", "placed", extra={"cost": "abc"}),
    ]
    with owner_engine.begin() as conn:
        conn.execute(insert(PlatformDailyMetric.__table__), rows)
    async with juli_app_session() as session:
        async with with_shop_scope(session, a.shop_id):
            days = await facts.load_campaign_days(
                PlatformDailyMetricsRepo(session), a.shop_id, d1, d2
            )
    by_key = {(d.segment, d.day, d.order_type): d for d in days}
    assert by_key[("c1", d1, "placed")].cost == 100
    assert by_key[("c1", d2, "placed")].cost is None
    assert by_key[("c1", d2, "placed")].daily_budget == 500
    assert by_key[("c2", d1, "placed")].cost == "abc"
    c1_only = [d for d in days if d.segment == "c1"]
    got = measure.campaign_days_of(c1_only, Decimal("0.5"))["c1"]
    assert (got[d1].orders, got[d1].gmv, got[d1].spend) == (2.0, 400.0, 100.0)
    assert (got[d2].orders, got[d2].gmv, got[d2].spend_unknown) == (1.0, 0.0, True)
    with pytest.raises(InvalidOperation) as excinfo:
        measure.campaign_days_of([d for d in days if d.segment == "c2"], None)
    assert type(excinfo.value) is InvalidOperation
