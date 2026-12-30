"""ETL-B4 (static half): migration 172, the ``bottleneck_signals`` table.

- the revision id fits alembic (<= 32), 172 follows 171, the tree keeps ONE head (none pinned) and
  the deferred 101 tail follows the head;
- the additive deploy gate accepts it; literal SQL only (no f-string);
- RLS and grants as ``metric_windows`` (162): SELECT, INSERT and DELETE policies on the clause of
  126 and juli_app SELECT, INSERT, DELETE; no UPDATE policy or grant (the one writer replaces
  rows); the key and lookup indexes;
- ``stale`` is nullable with no default (NULL = not checked); the downgrade drops the table;
- the ORM model declares the same columns and index names.
The Postgres half (round trip, policies at head) is
``tests/integration/test_b4_bottleneck_signals_db.py``.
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
MIGRATION = VERSIONS / "172_b4_bottleneck_signals.py"
DEFERRED = MIGRATION.parents[1] / "deferred/101_write_mode_backfill.py"
TABLE = "bottleneck_signals"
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


def _columns() -> dict[str, str]:
    block = MIGRATION.read_text("utf-8").split(f"CREATE TABLE public.{TABLE} (")[1]
    block = block.split("CONSTRAINT pk_")[0]
    out = {}
    for line in block.strip().splitlines():
        name, _, rest = line.strip().rstrip(",").partition(" ")
        out[name] = rest
    return out


def test_172_fits_alembic_is_in_the_one_chain_and_the_tail_follows_the_head():
    from alembic.config import Config
    from alembic.script import ScriptDirectory

    mig = _module(MIGRATION, "m172")
    assert mig.revision == "172_b4_bottleneck_signals" and len(mig.revision) <= 32
    assert mig.down_revision == "171_b15_tiktok_write_targets"
    script = ScriptDirectory.from_config(Config(str(REPO / "alembic.ini")))
    assert len(script.get_heads()) == 1
    assert script.get_heads() == [versions_head()]
    assert mig.revision in {r.revision for r in script.walk_revisions()}
    assert deferred_tail_down_revision() in DEFERRED.read_text("utf-8")
    assert f"Revises: {versions_head()}" in DEFERRED.read_text("utf-8")


def test_the_sql_is_literal():
    assert F_STRING.search(MIGRATION.read_text("utf-8")) is None


def test_the_additive_gate_accepts_172():
    gate = REPO / "infra/scripts/migration_additive_gate.py"
    done = subprocess.run(
        [sys.executable, str(gate), "--migration-file", str(MIGRATION)],
        capture_output=True,
        text=True,
        check=False,
    )
    assert done.returncode == 0, done.stdout + done.stderr
    assert "ADDITIVE-ONLY: ACCEPTED" in done.stdout


def test_rls_and_grants_follow_metric_windows():
    clauses = _module(VERSIONS / "126_shopee_source_funnel.py", "m126")._CLAUSES
    up = _body("upgrade")
    assert f"ALTER TABLE public.{TABLE} ENABLE ROW LEVEL SECURITY" in up
    for verb in ("SELECT", "INSERT"):
        policy = f"CREATE POLICY {TABLE}_{verb.lower()}_public ON public.{TABLE} FOR {verb}"
        assert f"{policy} {clauses[verb]}" in up, verb
    assert (
        f"CREATE POLICY {TABLE}_delete_public ON public.{TABLE} FOR DELETE {clauses['SELECT']}"
    ) in up
    assert f"GRANT SELECT, INSERT, DELETE ON public.{TABLE} TO juli_app" in up
    assert "FOR UPDATE" not in up and f"{TABLE}_update_public" not in up
    for wider in ("GRANT ALL", "FORCE ROW LEVEL SECURITY", "UPDATE ON"):
        assert wider not in up


def test_the_key_and_the_lookup_index():
    up = _body("upgrade")
    assert (
        f"CREATE UNIQUE INDEX uq_{TABLE}_key ON public.{TABLE} "
        "(shop_id, window_days, end_day, level, item_id, metric)"
    ) in up
    assert f"CREATE INDEX ix_{TABLE}_lookup ON public.{TABLE} (shop_id, window_days, end_day)" in up


def test_the_columns_of_the_approved_shape():
    cols = _columns()
    assert list(cols) == [
        "id", "shop_id", "platform", "window_days", "end_day", "level", "item_id", "metric",
        "status", "skip_reason", "rank", "kind", "path", "current", "reference", "bound", "sigma",
        "drop_pct", "delta_gmv", "delta_profit", "share_of_period_gmv", "explained_share",
        "strategies", "hidden_strategies", "notes", "engine_version", "stale", "computed_at",
    ]  # fmt: skip
    assert cols["stale"] == "boolean"  # three-valued: NULL = not checked, no default
    assert cols["item_id"] == "varchar(64) NOT NULL DEFAULT ''"
    for figure in ("current", "reference", "bound", "sigma", "drop_pct", "delta_gmv"):
        assert "NOT NULL" not in cols[figure]  # NULL on a skipped row (unknown, never 0)
    assert "business_id" not in cols  # metric_windows carries none (brief point 2)
    # ruling 1: VND as money is elsewhere; the metric's own figures exact; ratios double
    assert {c: cols[c] for c in ("delta_gmv", "delta_profit")} == dict.fromkeys(
        ("delta_gmv", "delta_profit"), "numeric(18, 2)"
    )
    assert {c: cols[c] for c in ("current", "reference", "bound", "sigma")} == dict.fromkeys(
        ("current", "reference", "bound", "sigma"), "numeric"
    )
    assert {c: cols[c] for c in ("drop_pct", "share_of_period_gmv", "explained_share")} == (
        dict.fromkeys(("drop_pct", "share_of_period_gmv", "explained_share"), "double precision")
    )


def test_the_judged_marker_fits_the_key_and_the_checks():
    """Ruling 4: status signal | skipped | judged; a skip reason exactly on skipped rows; the
    marker is the shop level's ``__judged__`` metric and nothing else uses that metric."""
    up = _body("upgrade")
    assert "CHECK (status IN ('signal', 'skipped', 'judged'))" in up
    assert "CHECK ((status = 'skipped') = (skip_reason IS NOT NULL))" in up
    assert (
        "CHECK ((status = 'judged') = (level = 'shop' AND item_id = '' AND metric = '__judged__'))"
    ) in up


def test_downgrade_drops_the_table():
    assert f"DROP TABLE IF EXISTS public.{TABLE}" in _body("downgrade")


def test_the_model_declares_the_migration_columns_and_indexes():
    from juli_backend.models.bottleneck_signals import BottleneckSignal

    table = BottleneckSignal.__table__
    assert table.name == TABLE
    assert set(_columns()) == {c.name for c in table.columns}
    assert table.c.stale.nullable and table.c.stale.server_default is None
    up = MIGRATION.read_text("utf-8")
    assert {i.name for i in table.indexes} == set(re.findall(r"INDEX (\w+) ON", up))
