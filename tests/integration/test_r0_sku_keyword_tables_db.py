"""Batch 1215 R0.B1 (migration 154_r0_sku_keyword_daily) on Postgres.

- ``sku_metrics_daily``, ``ads_keyword_metrics_daily``, ``ads_keyword_settings`` exist with
  shop_id / business_id / platform (D467), RLS on, juli_app SELECT / INSERT / UPDATE only;
- each table's unique key refuses a second row for the same key;
- ``juli_app`` writes through the ingest writers under one shop's scope and reads that shop's rows
  only: the other tenant sees none (two tenants). Synthetic data.
"""

from __future__ import annotations

import uuid
from datetime import date, datetime
from decimal import Decimal

import pytest
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError

from tests.support.postgres import requires_postgres

pytestmark = [requires_postgres]

TABLES = ("sku_metrics_daily", "ads_keyword_metrics_daily", "ads_keyword_settings")
NOW = datetime(2026, 12, 13, 3, 0)
DAY = date(2026, 12, 11)


def _provenance(shop_id) -> dict:
    return {
        "shop_id": shop_id,
        "platform": "shopee",
        "source": "extension",
        "source_rank": 3,
        "source_version": "0.3.43",
        "mapper_version": "test",
        "raw_payload_id": None,
        "captured_at": NOW,
        "updated_at": NOW,
    }


def test_tables_have_tenant_columns_rls_and_least_privilege_grants(owner_engine):
    with owner_engine.connect() as conn:
        for table in TABLES:
            columns = {
                r[0]
                for r in conn.execute(
                    text(
                        "SELECT column_name FROM information_schema.columns "
                        "WHERE table_schema = 'public' AND table_name = :t"
                    ),
                    {"t": table},
                )
            }
            assert {"shop_id", "business_id", "platform", "source_rank", "captured_at"} <= columns
            assert conn.execute(
                text("SELECT relrowsecurity FROM pg_class WHERE oid = to_regclass(:t)"),
                {"t": f"public.{table}"},
            ).scalar()
            verbs = {
                v
                for v in ("SELECT", "INSERT", "UPDATE", "DELETE")
                if conn.execute(
                    text("SELECT has_table_privilege('juli_app', :t, :v)"),
                    {"t": f"public.{table}", "v": v},
                ).scalar()
            }
            assert verbs == {"SELECT", "INSERT", "UPDATE"}, table


def test_the_unique_key_refuses_a_second_row(owner_engine, two_tenants):
    shop_id = two_tenants[0].shop_id
    insert = text(
        "INSERT INTO public.sku_metrics_daily (id, shop_id, platform, day, item_id, model_id, "
        "source, source_rank, source_version, captured_at, updated_at) "
        "VALUES (:id, :s, 'shopee', :d, '1001', '1', 'extension', 3, '0.3.43', :n, :n)"
    )
    with owner_engine.begin() as conn:
        conn.execute(insert, {"id": uuid.uuid4(), "s": shop_id, "d": DAY, "n": NOW})
    with pytest.raises(IntegrityError), owner_engine.begin() as conn:
        conn.execute(insert, {"id": uuid.uuid4(), "s": shop_id, "d": DAY, "n": NOW})


async def test_juli_app_writes_under_the_shop_scope_and_the_other_tenant_sees_nothing(
    two_tenants,
):
    from juli_backend.database.tenant_context import with_shop_scope
    from juli_backend.services.ingest import writers
    from juli_backend.services.ingest.schemas import (
        ShopeeAdsKeywordDailyRow,
        ShopeeAdsKeywordSettingRow,
        ShopeeSkuPerformanceRow,
    )
    from tests.integration.test_ingest_two_tenant import juli_app_session

    mine, other = two_tenants[0].shop_id, two_tenants[1].shop_id
    sku = ShopeeSkuPerformanceRow.model_validate(
        {"date": "2026-12-10", "item_id": "2002", "model_id": "7", "paid_sales": "120000"}
    )
    keyword = ShopeeAdsKeywordDailyRow.model_validate(
        {"date": "2026-12-10", "campaign_id": "5001", "keyword": "kw", "click": "4"}
    )
    setting = ShopeeAdsKeywordSettingRow.model_validate(
        {"campaign_id": "5001", "keyword": "kw", "bid_price": "900"}
    )
    async with juli_app_session() as session:
        async with with_shop_scope(session, mine):
            provenance = _provenance(mine)
            await writers.write_sku_daily(session, [sku], provenance)
            await writers.write_keyword_daily(session, [keyword], provenance)
            await writers.write_keyword_settings(session, [setting], provenance)
            await session.commit()
    async with juli_app_session() as session:
        async with with_shop_scope(session, mine):
            assert (
                await session.execute(
                    text("SELECT clicks FROM public.ads_keyword_metrics_daily WHERE shop_id = :s"),
                    {"s": mine},
                )
            ).scalar_one() == Decimal(4)
            for table in TABLES:
                assert (
                    await session.execute(text(f"SELECT count(*) FROM public.{table}"))  # nosec B608
                ).scalar_one() >= 1
        async with with_shop_scope(session, other):
            for table in TABLES:
                assert (
                    await session.execute(
                        text(f"SELECT count(*) FROM public.{table} WHERE shop_id = :s"),  # nosec B608
                        {"s": mine},
                    )
                ).scalar_one() == 0
