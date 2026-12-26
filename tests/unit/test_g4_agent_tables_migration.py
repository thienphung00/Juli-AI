"""ETL-G4 (G4-A1, static half): migration 170, the five agent tables.

- the revision id fits alembic (<= 32), the tree keeps ONE head and the deferred 101 tail
  follows it; the additive deploy gate accepts it; literal SQL only;
- RLS and grants as 162: SELECT, INSERT and DELETE policies, ``juli_app`` SELECT, INSERT,
  DELETE (no UPDATE: the one writer replaces a day's rows);
- every table carries ``shop_id``, ``business_id`` and ``platform`` (rule 5, D467);
- the ORM models declare the same columns, indexes and ``grain:`` comments.
The Postgres half is ``tests/integration/test_g4_agent_tables_db.py``.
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
MIGRATION = VERSIONS / "170_g4_agent_tables.py"
DEFERRED = MIGRATION.parents[1] / "deferred/101_write_mode_backfill.py"
TABLES = (
    "basket_mix_daily",
    "order_value_bands_daily",
    "product_pairs_daily",
    "sales_by_hour_daily",
    "pack_prices_daily",
)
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


def test_170_fits_alembic_is_in_the_one_chain_and_the_tail_follows_the_head():
    from alembic.config import Config
    from alembic.script import ScriptDirectory

    mig = _module(MIGRATION, "m170")
    assert mig.revision == "170_g4_agent_tables" and len(mig.revision) <= 32
    script = ScriptDirectory.from_config(Config(str(REPO / "alembic.ini")))
    assert len(script.get_heads()) == 1
    assert mig.revision in {r.revision for r in script.walk_revisions()}
    assert deferred_tail_down_revision() in DEFERRED.read_text("utf-8")
    assert f"Revises: {versions_head()}" in DEFERRED.read_text("utf-8")


def test_the_sql_is_literal():
    assert F_STRING.search(MIGRATION.read_text("utf-8")) is None


def test_the_additive_gate_accepts_170():
    gate = REPO / "infra/scripts/migration_additive_gate.py"
    done = subprocess.run(
        [sys.executable, str(gate), "--migration-file", str(MIGRATION)],
        capture_output=True,
        text=True,
        check=False,
    )
    assert done.returncode == 0, done.stdout + done.stderr
    assert "ADDITIVE-ONLY: ACCEPTED" in done.stdout


def test_rls_and_grants_follow_162():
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
        assert f"{table}_update_public" not in up
    for wider in ("GRANT ALL", "FORCE ROW LEVEL SECURITY", "FOR UPDATE", "UPDATE ON", ", UPDATE"):
        assert wider not in up


def test_every_table_carries_shop_business_and_platform():
    up = MIGRATION.read_text("utf-8")
    for table in TABLES:
        block = up.split(f"CREATE TABLE public.{table} (")[1].split("CONSTRAINT pk_")[0]
        assert "shop_id uuid NOT NULL REFERENCES public.shops (id)" in block, table
        assert "business_id uuid REFERENCES public.businesses (id)" in block, table
        assert "platform varchar(16) NOT NULL" in block, table
        assert f"ck_{table}_platform CHECK (platform IN ('shopee', 'tiktok'))" in up


def test_downgrade_drops_all_five():
    down = _body("downgrade")
    for table in TABLES:
        assert f"DROP TABLE IF EXISTS public.{table}" in down


def test_the_models_declare_the_migration_columns_indexes_and_comments():
    from juli_backend.models.agent_tables import AGENT_TABLE_MODELS

    up = MIGRATION.read_text("utf-8")
    assert {m.__tablename__ for m in AGENT_TABLE_MODELS} == set(TABLES)
    for model in AGENT_TABLE_MODELS:
        table = model.__table__
        block = up.split(f"CREATE TABLE public.{table.name} (")[1].split("CONSTRAINT pk_")[0]
        declared = {line.split()[0] for line in block.strip().splitlines() if line.strip()}
        assert declared == {c.name for c in table.columns}, table.name
        assert {i.name for i in table.indexes} <= set(re.findall(r"INDEX (\w+) ON", up))
        assert table.comment and table.comment.startswith("grain:")
        assert f"COMMENT ON TABLE public.{table.name} IS '{table.comment}'" in _body("upgrade")


def test_the_models_are_registered_on_the_metadata():
    from juli_backend.models import Base

    assert set(TABLES) <= set(Base.metadata.tables)
