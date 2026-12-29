"""ETL-R5 A1 (static half): migration 169, ``decision_cards``, ``decision_plans`` and
``decision_plan_cards`` (D708 asks 4/6, D690, Q271, Q273, D684 rule 5).

- the revision fits alembic, the tree keeps ONE head and the deferred 101 tail follows it;
- the additive deploy gate accepts it; literal SQL only;
- ``business_id`` on every table; the D690 key (shop, platform, level, item, metric) has a
  partial UNIQUE index on open ``origin = 'engine'`` cards only (Q271);
- the status CHECK is the state module's ten statuses; origin and level CHECKs match it;
- RLS: SELECT / INSERT / UPDATE policies on the tenant clause and the ``juli_app`` grant of the
  same verbs (the writer moves status in place, as ``shop_proposals``); no DELETE, no FORCE;
- the three tables are tenant-direct in ``tenant_scoped_tables``;
- the downgrade drops the three tables, children first;
- the ORM model declares the same columns and index names.
The Postgres half (round trip, RLS as juli_app, the partial index) is
``tests/integration/test_r5_decision_cards_pg.py``.
"""

from __future__ import annotations

import importlib.util
import re
import subprocess
import sys
from pathlib import Path

from tests.support.migration_tail import deferred_tail_down_revision, versions_head

REPO = Path(__file__).resolve().parents[3]
VERSIONS = REPO / "backend/src/juli_backend/database/migrations/versions"
MIGRATION = VERSIONS / "169_r5_decision_cards.py"
DEFERRED = MIGRATION.parents[1] / "deferred/101_write_mode_backfill.py"
TABLES = ("decision_cards", "decision_plans", "decision_plan_cards")
#: the read switch (GAP-decision-read-switch): inserted once by the backfill, never updated
SWITCH = "decision_read_switches"
F_STRING = re.compile(r"(?<![\w'])f[\"']")
CLAUSES = {
    "SELECT": "USING (shop_id = app_current_shop_id())",
    "INSERT": "WITH CHECK (shop_id = app_current_shop_id())",
    "UPDATE": (
        "USING (shop_id = app_current_shop_id()) WITH CHECK (shop_id = app_current_shop_id())"
    ),
}


def _module(path: Path, name: str):
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _flat(text: str) -> str:
    """The SQL on one line, as written: a CHECK wrapped over lines reads as its one-line form."""
    flat = " ".join(text.replace('"\n', "").replace('"', "").split())
    return flat.replace("( ", "(").replace(" )", ")")


def _body(fn: str) -> str:
    return _flat(MIGRATION.read_text("utf-8").split(f"def {fn}")[1].split("\ndef ")[0])


def test_169_fits_alembic_is_the_one_head_and_the_tail_follows_it():
    from alembic.config import Config
    from alembic.script import ScriptDirectory

    mig = _module(MIGRATION, "m169")
    assert mig.revision == "169_r5_decision_cards" and len(mig.revision) <= 32
    script = ScriptDirectory.from_config(Config(str(REPO / "alembic.ini")))
    # one head, 169 on its chain (a later migration may sit on top, as 168's test allows)
    assert len(script.get_heads()) == 1
    assert mig.revision in {rev.revision for rev in script.walk_revisions()}
    assert deferred_tail_down_revision() in DEFERRED.read_text("utf-8")
    assert f"Revises: {versions_head()}" in DEFERRED.read_text("utf-8")


def test_the_sql_is_literal():
    assert F_STRING.search(MIGRATION.read_text("utf-8")) is None


def test_the_additive_gate_accepts_169():
    gate = REPO / "infra/scripts/migration_additive_gate.py"
    done = subprocess.run(
        [sys.executable, str(gate), "--migration-file", str(MIGRATION)],
        capture_output=True,
        text=True,
        check=False,
    )
    assert done.returncode == 0, done.stdout + done.stderr
    assert "ADDITIVE-ONLY: ACCEPTED" in done.stdout


def test_business_id_on_every_table():
    up = _body("upgrade")
    for table in (*TABLES, SWITCH):
        block = up.split(f"CREATE TABLE public.{table} (")[1].split("CONSTRAINT pk_")[0]
        assert "business_id uuid REFERENCES public.businesses (id)" in block, table


def test_the_d690_key_is_unique_per_open_enforced_card_only():
    """D714: the index binds ``key_enforced`` cards only (the bottleneck engine's), and only an
    engine card with a metric may be enforced."""
    from juli_backend.domains.decisions import states

    up = _body("upgrade")
    opens = ", ".join(f"'{s}'" for s in states.OPEN_STATUSES)
    assert (
        "CREATE UNIQUE INDEX uq_decision_cards_open_engine_key ON public.decision_cards "
        "(shop_id, platform, level, (COALESCE(item_id, '')), metric) "
        f"WHERE key_enforced AND metric IS NOT NULL AND closed_at IS NULL "
        f"AND status IN ({opens})"
    ) in up
    assert "key_enforced boolean NOT NULL DEFAULT false," in up
    assert (
        "CONSTRAINT ck_decision_cards_key_enforced CHECK "
        "(NOT key_enforced OR (origin = 'engine' AND metric IS NOT NULL))"
    ) in up


def test_checks_follow_the_state_module():
    from juli_backend.domains.decisions import states

    up = _body("upgrade")
    statuses = ", ".join(f"'{s}'" for s in states.STATUSES)
    assert f"CONSTRAINT ck_decision_cards_status CHECK (status IN ({statuses}))" in up
    origins = ", ".join(f"'{s}'" for s in states.ORIGINS)
    assert f"CONSTRAINT ck_decision_cards_origin CHECK (origin IN ({origins}))" in up
    assert "CONSTRAINT ck_decision_cards_level CHECK (level IN ('shop', 'product'))" in up
    assert (
        "CONSTRAINT ck_decision_cards_item CHECK ((level = 'product') = (item_id IS NOT NULL))"
    ) in up
    assert "CONSTRAINT ck_decision_cards_platform CHECK (platform IN ('tiktok', 'shopee'))" in up


def test_rls_and_grants_are_tenant_direct_select_insert_update():
    up = _body("upgrade")
    for table in TABLES:
        assert f"ALTER TABLE public.{table} ENABLE ROW LEVEL SECURITY" in up
        for verb in ("SELECT", "INSERT", "UPDATE"):
            policy = f"CREATE POLICY {table}_{verb.lower()}_public ON public.{table} FOR {verb}"
            assert f"{policy} {CLAUSES[verb]}" in up, (table, verb)
        assert f"GRANT SELECT, INSERT, UPDATE ON public.{table} TO juli_app" in up
        assert f"{table}_delete_public" not in up
    for wider in ("GRANT ALL", "FORCE ROW LEVEL SECURITY"):
        assert wider not in up


def test_the_read_switch_is_tenant_direct_select_and_insert_only():
    up = _body("upgrade")
    assert f"ALTER TABLE public.{SWITCH} ENABLE ROW LEVEL SECURITY" in up
    for verb in ("SELECT", "INSERT"):
        policy = f"CREATE POLICY {SWITCH}_{verb.lower()}_public ON public.{SWITCH} FOR {verb}"
        assert f"{policy} {CLAUSES[verb]}" in up, verb
    assert f"GRANT SELECT, INSERT ON public.{SWITCH} TO juli_app" in up
    assert [f"{SWITCH}_update_public" in up, f"{SWITCH}_delete_public" in up] == [False, False]
    assert "CONSTRAINT pk_decision_read_switches PRIMARY KEY (shop_id)" in up


def test_the_tables_are_tenant_direct():
    from juli_backend.database.tenant_scoped_tables import TABLE_CLASSIFICATION_MAP

    for table in (*TABLES, SWITCH):
        assert TABLE_CLASSIFICATION_MAP[("public", table)] == "tenant_direct"


def test_downgrade_drops_the_tables_children_first():
    down = _body("downgrade")
    order = [down.index(f"DROP TABLE IF EXISTS public.{t}") for t in (SWITCH, *reversed(TABLES))]
    assert order == sorted(order)


def test_the_model_declares_the_migration_columns_and_indexes():
    from juli_backend.models.decision_cards import DecisionCard, DecisionPlan, DecisionPlanCard

    up = MIGRATION.read_text("utf-8")
    for model in (DecisionCard, DecisionPlan, DecisionPlanCard):
        table = model.__table__
        block = up.split(f"CREATE TABLE public.{table.name} (")[1].split("CONSTRAINT pk_")[0]
        declared = {line.split()[0] for line in block.strip().splitlines() if line.strip()}
        assert declared == {c.name for c in table.columns}, table.name
        assert {i.name for i in table.indexes} <= set(re.findall(r"INDEX (\w+) ON", up))


def test_the_card_table_folds_every_legacy_column_it_mirrors():
    """Every ``shop_proposals`` column has a home (D708 ask 1: action_cards folds in too)."""
    from juli_backend.models.decision_cards import DecisionCard
    from juli_backend.models.shop_proposals import ShopProposal

    mine = {c.name for c in DecisionCard.__table__.columns}
    assert {c.name for c in ShopProposal.__table__.columns} <= mine
    assert {"workflow_key", "priority", "title", "meta"} <= mine  # from action_cards
