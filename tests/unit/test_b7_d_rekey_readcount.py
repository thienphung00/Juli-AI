"""Batch 7 track D: the re-key reaches non-pollable TikTok shops (b6-gap-rekey-unpollable) and
Ops reads the soft-drift RATE over a named denominator (b6-gap-softdrift-climb). Synthetic."""

from __future__ import annotations

import importlib.util
import sys
from datetime import datetime
from pathlib import Path

from juli_backend.models.ingest import IngestDatasetStatus
from juli_backend.services import ingest as svc
from juli_backend.services.ingest import status as status_service
from juli_backend.services.ingest.schemas import DriftReport
from juli_backend.services.ingest.status import DRIFT_SOURCE_API
from juli_backend.services.ingest.tiktok_order_ref_rekey import enumerate_rekey_shops
from tests.support.api import client_for
from tests.support.builders import make_shop, make_tenant, make_user
from tests.unit.test_ops_contract_shops import _ops_client

REPO = Path(__file__).resolve().parents[2]
MIGRATION = (
    REPO
    / "backend/src/juli_backend/database/migrations/versions"
    / ("148_b7_tiktok_rekey_readcount.py")
)
NOW = datetime(2026, 12, 8, 3, 0)


async def test_the_rekey_enumeration_includes_a_shop_with_no_usable_credential(session):
    _, shop = await make_tenant(session, platform="tiktok")
    seller = await make_user(session, email="b7d-shopee@example.com")
    other_platform = await make_shop(session, seller, platform="shopee", tiktok_shop_id=None)
    inactive_user = await make_user(session, email="b7d-off@example.com")
    inactive = await make_shop(session, inactive_user, platform="tiktok", is_active=False)
    await session.flush()

    ids = {s.shop_id for s in await enumerate_rekey_shops(session)}

    assert shop.id in ids  # no credential at all: not pollable, still re-keyed
    assert other_platform.id not in ids and inactive.id not in ids


def _report(**over):
    body = {
        "platform": "tiktok",
        "dataset": "orders",
        "state": "ok",
        "source_version": "202309",
        "soft_drift": 1,
    }
    body.update(over)
    return DriftReport.model_validate(body)


async def test_the_soft_drift_rate_names_its_denominator_and_does_not_climb(session):
    _, shop = await make_tenant(session)
    for soft in (1, 0, 0, 0):  # four finished reads, one saw an unexpected field
        await svc.report_drift(
            session,
            shop_id=shop.id,
            report=_report(soft_drift=soft),
            now=NOW,
            source=DRIFT_SOURCE_API,
        )
    out = await status_service.soft_drift_rates(session, shop.id)

    assert out["denominator"] == "api_read_count"
    (row,) = out["datasets"]
    assert row["soft_drift_count"] == 1 and row["api_read_count"] == 4
    assert row["soft_drift_rate"] == 0.25
    # two more clean reads: the raw count stays, the rate falls
    for _ in range(2):
        await svc.report_drift(
            session,
            shop_id=shop.id,
            report=_report(soft_drift=0),
            now=NOW,
            source=DRIFT_SOURCE_API,
        )
    (row,) = (await status_service.soft_drift_rates(session, shop.id))["datasets"]
    assert (row["soft_drift_count"], row["soft_drift_rate"]) == (1, round(1 / 6, 4))


async def test_an_uncounted_dataset_has_no_rate_and_a_connector_report_never_counts_reads(
    session,
):
    _, shop = await make_tenant(session, platform="shopee", tiktok_shop_id=None)
    await svc.report_drift(
        session,
        shop_id=shop.id,
        report=_report(platform="shopee", dataset="traffic_overview", source_version="0.3.40"),
        now=NOW,
    )
    (row,) = (await status_service.soft_drift_rates(session, shop.id))["datasets"]
    assert row["api_read_count"] is None and row["soft_drift_rate"] is None  # unknown, not 0
    stored = (await session.execute(IngestDatasetStatus.__table__.select())).first()
    assert stored is not None


async def test_the_ops_route_returns_the_rate_with_its_denominator(session, monkeypatch):
    _, shop = await make_tenant(session)
    for soft in (1, 0):
        await svc.report_drift(
            session,
            shop_id=shop.id,
            report=_report(soft_drift=soft),
            now=NOW,
            source=DRIFT_SOURCE_API,
        )
    await session.commit()
    app = await _ops_client(session, monkeypatch, "viewer")
    async with client_for(app) as client:
        res = await client.get(f"/v1/ops/shops/{shop.id}/soft-drift")
    app.dependency_overrides.clear()
    assert res.status_code == 200, res.text
    data = res.json()["data"]
    assert data["denominator"] == "api_read_count"
    assert data["datasets"][0]["api_read_count"] == 2
    assert data["datasets"][0]["soft_drift_rate"] == 0.5


def test_148_is_literal_additive_sql_with_the_074_grants():
    spec = importlib.util.spec_from_file_location("m148", MIGRATION)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    assert mod.revision == "148_b7_tiktok_rekey_readcount" and len(mod.revision) <= 32
    sys.path.insert(0, str(REPO / "infra/scripts"))
    from migration_additive_gate import evaluate_migration_paths

    result = evaluate_migration_paths([MIGRATION])
    assert [f.render() for f in result.findings] == [] and result.accepted
    src = MIGRATION.read_text("utf-8")
    assert 'f"' not in src and "f'" not in src
    up = src.split("def upgrade")[1].split("\ndef ")[0]
    assert "ADD COLUMN api_read_count integer" in up and "NOT NULL" not in up
    assert "SECURITY DEFINER" in up and "SET search_path = pg_catalog, public" in up
    assert "REVOKE ALL ON FUNCTION public.enumerate_tiktok_shop_ids() FROM PUBLIC" in up
    assert "GRANT EXECUTE ON FUNCTION public.enumerate_tiktok_shop_ids() TO juli_app" in up
    assert (
        "SELECT s.id" in up and "INSERT" not in up and "UPDATE" not in up.replace("ALTER TABLE", "")
    )
