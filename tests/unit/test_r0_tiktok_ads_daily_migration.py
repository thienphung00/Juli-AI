"""R0-tiktok-ads T7 (D467, D471), ETL-B12: migration 158, ``campaign_metrics_daily`` gains
``platform`` and ``business_id``.

- the revision id fits alembic (<= 32) and chains on 157 (the tip's head); literal SQL; additive
  (gate accepts);
- the ORM carries both columns (nullable) and both CHECKs, by the migration's names;
- the table stays tenant-direct (RLS from 140 unchanged; 158 adds no policy and no table grant);
- 158 is the only migration naming 157 as its parent, and nothing names 158 as its parent (no
  fork; the head is read from the tree, never pinned)."""

from __future__ import annotations

import importlib.util
import re
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
MIGRATION = (
    REPO / "backend/src/juli_backend/database/migrations/versions/158_b12_tiktok_ads_daily.py"
)
F_STRING = re.compile(r"(?<![\w'])f[\"']")


def _module():
    spec = importlib.util.spec_from_file_location("m158", MIGRATION)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _body(fn: str) -> str:
    return MIGRATION.read_text("utf-8").split(f"def {fn}")[1].split("\ndef ")[0]


def test_158_fits_alembic_and_chains_on_157():
    mig = _module()
    assert mig.revision == "158_b12_tiktok_ads_daily" and len(mig.revision) <= 32
    assert mig.down_revision == "157_r1_sale_calendar"


def test_158_is_the_only_child_of_157_and_the_chain_has_one_head():
    """ETL-B12: the parked 155 re-parented on the tip; no second child of 157 forks the chain.

    The head is never pinned (R1): later migrations may chain on 158; only one head may exist.
    """
    parents, revisions = {}, set()
    for path in MIGRATION.parent.glob("*.py"):
        text = path.read_text("utf-8")
        rev = re.search(r'^revision[^=]*=\s*"([^"]+)"', text, re.M)
        down = re.search(r'^down_revision[^=]*=\s*"([^"]+)"', text, re.M)
        if rev:
            revisions.add(rev.group(1))
        if down:
            parents.setdefault(down.group(1), []).append(path.name)
    assert parents["157_r1_sale_calendar"] == [MIGRATION.name]
    assert len(revisions - set(parents)) == 1


def test_the_sql_is_literal():
    assert F_STRING.findall(MIGRATION.read_text("utf-8")) == []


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
    # RLS stays as 140 set it: 158 adds no policy and no table
    for word in ("POLICY", "create_table", "SET NOT NULL"):
        assert word not in up


def test_q153_juli_app_may_update_only_a_grants_status_and_error():
    """Owner Q153: the daily job marks a rejected grant ``needs_reauth``. Column grant only
    (the 103 / 152 precedent): ``juli_app`` can never rewrite a token or a shop."""
    up, down = _body("upgrade"), _body("downgrade")
    grant = "GRANT UPDATE (status, last_error) ON public.tiktok_business_grants TO juli_app"
    revoke = "REVOKE UPDATE (status, last_error) ON public.tiktok_business_grants FROM juli_app"
    assert up.count(grant) == 1 and down.count(revoke) == 1
    assert up.count("GRANT ") == 1  # no other grant, no table-level UPDATE
    assert "pg_roles WHERE rolname = 'juli_app'" in up and "pg_roles" in down


def test_the_orm_matches_the_migration():
    from juli_backend.models.shopee_metrics import CampaignMetricsDaily

    table = CampaignMetricsDaily.__table__
    # platform is NOT NULL since migration 160 (D559); business_id stays nullable
    assert not table.c.platform.nullable and table.c.business_id.nullable
    assert {fk.target_fullname for fk in table.c.business_id.foreign_keys} == {"businesses.id"}
    checks = {c.name for c in table.constraints if c.name}
    assert {
        "ck_campaign_metrics_daily_platform",
        "ck_campaign_metrics_daily_source_platform",
    } <= checks


def test_the_table_stays_tenant_direct():
    from juli_backend.database.tenant_scoped_tables import TABLE_CLASSIFICATION_MAP

    assert TABLE_CLASSIFICATION_MAP[("public", "campaign_metrics_daily")] == "tenant_direct"
