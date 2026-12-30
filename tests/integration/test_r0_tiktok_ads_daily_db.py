"""R0-tiktok-ads on real Postgres, as ``juli_app`` under RLS: migration 158's columns and checks,
the idempotent TikTok campaign-day upsert, and tenant isolation of the stored rows. Synthetic
tenants, campaign ids and values only; the SQLite twin is
``tests/unit/test_r0_tiktok_ads_daily.py``.

Runs at the tip's head (158's columns; platform NOT NULL since 164). Each test writes its OWN
day (the module-scoped tenants keep rows)."""

from __future__ import annotations

from datetime import date
from decimal import Decimal

import pytest
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError

from juli_backend.database.tenant_context import with_shop_scope
from juli_backend.services.ingest import tiktok_ads
from tests.integration.test_ingest_two_tenant import juli_app_session
from tests.support.postgres import requires_postgres

pytestmark = [requires_postgres]

ROWS = (
    "SELECT campaign_id, spend::numeric, gmv::numeric, orders, platform, source, currency "
    "FROM public.campaign_metrics_daily WHERE shop_id = :shop AND day = :day ORDER BY campaign_id"
)


def _days(day: date, spend: str) -> list[tiktok_ads.CampaignDay]:
    return [
        tiktok_ads.CampaignDay(
            campaign_id="cmp-synthetic-1",
            day=day,
            ad_type=tiktok_ads.AD_TYPE_GMV_MAX_PRODUCT,
            spend=Decimal(spend),
            gmv=Decimal("300.00"),
            orders=3,
            currency="VND",
        )
    ]


async def _upsert(shop_id, days) -> int:
    async with juli_app_session() as session:
        async with with_shop_scope(session, shop_id):
            written = await tiktok_ads.upsert_campaign_days(
                session, shop_id, days, business_id=None
            )
        await session.commit()
    return written


async def _read(shop_id, day: date) -> list[tuple]:
    async with juli_app_session() as session:
        async with with_shop_scope(session, shop_id):
            result = await session.execute(text(ROWS), {"shop": str(shop_id), "day": day})
            return [tuple(r) for r in result.all()]


async def test_the_upsert_is_idempotent_and_updates_in_place(two_tenants):
    a, _b = two_tenants
    day = date(2026, 11, 2)
    assert await _upsert(a.shop_id, _days(day, "100.00")) == 1
    assert await _upsert(a.shop_id, _days(day, "100.00")) == 1
    assert await _upsert(a.shop_id, _days(day, "120.00")) == 1
    (row,) = await _read(a.shop_id, day)
    assert row == (
        "cmp-synthetic-1",
        Decimal("120.00"),
        Decimal("300.00"),
        3,
        "tiktok",
        "api",
        "VND",
    )


async def test_a_reingest_without_a_value_keeps_the_stored_one(two_tenants):
    """GAP-tiktok-campaign-days-extra-wipe: as juli_app under RLS, a re-ingest whose report
    leaves gmv, orders and currency unstated keeps the stored values; the stated spend wins."""
    a, _b = two_tenants
    day = date(2026, 11, 5)
    await _upsert(a.shop_id, _days(day, "100.00"))
    unstated = tiktok_ads.CampaignDay(
        campaign_id="cmp-synthetic-1",
        day=day,
        ad_type=tiktok_ads.AD_TYPE_GMV_MAX_PRODUCT,
        spend=Decimal("130.00"),
        gmv=None,
        orders=None,
        currency=None,
    )
    assert await _upsert(a.shop_id, [unstated]) == 1
    (row,) = await _read(a.shop_id, day)
    assert row == (
        "cmp-synthetic-1",
        Decimal("130.00"),
        Decimal("300.00"),
        3,
        "tiktok",
        "api",
        "VND",
    )


async def test_another_tenant_never_sees_the_rows(two_tenants):
    a, b = two_tenants
    day = date(2026, 11, 3)
    await _upsert(a.shop_id, _days(day, "50.00"))
    assert await _read(b.shop_id, day) == []
    async with juli_app_session() as session:
        async with with_shop_scope(session, b.shop_id):
            leaked = await session.execute(
                text("SELECT count(*) FROM public.campaign_metrics_daily WHERE shop_id = :shop"),
                {"shop": str(a.shop_id)},
            )
            assert leaked.scalar_one() == 0


async def test_an_api_row_without_a_platform_is_refused(owner_engine, two_tenants):
    a, _b = two_tenants
    with pytest.raises(IntegrityError) as excinfo:
        with owner_engine.begin() as conn:
            conn.execute(
                text(
                    "INSERT INTO public.campaign_metrics_daily (id, shop_id, day, campaign_id, "
                    " derivation_version, source) VALUES (gen_random_uuid(), :shop, '2026-11-04',"
                    " 'cmp-x', 'test-v1', 'api')"
                ),
                {"shop": str(a.shop_id)},
            )
    # migration 164 (D559): platform is NOT NULL, refused before any CHECK runs
    assert 'null value in column "platform"' in str(excinfo.value)


async def test_an_unknown_platform_is_refused(owner_engine, two_tenants):
    a, _b = two_tenants
    with pytest.raises(IntegrityError) as excinfo:
        with owner_engine.begin() as conn:
            conn.execute(
                text(
                    "INSERT INTO public.campaign_metrics_daily (id, shop_id, day, campaign_id, "
                    " derivation_version, platform) VALUES (gen_random_uuid(), :shop,"
                    " '2026-11-05', 'cmp-y', 'test-v1', 'lazada')"
                ),
                {"shop": str(a.shop_id)},
            )
    assert "ck_campaign_metrics_daily_platform" in str(excinfo.value)


async def test_q153_juli_app_updates_only_a_grants_status_and_error(owner_engine):
    """Owner Q153: column UPDATE on ``tiktok_business_grants`` (158), never a table grant."""
    with owner_engine.connect() as conn:
        columns = {
            row[0]
            for row in conn.execute(
                text(
                    "SELECT column_name FROM information_schema.role_column_grants "
                    "WHERE grantee = 'juli_app' AND table_schema = 'public' "
                    "AND table_name = 'tiktok_business_grants' AND privilege_type = 'UPDATE'"
                )
            )
        }
        table_update = conn.execute(
            text(
                "SELECT count(*) FROM information_schema.role_table_grants "
                "WHERE grantee = 'juli_app' AND table_schema = 'public' "
                "AND table_name = 'tiktok_business_grants' AND privilege_type = 'UPDATE'"
            )
        ).scalar_one()
    assert columns == {"status", "last_error"}
    assert table_update == 0
