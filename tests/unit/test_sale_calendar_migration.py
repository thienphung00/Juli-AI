"""R1-S1 (D470, D487): migration 157, the ``sale_calendar`` table.

- the revision id fits alembic (<= 32), chains on 156, the tree keeps ONE head and the deferred
  tail follows it;
- the additive deploy gate accepts it; literal SQL only; no row written (the gate refuses INSERT);
- the reference-table shape of 112: RLS on, juli_ops ALL, juli_app SELECT, nothing for PUBLIC;
- the columns, checks and unique key match the model; ``non_tenant`` classification;
- downgrade drops the table."""

from __future__ import annotations

import importlib.util
import re
import subprocess
import sys
from pathlib import Path

from juli_backend.database.tenant_scoped_tables import TABLE_CLASSIFICATION_MAP
from juli_backend.models.sale_calendar import (
    SALE_CALENDAR_KINDS,
    SALE_CALENDAR_PLATFORMS,
    SaleCalendarEntry,
)
from tests.support.migration_tail import deferred_tail_down_revision

REPO = Path(__file__).resolve().parents[2]
VERSIONS = REPO / "backend/src/juli_backend/database/migrations/versions"
MIGRATION = VERSIONS / "157_r1_sale_calendar.py"
DEFERRED = MIGRATION.parents[1] / "deferred/101_write_mode_backfill.py"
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


def test_157_fits_alembic_chains_on_156_and_the_tree_keeps_one_head():
    from alembic.config import Config
    from alembic.script import ScriptDirectory

    mig = _module(MIGRATION, "m157")
    assert mig.revision == "157_r1_sale_calendar" and len(mig.revision) <= 32
    assert mig.down_revision == "156_source_daily_delete_grant"
    script = ScriptDirectory.from_config(Config(str(REPO / "alembic.ini")))
    assert script.get_heads() == ["157_r1_sale_calendar"]
    assert deferred_tail_down_revision() in DEFERRED.read_text("utf-8")
    assert 'down_revision: str | None = "157_r1_sale_calendar"' in DEFERRED.read_text("utf-8")


def test_the_sql_is_literal_and_writes_no_row():
    text = MIGRATION.read_text("utf-8")
    assert F_STRING.search(text) is None
    assert "INSERT INTO" not in _body("upgrade")


def test_the_additive_gate_accepts_157():
    gate = REPO / "infra/scripts/migration_additive_gate.py"
    done = subprocess.run(
        [sys.executable, str(gate), "--migration-file", str(MIGRATION)],
        capture_output=True,
        text=True,
        check=False,
    )
    assert done.returncode == 0, done.stdout + done.stderr
    assert "ADDITIVE-ONLY: ACCEPTED" in done.stdout


def test_the_reference_table_shape():
    up = _body("upgrade")
    for clause in (
        "ALTER TABLE public.sale_calendar ENABLE ROW LEVEL SECURITY",
        "CREATE POLICY sale_calendar_ops_all ON public.sale_calendar FOR ALL TO juli_ops "
        "USING (true) WITH CHECK (true)",
        "CREATE POLICY sale_calendar_app_select ON public.sale_calendar FOR SELECT TO juli_app "
        "USING (true)",
        "REVOKE ALL ON public.sale_calendar FROM PUBLIC",
        "REVOKE ALL ON public.sale_calendar FROM anon",
        "REVOKE ALL ON public.sale_calendar FROM authenticated",
        "GRANT SELECT ON public.sale_calendar TO juli_app",
        "GRANT SELECT, INSERT, UPDATE ON public.sale_calendar TO juli_ops",
    ):
        assert clause in up, clause
    assert up.count("CREATE POLICY") == 2 and "GRANT ALL" not in up and "DELETE" not in up
    assert TABLE_CLASSIFICATION_MAP[("public", "sale_calendar")] == "non_tenant"


def test_the_table_matches_the_model():
    up = _body("upgrade")
    table = SaleCalendarEntry.__table__
    for column in table.columns:
        assert f" {column.name} " in up, column.name
    assert "CHECK (platform IN (" + ", ".join(f"'{p}'" for p in SALE_CALENDAR_PLATFORMS) in up
    assert "CHECK (kind IN (" + ", ".join(f"'{k}'" for k in SALE_CALENDAR_KINDS) in up
    for name in (
        "uq_sale_calendar_key UNIQUE (platform, kind, start_day)",
        "ck_sale_calendar_span CHECK (end_day >= start_day)",
        "ck_sale_calendar_peak CHECK (peak_day IS NULL OR",
    ):
        assert name in up, name


def test_downgrade_drops_the_table():
    assert _body("downgrade") == "() -> None: op.execute(DROP TABLE IF EXISTS public.sale_calendar)"
