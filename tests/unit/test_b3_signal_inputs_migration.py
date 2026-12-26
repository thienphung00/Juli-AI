"""ETL-B3 (MIG, static half): migration 168, the affiliate columns of metric_windows.

- the revision id fits alembic (<= 32), the tree keeps ONE head and the deferred 101 tail follows
  it; the additive deploy gate accepts it; literal SQL only;
- it adds two nullable columns and changes no grant or policy (no UPDATE: the one writer replaces
  rows); downgrade drops both;
- the ORM model and ``WINDOW_FIELDS`` carry the same columns.
The Postgres half (round trip on a real database):
``tests/integration/test_b3_signal_inputs_db.py``.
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
MIGRATION = VERSIONS / "168_b3_signal_inputs.py"
DEFERRED = MIGRATION.parents[1] / "deferred/101_write_mode_backfill.py"
F_STRING = re.compile(r"(?<![\w'])f[\"']")
COLUMNS = {"affiliate_gmv": "numeric(18, 2)", "affiliate_orders": "bigint"}


def _module(path: Path, name: str):
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _body(fn: str) -> str:
    text = MIGRATION.read_text("utf-8").split(f"def {fn}")[1].split("\ndef ")[0]
    return " ".join(text.replace('"\n', "").replace('"', "").split())


def test_168_fits_alembic_is_in_the_one_chain_and_the_tail_follows_the_head():
    from alembic.config import Config
    from alembic.script import ScriptDirectory

    mig = _module(MIGRATION, "m168")
    assert mig.revision == "168_b3_signal_inputs" and len(mig.revision) <= 32
    script = ScriptDirectory.from_config(Config(str(REPO / "alembic.ini")))
    assert len(script.get_heads()) == 1
    assert mig.revision in {r.revision for r in script.walk_revisions()}
    assert deferred_tail_down_revision() in DEFERRED.read_text("utf-8")
    assert f"Revises: {versions_head()}" in DEFERRED.read_text("utf-8")


def test_the_sql_is_literal():
    assert F_STRING.search(MIGRATION.read_text("utf-8")) is None


def test_the_additive_gate_accepts_168():
    gate = REPO / "infra/scripts/migration_additive_gate.py"
    done = subprocess.run(
        [sys.executable, str(gate), "--migration-file", str(MIGRATION)],
        capture_output=True,
        text=True,
        check=False,
    )
    assert done.returncode == 0, done.stdout + done.stderr
    assert "ADDITIVE-ONLY: ACCEPTED" in done.stdout


def test_upgrade_adds_two_nullable_columns_and_no_grant_and_downgrade_drops_them():
    up, down = _body("upgrade"), _body("downgrade")
    for name, kind in COLUMNS.items():
        assert f"ALTER TABLE public.metric_windows ADD COLUMN IF NOT EXISTS {name} {kind}" in up
        assert f"ALTER TABLE public.metric_windows DROP COLUMN IF EXISTS {name}" in down
    for wider in ("GRANT", "UPDATE", "POLICY", "NOT NULL"):
        assert wider not in up, wider


def test_the_model_and_the_window_fields_carry_the_columns():
    from juli_backend.models.metric_windows import MetricWindow
    from juli_backend.services.metrics.window_sum import WINDOW_FIELDS

    cols = MetricWindow.__table__.columns
    for name in COLUMNS:
        assert name in cols and cols[name].nullable is True, name
        assert name in WINDOW_FIELDS, name
