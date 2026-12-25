"""ETL-B9 (D651 catch-up): a pre-0.3.52 GMV-Max-only per-product ads post reads no day.

Before 0.3.52 the ``ads`` reader posted the automatic shop-level (GMV Max) campaign's per-product
table as a COMPLETE 1-day ``ads_campaign_period`` post, which marked the day read and hid the group
campaigns' hole. The field used: each post's own ``rows[].campaign_id``, matched (by
``campaign_segment``) to the shop's ``ads_campaign_daily`` rows whose ``extra.ad_type`` is GMV Max;
plus ``source_version`` < 0.3.52. A 0.3.52 GMV Max post is ``complete: false`` itself; a post with a
group campaign row reads its day as before. Made-up ids.
"""

from __future__ import annotations

import uuid
from datetime import date, datetime
from typing import Any

import pytest

from juli_backend.models.ingest import IngestRawPayload, PlatformDailyMetric
from juli_backend.services.ingest import read_days
from juli_backend.services.ingest.mapping import campaign_segment
from tests.unit.test_connector_read_days import TODAY
from tests.unit.test_ingest_gateway import _shopee_tenant

pytestmark = pytest.mark.asyncio

GMS, MPD = "9001", "9002"
D_OLD, D_GMS_NEW, D_MIXED, D_EMPTY, D_051 = (
    date(2026, 11, 10),
    date(2026, 11, 11),
    date(2026, 11, 12),
    date(2026, 11, 13),
    date(2026, 11, 14),
)


def _ads_post(
    shop_id: uuid.UUID, day: date, campaigns: list[str], version: str, complete: bool | None = None
) -> IngestRawPayload:
    payload: dict[str, Any] = {
        "rows": [{"campaign_id": c, "item_id": "11", "campaign_name": f"C{c}"} for c in campaigns]
    }
    if complete is not None:
        payload["complete"] = complete
    return IngestRawPayload(
        id=uuid.uuid4(),
        shop_id=shop_id,
        platform="shopee",
        dataset="ads_campaign_period",
        source="extension",
        source_version=version,
        captured_at=datetime(2026, 11, 19, 1, 0),
        received_at=datetime(2026, 11, 19, 1, 0),
        period_start=day,
        period_end=day,
        granularity="period",
        order_type="placed",
        content_hash=uuid.uuid4().hex,
        row_count=len(campaigns),
        payload=payload,
    )


def _campaign_day(shop_id: uuid.UUID, campaign: str, ad_type: str) -> PlatformDailyMetric:
    return PlatformDailyMetric(
        id=uuid.uuid4(),
        shop_id=shop_id,
        platform="shopee",
        dataset="ads_campaign_daily",
        day=date(2026, 11, 10),
        item_id="",
        stream="ads",
        segment=campaign_segment(campaign),
        order_type="placed",
        extra={"ad_type": ad_type},
        source="extension",
        source_rank=3,
        source_version="0.3.47",
        confidence="high",
        captured_at=datetime(2026, 11, 19, 1, 0),
        updated_at=datetime(2026, 11, 19, 1, 0),
    )


async def test_a_pre_0_3_52_gmv_max_only_post_leaves_its_day_a_hole(session, monkeypatch):
    monkeypatch.setattr(read_days, "vietnam_today", lambda now=None: TODAY)
    _user, shop = await _shopee_tenant(session)
    session.add_all(
        [
            _campaign_day(shop.id, GMS, "product_gms"),
            _campaign_day(shop.id, MPD, "product_mpd"),
            # 0.3.47: the GMV Max table posted complete -> must not read the day
            _ads_post(shop.id, D_OLD, [GMS], "0.3.47"),
            # 0.3.51 (the keyword-reader release, before this fix) still posted it complete
            _ads_post(shop.id, D_051, [GMS], "0.3.51"),
            # 0.3.52: the GMV Max post says complete:false itself; then the group campaigns' read
            _ads_post(shop.id, D_GMS_NEW, [GMS], "0.3.52", complete=False),
            _ads_post(shop.id, D_GMS_NEW, [MPD, MPD], "0.3.52"),
            # a pre-0.3.52 post holding a group campaign row reads its day as before
            _ads_post(shop.id, D_MIXED, [GMS, MPD], "0.3.47"),
            # a post with no rows (an empty answer) reads its day as before
            _ads_post(shop.id, D_EMPTY, [], "0.3.47"),
        ]
    )
    await session.commit()

    covered = (await read_days.covered_days(session, shop.id, "shopee", TODAY))[
        "ads_campaign_period"
    ]

    assert D_OLD not in covered
    assert D_051 not in covered
    assert {D_GMS_NEW, D_MIXED, D_EMPTY} <= covered


async def test_without_campaign_types_the_post_reads_its_day(session, monkeypatch):
    # no ads_campaign_daily row names the campaign GMV Max: nothing proves the post partial
    monkeypatch.setattr(read_days, "vietnam_today", lambda now=None: TODAY)
    _user, shop = await _shopee_tenant(session)
    session.add(_ads_post(shop.id, D_OLD, [GMS], "0.3.47"))
    await session.commit()

    covered = (await read_days.covered_days(session, shop.id, "shopee", TODAY))[
        "ads_campaign_period"
    ]

    assert D_OLD in covered
