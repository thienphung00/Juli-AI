"""R0 (batch 1215) ingest of the silver tables below item level: SKU-days, daily DVHT Shop+
keywords and keyword settings (R0.B2, R0.B5), the 0.3.43 version gate on them, and the item
clicks / impressions filled from the Data Center alias names (R0.B3). Synthetic data only."""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from typing import Any

import pytest
from sqlalchemy import select

from juli_backend.models.ingest import PlatformDailyMetric
from juli_backend.models.sku_keyword_daily import (
    AdsKeywordMetricsDaily,
    AdsKeywordSetting,
    SkuMetricsDaily,
)
from juli_backend.services import ingest as svc
from juli_backend.services.ingest import gateway, mapping
from juli_backend.services.ingest.rate_limit import InMemoryRateGate, set_ingest_rate_gate
from tests.support.builders import make_tenant
from tests.support.consent import grant_service_consent

DAY = date(2026, 12, 11)
#: captured two days after DAY (settled) and one day after (early), naive UTC
SETTLED_AT = "2026-12-13T09:30:00+07:00"
EARLY_AT = "2026-12-12T09:30:00+07:00"
LATER_AT = "2026-12-13T11:30:00+07:00"
NOW = __import__("datetime").datetime(2026, 12, 13, 6, 0)
R0_VERSION = "0.3.43"


@pytest.fixture(autouse=True)
def no_minimum_version(monkeypatch):
    monkeypatch.setenv("CONNECTOR_MIN_VERSION", "0.0.0")


@pytest.fixture(autouse=True)
def generous_gate():
    set_ingest_rate_gate(InMemoryRateGate())
    yield
    set_ingest_rate_gate(None)


async def _shop(session):
    _user, shop = await make_tenant(session, platform="shopee", tiktok_shop_id=None)
    await grant_service_consent(session, shop.id)
    return shop


def _body(rows: list[dict[str, Any]], **over: Any) -> dict[str, Any]:
    body: dict[str, Any] = {
        "source": "extension",
        "source_version": R0_VERSION,
        "captured_at": SETTLED_AT,
        "period": {"start": DAY.isoformat(), "end": DAY.isoformat(), "granularity": "day"},
        "rows": rows,
    }
    body.update(over)
    return body


async def _ingest(session, shop, dataset: str, body: dict[str, Any]):
    return await svc.ingest(
        session,
        shop_id=shop.id,
        platform="shopee",
        dataset=dataset,
        body=svc.IngestBody.model_validate(body),
        token_id=None,
        now=NOW,
    )


async def _all(session, model, shop_id) -> list[Any]:
    stmt = select(model).where(model.shop_id == shop_id).execution_options(populate_existing=True)
    return list((await session.execute(stmt)).scalars())


def _sku(**more: Any) -> dict[str, Any]:
    return {"date": DAY.isoformat(), "item_id": "1001", "model_id": "2002", **more}


def _keyword(**more: Any) -> dict[str, Any]:
    return {
        "date": DAY.isoformat(),
        "campaign_id": "5001",
        "keyword": "kem chong nang",
        "match_type": "broad",
        **more,
    }


# -- R0.C5 / handoff (a): the version gate --------------------------------------------------------


@pytest.mark.parametrize(
    "dataset", ["sku_performance", "ads_keyword_daily", "ads_keyword_settings"]
)
def test_new_dataset_from_an_older_connector_is_refused_by_version(dataset):
    body = svc.IngestBody.model_validate(_body([], source_version="0.3.42"))
    assert gateway.refuses_for_version(dataset, body)
    assert not gateway.refuses_for_version(
        dataset, svc.IngestBody.model_validate(_body([], source_version=R0_VERSION))
    )


@pytest.mark.parametrize("dataset", ["item_performance", "shop_overview", "ads_campaign_daily"])
def test_existing_dataset_from_an_older_connector_still_passes(dataset):
    body = svc.IngestBody.model_validate(_body([], source_version="0.3.38"))
    assert not gateway.refuses_for_version(dataset, body)


def test_a_file_import_is_never_version_gated():
    body = svc.IngestBody.model_validate(_body([], source="file", source_version="x"))
    assert not gateway.refuses_for_version("sku_performance", body)


def test_new_specs_are_registered_with_their_writers():
    sku = mapping.dataset_spec("shopee", "sku_performance")
    daily = mapping.dataset_spec("shopee", "ads_keyword_daily")
    settings = mapping.dataset_spec("shopee", "ads_keyword_settings")
    assert (sku.writes, sku.granularity, sku.has_order_type) == (
        mapping.WRITE_SKU_DAILY,
        mapping.GRANULARITY_DAY,
        False,
    )
    assert (daily.writes, daily.granularity, daily.has_order_type) == (
        mapping.WRITE_KEYWORD_DAILY,
        mapping.GRANULARITY_DAY,
        True,
    )
    assert (settings.writes, settings.granularity) == (
        mapping.WRITE_KEYWORD_SETTINGS,
        mapping.GRANULARITY_PERIOD,
    )
    assert "ads_keyword_daily" in gateway.ADS_ONLY_DATASETS


# -- R0.B2 SKU-day ---------------------------------------------------------------------------------


async def test_sku_performance_upsert_idempotent(session):
    shop = await _shop(session)
    rows = [_sku(paid_sales="120000", paid_units="3"), _sku(model_id="2003", paid_units="1")]
    await _ingest(session, shop, "sku_performance", _body(rows))
    await _ingest(session, shop, "sku_performance", _body(rows, captured_at=LATER_AT))
    stored = await _all(session, SkuMetricsDaily, shop.id)
    assert sorted(r.model_id for r in stored) == ["2002", "2003"]
    first = next(r for r in stored if r.model_id == "2002")
    assert (first.paid_sales, first.paid_units) == (Decimal("120000"), Decimal("3"))
    assert first.platform == "shopee" and first.day == DAY
    # a later capture with a new value replaces the stored one
    await _ingest(
        session,
        shop,
        "sku_performance",
        _body([_sku(paid_sales="150000", paid_units="4")], captured_at="2026-12-13T12:30:00+07:00"),
    )
    again = {r.model_id: r for r in await _all(session, SkuMetricsDaily, shop.id)}
    assert again["2002"].paid_units == Decimal("4")
    assert len(again) == 2


async def test_sku_row_null_not_zero(session):
    shop = await _shop(session)
    await _ingest(session, shop, "sku_performance", _body([_sku(paid_units="2")]))
    (row,) = await _all(session, SkuMetricsDaily, shop.id)
    assert row.paid_units == Decimal("2")
    assert row.paid_sales is None and row.add_to_cart_units is None
    assert row.confirmed_buyers is None
    columns = set(SkuMetricsDaily.__table__.columns.keys())
    assert not {c for c in columns if "order" in c or "click" in c or "impression" in c}
    # a later capture that does not send a field never clears it
    await _ingest(
        session, shop, "sku_performance", _body([_sku(paid_sales="9000")], captured_at=LATER_AT)
    )
    (row,) = await _all(session, SkuMetricsDaily, shop.id)
    assert row.paid_units == Decimal("2") and row.paid_sales == Decimal("9000")


async def test_sku_older_capture_posted_later_is_ignored(session):
    shop = await _shop(session)
    await _ingest(session, shop, "sku_performance", _body([_sku(paid_units="5")]))
    await _ingest(
        session, shop, "sku_performance", _body([_sku(paid_units="1")], captured_at=EARLY_AT)
    )
    (row,) = await _all(session, SkuMetricsDaily, shop.id)
    assert row.paid_units == Decimal("5")


async def test_sku_zero_capture_never_replaces_a_settled_nonzero_day(session):
    shop = await _shop(session)
    await _ingest(session, shop, "sku_performance", _body([_sku(paid_units="5")]))
    zero = _sku(paid_units="0", paid_sales="0", placed_units="0")
    await _ingest(session, shop, "sku_performance", _body([zero], captured_at=LATER_AT))
    (row,) = await _all(session, SkuMetricsDaily, shop.id)
    assert row.paid_units == Decimal("5")


async def test_sku_settled_capture_replaces_an_early_zero_read(session):
    shop = await _shop(session)
    await _ingest(
        session, shop, "sku_performance", _body([_sku(paid_units="0")], captured_at=EARLY_AT)
    )
    await _ingest(session, shop, "sku_performance", _body([_sku(paid_units="4")]))
    (row,) = await _all(session, SkuMetricsDaily, shop.id)
    assert row.paid_units == Decimal("4")


async def test_sku_post_from_an_older_connector_writes_nothing(session):
    shop = await _shop(session)
    with pytest.raises(svc.IngestRejected) as refused:
        await _ingest(session, shop, "sku_performance", _body([_sku()], source_version="0.3.42"))
    assert "version" in str(refused.value.code)
    assert await _all(session, SkuMetricsDaily, shop.id) == []


# -- R0.B5 keywords --------------------------------------------------------------------------------


async def test_keyword_daily_upsert_daily_grain(session):
    shop = await _shop(session)
    rows = [
        _keyword(impression="900", click="30", cost="45000", direct_gmv="300000"),
        _keyword(keyword="kem duong", impression="100"),
    ]
    await _ingest(session, shop, "ads_keyword_daily", _body(rows, order_type="placed"))
    next_day = date(2026, 12, 12)
    await _ingest(
        session,
        shop,
        "ads_keyword_daily",
        _body(
            [_keyword(date=next_day.isoformat(), impression="50")],
            period={
                "start": next_day.isoformat(),
                "end": next_day.isoformat(),
                "granularity": "day",
            },
            captured_at="2026-12-13T12:00:00+07:00",
            order_type="placed",
        ),
    )
    stored = await _all(session, AdsKeywordMetricsDaily, shop.id)
    by_key = {(r.day, r.keyword): r for r in stored}
    assert len(stored) == 3
    first = by_key[(DAY, "kem chong nang")]
    assert (first.impressions, first.clicks, first.cost) == (
        Decimal("900"),
        Decimal("30"),
        Decimal("45000"),
    )
    assert first.direct_orders is None  # not sent: NULL, never 0
    assert by_key[(next_day, "kem chong nang")].impressions == Decimal("50")
    # the same day posted again replaces, never adds
    await _ingest(
        session,
        shop,
        "ads_keyword_daily",
        _body([_keyword(impression="950")], captured_at=LATER_AT, order_type="placed"),
    )
    again = {(r.day, r.keyword): r for r in await _all(session, AdsKeywordMetricsDaily, shop.id)}
    assert len(again) == 3 and again[(DAY, "kem chong nang")].impressions == Decimal("950")


async def test_keyword_daily_refuses_a_multi_day_window(session):
    shop = await _shop(session)
    window = {"start": "2026-12-05", "end": DAY.isoformat(), "granularity": "day"}
    with pytest.raises(svc.IngestRejected) as refused:
        await _ingest(
            session,
            shop,
            "ads_keyword_daily",
            _body([_keyword(impression="1")], period=window, order_type="placed"),
        )
    assert refused.value.code == "period_too_long"


async def test_keyword_settings_snapshot_latest(session):
    shop = await _shop(session)
    period = {"start": DAY.isoformat(), "end": DAY.isoformat(), "granularity": "period"}
    setting = {"campaign_id": "5001", "keyword": "kem chong nang", "match_type": "exact"}
    await _ingest(
        session,
        shop,
        "ads_keyword_settings",
        _body([{**setting, "bid_price": "1200", "keyword_state": "active"}], period=period),
    )
    await _ingest(
        session,
        shop,
        "ads_keyword_settings",
        _body([{**setting, "bid_price": "1500"}], period=period, captured_at=LATER_AT),
    )
    # an older snapshot uploaded last is ignored
    await _ingest(
        session,
        shop,
        "ads_keyword_settings",
        _body([{**setting, "bid_price": "900"}], period=period, captured_at=EARLY_AT),
    )
    (row,) = await _all(session, AdsKeywordSetting, shop.id)
    assert row.bid_price == Decimal("1500")
    assert row.keyword_state == "active"
    assert row.captured_at.isoformat().startswith("2026-12-13T04:30")


async def test_keyword_period_regression(session):
    """The window-grain ``ads_keyword_period`` path is unchanged: platform_period_metrics, no
    silver keyword row."""
    spec = mapping.dataset_spec("shopee", "ads_keyword_period")
    assert spec.writes == mapping.WRITE_PERIOD and spec.granularity == mapping.GRANULARITY_PERIOD
    assert gateway.CONNECTOR_0_3_39_DATASETS == frozenset({"ads_keyword_period"})
    body = svc.IngestBody.model_validate(_body([], source_version="0.3.39"))
    assert not gateway.refuses_for_version("ads_keyword_period", body)


# -- R0.B3 clicks / impressions from the alias names -----------------------------------------------


def test_item_performance_clicks_filled_from_aliases():
    spec = mapping.dataset_spec("shopee", "item_performance")
    row = spec.row_model.model_validate(
        {
            "date": DAY.isoformat(),
            "item_id": "1001",
            "sales": 500000,
            "extra": {
                "product_card_clicks": 120,
                "product_card_impressions": 3000,
                "add_to_cart_buyers": 9,
            },
        }
    )
    (normalized,) = mapping.normalize_rows(spec, [row])
    assert normalized.kpis["clicks"] == Decimal("120")
    assert normalized.kpis["impressions"] == Decimal("3000")
    assert normalized.kpis["add_to_cart"] == Decimal("9")
    # the payload shape is unchanged: the alias keys stay in extra
    assert normalized.extra["product_card_clicks"] == 120


def test_item_alias_never_replaces_a_canonical_value_and_never_invents_zero():
    spec = mapping.dataset_spec("shopee", "item_performance")
    row = spec.row_model.model_validate(
        {
            "date": DAY.isoformat(),
            "item_id": "1001",
            "product_clicks": 77,
            "extra": {"product_card_clicks": 120},
        }
    )
    (normalized,) = mapping.normalize_rows(spec, [row])
    assert normalized.kpis["clicks"] == Decimal("77")
    assert normalized.kpis.get("impressions") is None


async def test_item_performance_post_stores_clicks_from_aliases(session):
    shop = await _shop(session)
    row = {
        "date": DAY.isoformat(),
        "item_id": "1001",
        "sales": 1000,
        "extra": {"product_card_clicks": 12, "product_card_impressions": 400},
    }
    await _ingest(
        session,
        shop,
        "item_performance",
        _body([row], source_version="0.3.42", order_type="confirmed"),
    )
    (stored,) = await _all(session, PlatformDailyMetric, shop.id)
    assert (stored.clicks, stored.impressions) == (Decimal("12"), Decimal("400"))
