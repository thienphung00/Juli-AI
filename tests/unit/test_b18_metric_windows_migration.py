"""ETL-B18 (B18-1, static half): migration 162, metric_windows and metric_baselines.

- the revision id fits alembic (<= 32), the tree keeps ONE head (none pinned) and the deferred
  101 tail follows it;
- the additive deploy gate accepts it; literal SQL only (no f-string);
- RLS and grants as the gold day tables: SELECT, INSERT and DELETE policies on the clause of 126
  and juli_app SELECT, INSERT, DELETE (no UPDATE: the writer replaces rows); the two key indexes
  per table;
- the ORM model declares the same tables, columns and index names.
The Postgres half (round trip, RLS as juli_app, EXPLAIN of the key lookup) is
``tests/integration/test_b18_metric_windows_db.py``.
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
MIGRATION = VERSIONS / "162_b18_metric_windows.py"
DEFERRED = MIGRATION.parents[1] / "deferred/101_write_mode_backfill.py"
TABLES = ("metric_windows", "metric_baselines")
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


def test_162_fits_alembic_is_in_the_one_chain_and_the_tail_follows_the_head():
    from alembic.config import Config
    from alembic.script import ScriptDirectory

    mig = _module(MIGRATION, "m162")
    assert mig.revision == "162_b18_metric_windows" and len(mig.revision) <= 32
    script = ScriptDirectory.from_config(Config(str(REPO / "alembic.ini")))
    assert len(script.get_heads()) == 1
    assert mig.revision in {r.revision for r in script.walk_revisions()}
    assert deferred_tail_down_revision() in DEFERRED.read_text("utf-8")
    assert f"Revises: {versions_head()}" in DEFERRED.read_text("utf-8")


def test_the_sql_is_literal():
    assert F_STRING.search(MIGRATION.read_text("utf-8")) is None


def test_the_additive_gate_accepts_162():
    gate = REPO / "infra/scripts/migration_additive_gate.py"
    done = subprocess.run(
        [sys.executable, str(gate), "--migration-file", str(MIGRATION)],
        capture_output=True,
        text=True,
        check=False,
    )
    assert done.returncode == 0, done.stdout + done.stderr
    assert "ADDITIVE-ONLY: ACCEPTED" in done.stdout


def test_rls_and_grants_follow_the_gold_day_tables():
    clauses = _module(VERSIONS / "126_shopee_source_funnel.py", "m126")._CLAUSES
    up = _body("upgrade")
    for table in TABLES:
        assert f"ALTER TABLE public.{table} ENABLE ROW LEVEL SECURITY" in up
        for verb in ("SELECT", "INSERT"):
            policy = f"CREATE POLICY {table}_{verb.lower()}_public ON public.{table} FOR {verb}"
            assert f"{policy} {clauses[verb]}" in up, (table, verb)
        assert (
            f"CREATE POLICY {table}_delete_public ON public.{table} FOR DELETE {clauses['SELECT']}"
        ) in up
        assert f"GRANT SELECT, INSERT, DELETE ON public.{table} TO juli_app" in up
        assert f"{table}_update_public" not in up  # no UPDATE policy or grant
    for wider in ("GRANT ALL", "FORCE ROW LEVEL SECURITY"):
        assert wider not in up


def test_the_key_indexes_serve_one_lookup_per_shop_window_and_end_day():
    up = _body("upgrade")
    assert (
        "CREATE UNIQUE INDEX uq_metric_windows_key ON public.metric_windows "
        "(shop_id, window_days, end_day, item_id)"
    ) in up
    assert "(shop_id, window_days, end_day) WHERE item_id IS NULL" in up
    assert (
        "CREATE UNIQUE INDEX uq_metric_baselines_key ON public.metric_baselines "
        "(shop_id, window_days, end_day, item_id, metric)"
    ) in up
    assert "(shop_id, window_days, end_day, metric) WHERE item_id IS NULL" in up


def test_downgrade_drops_both_tables():
    down = _body("downgrade")
    assert "DROP TABLE IF EXISTS public.metric_baselines" in down
    assert "DROP TABLE IF EXISTS public.metric_windows" in down


def test_the_model_declares_the_migration_columns_and_indexes():
    from juli_backend.models.metric_windows import MetricBaseline, MetricWindow

    up = MIGRATION.read_text("utf-8")
    # later migrations that add a column to these tables (ETL-B3: 168)
    added = re.findall(
        r"ALTER TABLE public\.(\w+) ADD COLUMN IF NOT EXISTS (\w+)",
        (VERSIONS / "168_b3_signal_inputs.py").read_text("utf-8"),
    )
    for model in (MetricWindow, MetricBaseline):
        table = model.__table__
        block = up.split(f"CREATE TABLE public.{table.name} (")[1].split("CONSTRAINT pk_")[0]
        declared = {line.split()[0] for line in block.strip().splitlines() if line.strip()}
        declared |= {col for name, col in added if name == table.name}
        assert declared == {c.name for c in table.columns}, table.name
        assert {i.name for i in table.indexes} <= set(re.findall(r"INDEX (\w+) ON", up))


def test_window_columns_are_the_window_sum_fields():
    from juli_backend.models.metric_windows import MetricWindow
    from juli_backend.services.metrics.window_sum import WINDOW_FIELDS

    cols = {c.name for c in MetricWindow.__table__.columns}
    assert set(WINDOW_FIELDS) | {"days_with_data"} <= cols
