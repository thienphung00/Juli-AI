"""Batch 6 T6-G (B6-11c): migration 146 on Postgres.

- the two soft-drift columns exist, nullable, no default; the table keeps its RLS and grants;
- ``juli_app`` writes the count through ``report_drift`` under the shop scope (both platforms);
- last: ``downgrade`` to 143 drops the columns, ``upgrade head`` restores them.
"""

from __future__ import annotations

import os
import uuid
from datetime import datetime
from pathlib import Path

import pytest
from sqlalchemy import text

from tests.support.postgres import requires_postgres

pytestmark = [requires_postgres]

REPO_ROOT = Path(__file__).resolve().parents[2]
TABLE = "ingest_dataset_status"
COLUMNS = ("soft_drift_count", "soft_drift_at")
NOW = datetime(2026, 12, 7, 3, 0)


def _columns(owner_engine) -> dict[str, tuple[str, str, str | None]]:
    with owner_engine.connect() as conn:
        return {
            r.column_name: (r.is_nullable, r.data_type, r.column_default)
            for r in conn.execute(
                text(
                    "SELECT column_name, is_nullable, data_type, column_default "
                    "FROM information_schema.columns "
                    "WHERE table_schema = 'public' AND table_name = :t AND column_name = ANY(:c)"
                ),
                {"t": TABLE, "c": list(COLUMNS)},
            )
        }


def test_the_columns_are_nullable_without_default_and_the_table_keeps_rls_and_grants(
    owner_engine,
):
    assert _columns(owner_engine) == {
        "soft_drift_count": ("YES", "integer", None),
        "soft_drift_at": ("YES", "timestamp without time zone", None),
    }
    with owner_engine.connect() as conn:
        assert conn.execute(
            text(f"SELECT relrowsecurity FROM pg_class WHERE oid = 'public.{TABLE}'::regclass")  # nosec B608
        ).scalar()
        verbs = {
            v
            for v in ("SELECT", "INSERT", "UPDATE", "DELETE")
            if conn.execute(
                text("SELECT has_table_privilege('juli_app', :t, :v)"),
                {"t": f"public.{TABLE}", "v": v},
            ).scalar()
        }
    assert verbs == {"SELECT", "INSERT", "UPDATE"}


async def test_juli_app_counts_soft_drift_for_both_platforms_under_the_shop_scope(
    owner_engine, two_tenants
):
    from juli_backend.database.tenant_context import with_shop_scope
    from juli_backend.services.ingest.schemas import DriftReport
    from juli_backend.services.ingest.status import DRIFT_SOURCE_API, report_drift
    from tests.integration.test_ingest_two_tenant import juli_app_session

    shop_id = two_tenants[0].shop_id
    async with juli_app_session() as session:
        async with with_shop_scope(session, shop_id):
            await report_drift(
                session,
                shop_id=shop_id,
                report=DriftReport(
                    platform="tiktok",
                    dataset="orders",
                    state="ok",
                    source_version="202309",
                    unexpected=["orders[].new_field"],
                    soft_drift=1,
                ),
                now=NOW,
                source=DRIFT_SOURCE_API,
            )
            await report_drift(
                session,
                shop_id=shop_id,
                report=DriftReport(
                    platform="shopee",
                    dataset="traffic_overview",
                    state="ok",
                    source_version="0.3.40",
                    soft_drift=2,
                ),
                now=NOW,
            )
        await session.commit()
    with owner_engine.connect() as conn:
        rows = {
            r.platform: (r.soft_drift_count, r.soft_drift_at)
            for r in conn.execute(
                text(
                    "SELECT platform, soft_drift_count, soft_drift_at "
                    "FROM public.ingest_dataset_status WHERE shop_id = :s"
                ),
                {"s": str(shop_id)},
            )
        }
    assert rows == {"tiktok": (1, NOW), "shopee": (2, NOW)}


def test_zz_downgrade_drops_the_columns_and_upgrade_restores_them(owner_engine):
    """Last in the module: downgrade to 143, then back to head."""
    from alembic import command
    from alembic.config import Config

    from juli_backend.core.config.runtime import sync_database_url

    cfg = Config(str(REPO_ROOT / "alembic.ini"))
    cfg.set_main_option(
        "script_location", str(REPO_ROOT / "backend/src/juli_backend/database/migrations")
    )
    cfg.set_main_option("sqlalchemy.url", sync_database_url(os.environ["DATABASE_URL"]))

    assert set(_columns(owner_engine)) == set(COLUMNS)
    command.downgrade(cfg, "143_order_status_nullable")
    try:
        assert _columns(owner_engine) == {}
        with owner_engine.connect() as conn:  # the table and its other columns stay
            assert conn.execute(text(f"SELECT to_regclass('public.{TABLE}')")).scalar()  # nosec B608
    finally:
        command.upgrade(cfg, "head")
    assert set(_columns(owner_engine)) == set(COLUMNS)
    assert uuid.UUID(int=0)  # (keeps the import used when the DB tests are skipped)


@pytest.mark.parametrize("column", COLUMNS)
def test_the_model_matches_the_migration(column):
    from juli_backend.models.ingest import IngestDatasetStatus

    assert IngestDatasetStatus.__table__.c[column].nullable is True
