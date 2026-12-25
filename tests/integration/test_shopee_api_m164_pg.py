"""SAPI-R2 / D555 + D559 on a REAL Postgres (``fasttrack/bin/pg-test.sh`` only; the ``session``
fixture is SQLite and is built from the model, not from the migrations).

Migration 164 as deployed: ``campaign_metrics_daily.platform`` is NOT NULL, both 158 CHECKs keep
their names and refuse any platform but ``shopee`` / ``tiktok``, a Connector-style row
(``source`` NULL) with its platform is still accepted. Last in the module: upgrade -> downgrade
to 160 (the 158 rules are back: a NULL platform is accepted again) -> upgrade head. Synthetic
tenants and values only.
"""

from __future__ import annotations

import asyncio
import os

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError

from tests.support.postgres import database_url, requires_postgres

pytestmark = [requires_postgres]

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
INSERT = (
    "INSERT INTO public.campaign_metrics_daily (id, shop_id, day, campaign_id, "
    " derivation_version, source, platform) VALUES (gen_random_uuid(), :shop, :day,"
    " :campaign, 'test-v1', :source, :platform)"
)
CHECKS = (
    "SELECT conname, pg_get_constraintdef(oid) FROM pg_constraint "
    "WHERE conrelid = 'public.campaign_metrics_daily'::regclass AND contype = 'c' "
    "AND conname IN ('ck_campaign_metrics_daily_platform', "
    "'ck_campaign_metrics_daily_source_platform') ORDER BY conname"
)
NULLABLE = (
    "SELECT is_nullable FROM information_schema.columns WHERE table_schema = 'public' "
    "AND table_name = 'campaign_metrics_daily' AND column_name = 'platform'"
)


def _insert(engine, shop_id, campaign: str, *, source, platform) -> None:
    with engine.begin() as conn:
        conn.execute(
            text(INSERT),
            {
                "shop": str(shop_id),
                "day": "2026-12-20",
                "campaign": campaign,
                "source": source,
                "platform": platform,
            },
        )


def _cleanup(engine, shop_id) -> None:
    with engine.begin() as conn:
        conn.execute(
            text(
                "DELETE FROM public.campaign_metrics_daily "
                "WHERE shop_id = :shop AND campaign_id LIKE 'm164-%'"
            ),
            {"shop": str(shop_id)},
        )


def test_164_platform_is_not_null_and_both_checks_name_the_platforms(owner_engine):
    with owner_engine.connect() as conn:
        assert conn.execute(text(NULLABLE)).scalar_one() == "NO"
        checks = dict(conn.execute(text(CHECKS)).all())
    assert set(checks) == {
        "ck_campaign_metrics_daily_platform",
        "ck_campaign_metrics_daily_source_platform",
    }
    for definition in checks.values():
        assert "shopee" in definition and "tiktok" in definition
        assert "IS NULL" not in definition


def test_a_row_without_a_platform_is_refused_whatever_its_source(owner_engine, two_tenants):
    a, _b = two_tenants
    for source in (None, "api"):
        with pytest.raises(IntegrityError) as refused:
            _insert(owner_engine, a.shop_id, f"m164-null-{source}", source=source, platform=None)
        assert 'null value in column "platform"' in str(refused.value)


def test_an_unknown_platform_is_refused(owner_engine, two_tenants):
    a, _b = two_tenants
    with pytest.raises(IntegrityError) as refused:
        _insert(owner_engine, a.shop_id, "m164-lazada", source=None, platform="lazada")
    assert "ck_campaign_metrics_daily_" in str(refused.value)


def test_a_connector_row_with_its_platform_is_accepted(owner_engine, two_tenants):
    a, _b = two_tenants
    try:
        _insert(owner_engine, a.shop_id, "m164-connector", source=None, platform="shopee")
        _insert(owner_engine, a.shop_id, "m164-api", source="api", platform="tiktok")
        with owner_engine.connect() as conn:
            stored = conn.execute(
                text(
                    "SELECT campaign_id, source, platform FROM public.campaign_metrics_daily "
                    "WHERE shop_id = :shop AND campaign_id LIKE 'm164-%' ORDER BY campaign_id"
                ),
                {"shop": str(a.shop_id)},
            ).all()
        assert [tuple(r) for r in stored] == [
            ("m164-api", "api", "tiktok"),
            ("m164-connector", None, "shopee"),
        ]
    finally:
        _cleanup(owner_engine, a.shop_id)


async def test_zz_migration_164_downgrades_and_upgrades_again(owner_engine, two_tenants):
    """Alembic runs in a thread: its env must not share this test's event loop."""
    a, _b = two_tenants
    states = await asyncio.to_thread(_round_trip_164, owner_engine, a.shop_id)
    assert states == ["NO", ("YES", "accepted"), "NO"]


def _round_trip_164(engine, shop_id) -> list:
    from juli_backend.core.config.runtime import sync_database_url

    cfg = Config(os.path.join(REPO_ROOT, "alembic.ini"))
    cfg.set_main_option(
        "script_location", os.path.join(REPO_ROOT, "backend/src/juli_backend/database/migrations")
    )
    cfg.set_main_option("sqlalchemy.url", sync_database_url(database_url()))

    def nullable() -> str:
        with engine.connect() as conn:
            return conn.execute(text(NULLABLE)).scalar_one()

    command.upgrade(cfg, "head")
    states: list = [nullable()]
    command.downgrade(cfg, "160_revoke_campaigns_update")
    try:
        # the 158 rules: a Connector row (source NULL) may keep a NULL platform again
        _insert(engine, shop_id, "m164-down", source=None, platform=None)
        states.append((nullable(), "accepted"))
    finally:
        _cleanup(engine, shop_id)  # a NULL row left behind would stop the upgrade
        command.upgrade(cfg, "head")
    states.append(nullable())
    return states
