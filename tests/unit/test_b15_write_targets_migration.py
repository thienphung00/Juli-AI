"""ETL-B15 (MIG, static half): migration 171, shop-level production-write rows (ADR-085 §3, D626).

- the revision id fits alembic (<= 32), the tree keeps ONE head and the deferred 101 tail follows
  it; the additive deploy gate accepts it; literal SQL only;
- upgrade relaxes ``tiktok_product_id`` and adds ``target_id`` on BOTH 044 and 047, with a CHECK
  naming exactly the shop-level kinds the models carry; ``production_write_shops`` gains the
  ``enabled`` off switch (default true); no grant, policy or data move;
- downgrade reverses each step (and so fails while a shop-level row exists: correct);
- the ORM models carry the same columns and checks.
The Postgres half: ``tests/integration/test_production_write_authorizations_postgres.py``.
"""

from __future__ import annotations

import importlib.util
import re
import subprocess
import sys
from pathlib import Path

from tests.support.migration_tail import deferred_tail_down_revision, versions_head

REPO = Path(__file__).resolve().parents[2]
VERSIONS = REPO / "backend/src/juli_backend/database/migrations/versions"
MIGRATION = VERSIONS / "171_b15_tiktok_write_targets.py"
DEFERRED = MIGRATION.parents[1] / "deferred/101_write_mode_backfill.py"
F_STRING = re.compile(r"(?<![\w'])f[\"']")
TABLES = ("production_write_authorizations", "production_write_audit")


def _module(path: Path, name: str):
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _body(fn: str) -> str:
    text = MIGRATION.read_text("utf-8").split(f"def {fn}")[1].split("\ndef ")[0]
    # Adjacent literals join with no space; a literal ending in "(" carries none either.
    return " ".join(text.replace('"\n', "").replace('"', "").split()).replace("( ", "(")


def test_171_fits_alembic_is_in_the_one_chain_and_the_tail_follows_the_head():
    from alembic.config import Config
    from alembic.script import ScriptDirectory

    mig = _module(MIGRATION, "m171")
    assert mig.revision == "171_b15_tiktok_write_targets" and len(mig.revision) <= 32
    assert mig.down_revision == "173_i2_category_capture"
    script = ScriptDirectory.from_config(Config(str(REPO / "alembic.ini")))
    assert len(script.get_heads()) == 1
    assert mig.revision in {r.revision for r in script.walk_revisions()}
    assert deferred_tail_down_revision() in DEFERRED.read_text("utf-8")
    assert f"Revises: {versions_head()}" in DEFERRED.read_text("utf-8")


def test_the_sql_is_literal():
    assert F_STRING.search(MIGRATION.read_text("utf-8")) is None


def test_the_additive_gate_accepts_171():
    gate = REPO / "infra/scripts/migration_additive_gate.py"
    done = subprocess.run(
        [sys.executable, str(gate), "--migration-file", str(MIGRATION)],
        capture_output=True,
        text=True,
        check=False,
    )
    assert done.returncode == 0, done.stdout + done.stderr
    assert "ADDITIVE-ONLY: ACCEPTED" in done.stdout


def test_upgrade_relaxes_both_tables_and_checks_the_shop_level_kinds():
    from juli_backend.models.plans_execution import SHOP_LEVEL_MUTATION_KINDS

    up = _body("upgrade")
    kinds = ", ".join(f"'{kind}'" for kind in SHOP_LEVEL_MUTATION_KINDS)
    for table in TABLES:
        assert f"ALTER TABLE public.{table} ALTER COLUMN tiktok_product_id DROP NOT NULL" in up
        assert f"ALTER TABLE public.{table} ADD COLUMN IF NOT EXISTS target_id varchar(100)" in up
        assert (
            f"ADD CONSTRAINT ck_{table}_product_or_shop_level CHECK "
            f"(tiktok_product_id IS NOT NULL OR mutation_kind IN ({kinds}))"
        ) in up
    assert (
        "ALTER TABLE public.production_write_shops "
        "ADD COLUMN IF NOT EXISTS enabled boolean NOT NULL DEFAULT true"
    ) in up
    for wider in ("GRANT", "POLICY", "UPDATE", "INSERT", "DELETE", "SET NOT NULL"):
        assert wider not in up, wider


def test_downgrade_reverses_every_step():
    down = _body("downgrade")
    for table in TABLES:
        assert f"DROP CONSTRAINT IF EXISTS ck_{table}_product_or_shop_level" in down
        assert f"ALTER TABLE public.{table} DROP COLUMN IF EXISTS target_id" in down
        assert f"ALTER TABLE public.{table} ALTER COLUMN tiktok_product_id SET NOT NULL" in down
    assert "ALTER TABLE public.production_write_shops DROP COLUMN IF EXISTS enabled" in down


def test_the_models_carry_the_same_shape():
    from juli_backend.models.plans_execution import (
        SHOP_LEVEL_MUTATION_KINDS,
        ProductionWriteAudit,
        ProductionWriteAuthorization,
        ProductionWriteShop,
    )
    from juli_backend.services.execution.write_kinds import SHOP_LEVEL_KINDS

    assert set(SHOP_LEVEL_MUTATION_KINDS) == SHOP_LEVEL_KINDS
    for model in (ProductionWriteAuthorization, ProductionWriteAudit):
        table = model.__table__
        assert table.c.tiktok_product_id.nullable is True
        assert table.c.target_id.nullable is True
        checks = {c.name for c in table.constraints if c.name and c.name.startswith("ck_")}
        assert f"ck_{table.name}_product_or_shop_level" in checks
    enabled = ProductionWriteShop.__table__.c.enabled
    assert enabled.nullable is False and enabled.server_default is not None
