"""The Juli Connector's posts are accepted by the gateway (fast track P24, D31.3 / D31.4).

the web `contract.test.ts` pins what the extension's mapper produces
for the recon-shaped Seller Centre fixtures in
the web `*.body.json`. This posts the SAME files
through the gateway, so a field the extension sends and the gateway refuses (or
a KPI it stops mapping) fails here rather than in a seller's browser.
"""

from __future__ import annotations

import json
from datetime import datetime
from decimal import Decimal
from pathlib import Path

import pytest
from sqlalchemy import select

from juli_backend.models.ingest import PlatformDailyMetric
from juli_backend.models.ops import OpsAuditLog
from juli_backend.models.sku_keyword_daily import (
    AdsKeywordMetricsDaily,
    AdsKeywordSetting,
    SkuMetricsDaily,
)
from juli_backend.services import ingest as svc
from juli_backend.services.ingest import status as ingest_status
from juli_backend.services.ingest.gateway import IngestRejected
from tests.support.builders import make_tenant
from tests.support.consent import grant_service_consent

CONTRACT = Path(__file__).resolve().parents[2] / "tests/fixtures/web_parity/connector_contract"
NOW = datetime(2026, 10, 12, 3, 0)


def _body(name: str) -> svc.IngestBody:
    return svc.IngestBody.model_validate(json.loads((CONTRACT / name).read_text("utf-8")))


@pytest.mark.parametrize(
    ("dataset", "name", "rows"),
    [
        ("traffic_overview", "traffic_overview.body.json", 5),
        ("shop_traffic", "shop_traffic.body.json", 3),
    ],
)
async def test_the_extensions_posts_are_accepted_and_normalized(session, dataset, name, rows):
    _, shop = await make_tenant(session, platform="shopee", tiktok_shop_id=None)
    await grant_service_consent(session, shop.id)  # ADR-116 §4: the gateway requires it
    result = await svc.ingest(
        session,
        shop_id=shop.id,
        platform="shopee",
        dataset=dataset,
        body=_body(name),
        token_id=None,
        now=NOW,
    )
    assert result.rows == rows
    stored = (
        (
            await session.execute(
                select(PlatformDailyMetric).where(PlatformDailyMetric.shop_id == shop.id)
            )
        )
        .scalars()
        .all()
    )
    assert len(stored) == rows
    assert all(m.source == "extension" and m.confidence == "high" for m in stored)


async def test_overview_lands_on_the_juli_streams_with_kpis(session):
    _, shop = await make_tenant(session, platform="shopee", tiktok_shop_id=None)
    await grant_service_consent(session, shop.id)  # ADR-116 §4: the gateway requires it
    await svc.ingest(
        session,
        shop_id=shop.id,
        platform="shopee",
        dataset="traffic_overview",
        body=_body("traffic_overview.body.json"),
        token_id=None,
        now=NOW,
    )
    by_stream = {
        m.stream: m
        for m in (
            await session.execute(
                select(PlatformDailyMetric).where(PlatformDailyMetric.shop_id == shop.id)
            )
        ).scalars()
    }
    assert set(by_stream) == {"product_card", "seller_live", "seller_video", "affiliate", "ads"}
    card = by_stream["product_card"]
    assert (card.impressions, card.clicks, card.ctr, card.gmv) == (
        Decimal("3000"),
        Decimal("100"),
        Decimal("0.05"),
        Decimal("1000000"),
    )
    assert card.extra["sales_ratio"] == 0.2
    assert by_stream["ads"].extra["ads_expense"] == 50000


# -- the page readers (ADR-120 d.14) ----------------------------------------------------

READ_AT = datetime(2026, 11, 3, 5, 0)
R0_NOW = datetime(2026, 12, 13, 6, 0)


@pytest.mark.parametrize(
    ("dataset", "name", "rows"),
    [
        ("item_catalog", "item_catalog.body.json", 5),
        ("ads_campaign_daily", "ads_campaign_daily.body.json", 3),
        ("voucher_settings", "voucher_settings.body.json", 2),
        ("combo_settings", "combo_settings.body.json", 2),
    ],
)
async def test_the_page_readers_posts_are_accepted(session, dataset, name, rows):
    _, shop = await make_tenant(session, platform="shopee", tiktok_shop_id=None)
    await grant_service_consent(session, shop.id)
    result = await svc.ingest(
        session,
        shop_id=shop.id,
        platform="shopee",
        dataset=dataset,
        body=_body(name),
        token_id=None,
        now=READ_AT,
    )
    assert result.rows == rows


async def test_the_ads_daily_post_lands_as_ads_overlay_rows(session):
    _, shop = await make_tenant(session, platform="shopee", tiktok_shop_id=None)
    await grant_service_consent(session, shop.id)
    await svc.ingest(
        session,
        shop_id=shop.id,
        platform="shopee",
        dataset="ads_campaign_daily",
        body=_body("ads_campaign_daily.body.json"),
        token_id=None,
        now=READ_AT,
    )
    stored = (
        (
            await session.execute(
                select(PlatformDailyMetric).where(PlatformDailyMetric.shop_id == shop.id)
            )
        )
        .scalars()
        .all()
    )
    assert {m.stream for m in stored} == {"ads"}
    assert {m.order_type for m in stored} == {"placed"}
    main = next(m for m in stored if m.platform_source == "Chiến dịch mẫu 1")
    assert (main.impressions, main.clicks, main.orders, main.gmv) == (
        Decimal("1000"),
        Decimal("40"),
        Decimal("4"),
        Decimal("400000"),
    )
    assert main.extra["cost"] == 50000


@pytest.mark.parametrize(
    ("dataset", "name"),
    [
        ("item_snapshot", "item_snapshot.body.json"),
        ("shop_health_daily", "shop_health_daily.body.json"),
    ],
)
async def test_the_snapshot_and_health_readers_posts_are_accepted_by_the_gateway(
    session, dataset, name
):
    # Formerly "reserved, the gateway refuses" (migration 113 gave them tables).
    _, shop = await make_tenant(session, platform="shopee", tiktok_shop_id=None)
    await grant_service_consent(session, shop.id)
    result = await svc.ingest(
        session,
        shop_id=shop.id,
        platform="shopee",
        dataset=dataset,
        body=_body(name),
        token_id=None,
        now=READ_AT,
    )
    assert result.rows > 0 and result.duplicate is False


@pytest.mark.parametrize(
    ("dataset", "name", "model", "rows"),
    [
        ("sku_performance", "sku_performance.body.json", SkuMetricsDaily, 2),
        ("ads_keyword_daily", "ads_keyword_daily.body.json", AdsKeywordMetricsDaily, 2),
        ("item_performance", "item_performance.body.json", None, 2),
        ("ads_keyword_settings", "ads_keyword_settings.body.json", AdsKeywordSetting, 2),
    ],
)
async def test_the_r0_datasets_posts_are_accepted_and_stored(session, dataset, name, model, rows):
    """R0 (batch 1215): the pinned Connector bodies of the datasets below item level (and the item
    list with the Data Center alias names) go through the gateway models and land."""
    _, shop = await make_tenant(session, platform="shopee", tiktok_shop_id=None)
    await grant_service_consent(session, shop.id)
    result = await svc.ingest(
        session,
        shop_id=shop.id,
        platform="shopee",
        dataset=dataset,
        body=_body(name),
        token_id=None,
        now=R0_NOW,
    )
    assert result.rows == rows and result.duplicate is False
    if model is not None:
        stored = (
            (await session.execute(select(model).where(model.shop_id == shop.id))).scalars().all()
        )
        assert len(stored) == rows


async def test_item_traffic_sources_post_lands_on_streams_and_segments(session):
    """The pinned Connector body (one item, one day, confirmed) → stream / segment frame."""
    _, shop = await make_tenant(session, platform="shopee", tiktok_shop_id=None)
    await grant_service_consent(session, shop.id)
    body = _body("item_traffic_sources.body.json")
    result = await svc.ingest(
        session,
        shop_id=shop.id,
        platform="shopee",
        dataset="item_traffic_sources",
        body=body,
        token_id=None,
        now=datetime(2026, 11, 4, 3, 0),
    )
    assert result.rows == len(body.rows)
    stored = (
        (
            await session.execute(
                select(PlatformDailyMetric).where(PlatformDailyMetric.shop_id == shop.id)
            )
        )
        .scalars()
        .all()
    )
    assert len(stored) == len(body.rows)
    segments = {m.segment for m in stored}
    assert segments <= {
        "all",
        "search",
        "recommend",
        "my_orders",
        "cart",
        "shop_page",
        "promo",
        "other",
    }
    assert {m.stream for m in stored} <= {
        "product_card",
        "seller_live",
        "seller_video",
        "affiliate",
    }
    assert all(m.order_type == "confirmed" and m.item_id == "1001" for m in stored)
    total = next(m for m in stored if m.stream == "product_card" and m.segment == "all")
    assert (total.gmv, total.orders, total.impressions, total.clicks) == (
        Decimal("1000000"),
        Decimal("20"),
        Decimal("1000"),
        Decimal("100"),
    )
    assert total.extra["unique_product_clicks"] == 90


async def test_keyword_settings_with_a_placed_order_type_is_accepted_and_ignored(session):
    """D485: Connector 0.3.43 posts ``order_type: "placed"`` for the settings snapshot. The gateway
    accepts it for that dataset only and stores no order type (the row has no such column)."""
    _, shop = await make_tenant(session, platform="shopee", tiktok_shop_id=None)
    await grant_service_consent(session, shop.id)
    body = _body("ads_keyword_settings.body.json")
    assert body.order_type is None  # the fixed Connector sends null
    body = body.model_copy(update={"order_type": "placed"})
    result = await svc.ingest(
        session,
        shop_id=shop.id,
        platform="shopee",
        dataset="ads_keyword_settings",
        body=body,
        token_id=None,
        now=R0_NOW,
    )
    assert result.rows == 2 and result.duplicate is False
    stored = (
        (
            await session.execute(
                select(AdsKeywordSetting).where(AdsKeywordSetting.shop_id == shop.id)
            )
        )
        .scalars()
        .all()
    )
    assert len(stored) == 2
    assert not hasattr(AdsKeywordSetting, "order_type")
    # the ignored value is not part of the content hash: the null re-post is the same post
    again = await svc.ingest(
        session,
        shop_id=shop.id,
        platform="shopee",
        dataset="ads_keyword_settings",
        body=_body("ads_keyword_settings.body.json"),
        token_id=None,
        now=R0_NOW,
    )
    assert again.duplicate is True


@pytest.mark.parametrize("dataset", ["voucher_settings", "combo_settings", "order_lines"])
async def test_another_dataset_without_an_order_type_still_refuses_one(session, dataset):
    """The D485 exception is for ads_keyword_settings only."""
    _, shop = await make_tenant(session, platform="shopee", tiktok_shop_id=None)
    await grant_service_consent(session, shop.id)
    body = _body(f"{dataset}.body.json").model_copy(update={"order_type": "placed"})
    with pytest.raises(IngestRejected) as refused:
        await svc.ingest(
            session,
            shop_id=shop.id,
            platform="shopee",
            dataset=dataset,
            body=body,
            token_id=None,
            now=R0_NOW,
        )
    assert refused.value.code == "order_type_not_allowed"


async def test_sku_body_with_the_rates_dropped_by_the_mapper_is_accepted(session):
    """R0-sku-perf-invalid-rows: the Connector drops a rate outside 0..1 (a percent such as 75, or
    above 1) and keeps the counts; that body is valid and the rate lands as NULL."""
    _, shop = await make_tenant(session, platform="shopee", tiktok_shop_id=None)
    await grant_service_consent(session, shop.id)
    body = _body("sku_performance.body.json")
    for row in body.rows:
        row.pop("placed_to_paid_buyers_rate", None)
        row.pop("placed_to_confirmed_buyers_rate", None)
    result = await svc.ingest(
        session,
        shop_id=shop.id,
        platform="shopee",
        dataset="sku_performance",
        body=body,
        token_id=None,
        now=R0_NOW,
    )
    assert result.rows == len(body.rows)
    stored = (
        (await session.execute(select(SkuMetricsDaily).where(SkuMetricsDaily.shop_id == shop.id)))
        .scalars()
        .all()
    )
    assert stored and all(r.placed_to_paid_buyers_rate is None for r in stored)


async def test_invalid_rows_refusal_keeps_loc_and_type_of_the_first_rows_only(session):
    """The refusal audit row names the first failing rows (loc + error type, capped, no values)."""
    _, shop = await make_tenant(session, platform="shopee", tiktok_shop_id=None)
    await grant_service_consent(session, shop.id)
    body = _body("sku_performance.body.json")
    template = dict(body.rows[0])
    body.rows = [
        {**template, "model_id": str(1000 + i), "placed_to_paid_buyers_rate": 75 + i}
        for i in range(5)
    ]
    with pytest.raises(IngestRejected) as refused:
        await svc.ingest(
            session,
            shop_id=shop.id,
            platform="shopee",
            dataset="sku_performance",
            body=body,
            token_id=None,
            now=R0_NOW,
        )
    assert refused.value.code == "invalid_rows"
    await session.rollback()
    await ingest_status.record_refusal(
        session,
        shop_id=shop.id,
        platform="shopee",
        dataset="sku_performance",
        code=refused.value.code,
        source="extension",
        source_version="0.3.44",
        token_id=None,
        now=R0_NOW,
        problems=refused.value.errors,
    )
    await session.commit()
    (row,) = (
        (
            await session.execute(
                select(OpsAuditLog)
                .where(OpsAuditLog.action == ingest_status.ACTION_INGEST_REFUSED)
                .execution_options(populate_existing=True)
            )
        )
        .scalars()
        .all()
    )
    problems = row.after["problems"]
    assert len(problems) == ingest_status.REFUSAL_PROBLEMS_KEPT == 3
    assert problems[0]["loc"] == ["rows", 0, "placed_to_paid_buyers_rate"]
    assert all(set(p) == {"loc", "type"} for p in problems)
    dumped = str(row.after)
    assert "75" not in dumped and "1000" not in dumped  # no value, no id
