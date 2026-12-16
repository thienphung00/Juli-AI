"""Batch 1216 t1 (D480 option a + D481): migration 156, juli_app DELETE on six tables.

- the revision id fits alembic (<= 32), chains on 154, the tree keeps ONE head (none pinned) and
  the deferred tail follows it;
- the additive deploy gate accepts it; literal SQL only;
- each DELETE policy's clause is the SELECT / UPDATE clause of 126 (read, not restated);
- downgrade revokes DELETE only (never ALL) and drops each policy.
The Postgres half (round trip, the rebuild and the cleared days as juli_app) is
``tests/integration/test_source_daily_delete_grant_db.py`` and
``tests/integration/test_juli_app_delete_grants_db.py``."""

from __future__ import annotations

import importlib.util
import re
from pathlib import Path

from tests.support.migration_tail import deferred_tail_down_revision

REPO = Path(__file__).resolve().parents[2]
VERSIONS = REPO / "backend/src/juli_backend/database/migrations/versions"
MIGRATION = VERSIONS / "156_source_daily_delete_grant.py"
DEFERRED = MIGRATION.parents[1] / "deferred/101_write_mode_backfill.py"
#: the tables 156 grants DELETE on (W3.1, then D481's ``_clear_days`` and order_ref re-key)
TABLES = (
    "source_metrics_daily",
    "shop_metrics_daily",
    "product_metrics_daily",
    "order_lines",
    "order_settlements",
    "affiliate_lines",
)

#: a Python f-string opener (``f"`` / ``f'``)
F_STRING = re.compile(r"(?<![\w'])f[\"']")


def _module(path: Path, name: str):
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _body(fn: str) -> str:
    text = MIGRATION.read_text("utf-8").split(f"def {fn}")[1].split("\ndef ")[0]
    return " ".join(text.replace('"\n', "").replace('"', "").split())


def test_156_fits_alembic_chains_on_154_and_the_tree_keeps_one_head():
    from alembic.config import Config
    from alembic.script import ScriptDirectory

    mig = _module(MIGRATION, "m156")
    assert mig.revision == "156_source_daily_delete_grant" and len(mig.revision) <= 32
    assert mig.down_revision == "154_r0_sku_keyword_daily"
    script = ScriptDirectory.from_config(Config(str(REPO / "alembic.ini")))
    assert len(script.get_heads()) == 1
    assert mig.revision in {r.revision for r in script.walk_revisions()}
    assert deferred_tail_down_revision() in DEFERRED.read_text("utf-8")


def test_the_sql_is_literal():
    assert F_STRING.search(MIGRATION.read_text("utf-8")) is None


def test_the_additive_gate_accepts_156():
    import subprocess
    import sys

    gate = REPO / "infra/scripts/migration_additive_gate.py"
    done = subprocess.run(
        [sys.executable, str(gate), "--migration-file", str(MIGRATION)],
        capture_output=True,
        text=True,
        check=False,
    )
    assert done.returncode == 0, done.stdout + done.stderr
    assert "ADDITIVE-ONLY: ACCEPTED" in done.stdout


def test_the_delete_policy_uses_the_select_and_update_clause_of_126():
    clauses = _module(VERSIONS / "126_shopee_source_funnel.py", "m126")._CLAUSES
    shop_clause = clauses["SELECT"]
    assert clauses["UPDATE"].startswith(shop_clause)
    up = _body("upgrade")
    for table in TABLES:
        assert (
            f"CREATE POLICY {table}_delete_public ON public.{table} FOR DELETE {shop_clause}"
        ) in up
        assert f"GRANT DELETE ON public.{table} TO juli_app" in up
    assert up.count("CREATE POLICY") == up.count("GRANT DELETE") == len(TABLES)
    for wider in ("GRANT ALL", "SELECT, INSERT", "FORCE ROW LEVEL SECURITY", "DROP POLICY"):
        assert wider not in up, wider


def test_downgrade_revokes_delete_only_and_drops_the_policy():
    down = _body("downgrade")
    for table in TABLES:
        assert f"REVOKE DELETE ON public.{table} FROM juli_app" in down
        assert f"DROP POLICY IF EXISTS {table}_delete_public ON public.{table}" in down
    assert "REVOKE ALL" not in down
    assert down.count("REVOKE") == down.count("DROP POLICY") == len(TABLES)
