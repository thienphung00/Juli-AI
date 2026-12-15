"""R0-tiktok-ads T7 (D467, D471): migration 155, ``campaign_metrics_daily`` gains ``platform`` and
``business_id``.

- the revision id fits alembic (<= 32) and chains on 154; literal SQL; additive (gate accepts);
- the ORM carries both columns (nullable) and both CHECKs, by the migration's names;
- the table stays tenant-direct (RLS from 140 unchanged; 155 adds no policy and no grant);
- the single-head check needs 154 in the tree: pending integration (``test_r0_tiktok_ads_daily_db``
  covers it with the Postgres rows)."""

from __future__ import annotations

import importlib.util
import re
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
MIGRATION = (
    REPO / "backend/src/juli_backend/database/migrations/versions/155_r0_tiktok_ads_daily.py"
)
F_STRING = re.compile(r"(?<![\w'])f[\"']")


def _module():
    spec = importlib.util.spec_from_file_location("m155", MIGRATION)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _body(fn: str) -> str:
    return MIGRATION.read_text("utf-8").split(f"def {fn}")[1].split("\ndef ")[0]


def test_155_fits_alembic_and_chains_on_154():
    mig = _module()
    assert mig.revision == "155_r0_tiktok_ads_daily" and len(mig.revision) <= 32
    assert mig.down_revision == "154_r0_sku_keyword_daily"


def test_the_sql_is_literal():
    assert not F_STRING.search(MIGRATION.read_text("utf-8"))


def test_the_migration_passes_the_additive_gate():
    sys.path.insert(0, str(REPO / "infra/scripts"))
    from migration_additive_gate import evaluate_migration_paths

    result = evaluate_migration_paths([MIGRATION])
    assert [f.render() for f in result.findings] == [] and result.accepted


def test_upgrade_adds_two_nullable_columns_and_two_checks_and_downgrade_undoes_them():
    up, down = _body("upgrade"), _body("downgrade")
    assert up.count("op.add_column(") == 2 and down.count("op.drop_column(") == 2
    assert 'sa.ForeignKey("businesses.id")' in up
    for name in ("ck_campaign_metrics_daily_platform", "ck_campaign_metrics_daily_source_platform"):
        assert name in up and name in down
    assert "platform IN ('shopee', 'tiktok')" in up
    assert "source IS NULL OR platform IS NOT NULL" in up
    # RLS and grants stay as 140 set them: 155 adds no policy, grant or table
    for word in ("POLICY", "GRANT", "create_table", "SET NOT NULL"):
        assert word not in up


def test_the_orm_matches_the_migration():
    from juli_backend.models.shopee_metrics import CampaignMetricsDaily

    table = CampaignMetricsDaily.__table__
    assert table.c.platform.nullable and table.c.business_id.nullable
    assert {fk.target_fullname for fk in table.c.business_id.foreign_keys} == {"businesses.id"}
    checks = {c.name for c in table.constraints if c.name}
    assert {
        "ck_campaign_metrics_daily_platform",
        "ck_campaign_metrics_daily_source_platform",
    } <= checks


def test_the_table_stays_tenant_direct():
    from juli_backend.database.tenant_scoped_tables import TABLE_CLASSIFICATION_MAP

    assert TABLE_CLASSIFICATION_MAP[("public", "campaign_metrics_daily")] == "tenant_direct"
