"""ETL-I2 category half (S1 Q2): migration 173, ``capture_kind`` + ``category_id`` on both market
snapshot tables, ADDITIVE (S1 round 2): the keyword-keyed unique constraints stay as they are and
one partial unique index per table keys the category rows.

Static checks here; the Postgres behaviour (up, both kinds upserted, the down with both kinds
present) is ``tests/integration/test_market_category_pg.py`` (CI's PG shard).

- the revision id fits alembic, chains on the tip head of its base, the tree keeps ONE head and
  the deferred 101 tail follows it;
- literal SQL only (no f-string, no ``.format``), accepted by the additive gate;
- the up adds the columns, the CHECKs and the two category indexes and drops nothing;
- the down deletes the category rows first, drops what the up added, and sets ``keyword`` NOT
  NULL again; the original constraints are never touched;
- the model states the same columns, CHECKs and partial indexes (the SQLite schema is built from
  it).
"""

from __future__ import annotations

import importlib.util
import re
import subprocess
import sys
from pathlib import Path

from tests.support.migration_tail import deferred_tail_down_revision, versions_head

REPO = Path(__file__).resolve().parents[2]
SRC = REPO / "backend/src/juli_backend"
VERSIONS = SRC / "database/migrations/versions"
MIGRATION = VERSIONS / "173_i2_category_capture.py"
DEFERRED = SRC / "database/migrations/deferred/101_write_mode_backfill.py"

LISTING_INDEX = "uq_market_listing_snapshots_category_card"
SUMMARY_INDEX = "uq_market_keyword_snapshots_category_key"
ORIGINAL = ("uq_market_listing_snapshots_card", "uq_market_keyword_snapshots_key")


def _module():
    spec = importlib.util.spec_from_file_location("m173", MIGRATION)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


class _RecordingOp:
    """Stands in for ``alembic.op``: keeps every statement the step executes."""

    def __init__(self) -> None:
        self.sql: list[str] = []

    def execute(self, sql: str) -> None:
        assert isinstance(sql, str), "literal SQL strings only"
        self.sql.append(" ".join(sql.split()))


def _executed(fn: str) -> list[str]:
    mod = _module()
    recorder = _RecordingOp()
    mod.op = recorder
    getattr(mod, fn)()
    return recorder.sql


def _at(statements: list[str], needle: str) -> int:
    hits = [i for i, s in enumerate(statements) if needle in s]
    assert len(hits) == 1, (needle, hits)
    return hits[0]


def test_173_fits_alembic_is_the_one_head_and_the_tail_follows_it():
    mig = _module()
    assert mig.revision == "173_i2_category_capture"
    assert len(mig.revision) <= 32
    assert mig.down_revision == "169_r5_decision_cards"
    # one head, 173 on its chain (a later migration may sit on top, as 168's and 169's tests allow)
    from alembic.config import Config
    from alembic.script import ScriptDirectory

    script = ScriptDirectory.from_config(Config(str(REPO / "alembic.ini")))
    assert len(script.get_heads()) == 1
    assert mig.revision in {rev.revision for rev in script.walk_revisions()}
    assert deferred_tail_down_revision() in DEFERRED.read_text("utf-8")
    assert f"Revises: {versions_head()}" in DEFERRED.read_text("utf-8")


def test_the_sql_is_literal():
    source = MIGRATION.read_text("utf-8")
    assert re.search(r"\bf\"|\bf'", source) is None
    assert ".format(" not in source
    executed = " ".join(_executed("upgrade") + _executed("downgrade"))
    assert "NULLS NOT DISTINCT" not in executed
    assert "CONCURRENTLY" not in executed


def test_the_additive_gate_accepts_173():
    gate = REPO / "infra/scripts/migration_additive_gate.py"
    done = subprocess.run(
        [sys.executable, str(gate), "--migration-file", str(MIGRATION)],
        capture_output=True,
        text=True,
        check=False,
    )
    assert done.returncode == 0, done.stdout + done.stderr
    assert "ADDITIVE-ONLY: ACCEPTED" in done.stdout


def test_up_adds_the_columns_checks_and_category_keys_and_drops_nothing():
    up = _executed("upgrade")
    for table in ("market_listing_snapshots", "market_keyword_snapshots"):
        _at(
            up,
            f"ALTER TABLE public.{table} ADD COLUMN capture_kind varchar(16) "
            "NOT NULL DEFAULT 'keyword'",
        )
        _at(up, f"ALTER TABLE public.{table} ADD COLUMN category_id varchar(32)")
        _at(up, f"ALTER TABLE public.{table} ALTER COLUMN keyword DROP NOT NULL")
        _at(up, f"CONSTRAINT ck_{table}_capture_kind CHECK")
        _at(up, f"CONSTRAINT ck_{table}_capture_subject CHECK")
    listing = _at(up, f"CREATE UNIQUE INDEX {LISTING_INDEX} ")
    summary = _at(up, f"CREATE UNIQUE INDEX {SUMMARY_INDEX} ")
    assert up[listing].endswith(
        "ON public.market_listing_snapshots (platform, category_id, sort, page, pos, "
        "collected_at) WHERE capture_kind = 'category'"
    )
    assert up[summary].endswith(
        "ON public.market_keyword_snapshots (platform, category_id, sort, collected_on) "
        "WHERE capture_kind = 'category'"
    )
    assert [s for s in up if "DROP" in s and "DROP NOT NULL" not in s] == []
    assert len(up) == 12


def test_down_deletes_category_rows_first_and_leaves_the_original_constraints():
    down = _executed("downgrade")
    deletes = [
        _at(down, f"DELETE FROM public.{t} WHERE capture_kind = 'category'")
        for t in ("market_listing_snapshots", "market_keyword_snapshots")
    ]
    not_null = [
        _at(down, f"ALTER TABLE public.{t} ALTER COLUMN keyword SET NOT NULL")
        for t in ("market_listing_snapshots", "market_keyword_snapshots")
    ]
    drops = [_at(down, f"DROP INDEX IF EXISTS public.{n}") for n in (LISTING_INDEX, SUMMARY_INDEX)]
    assert max(deletes) < min(*not_null, *drops)
    assert [s for s in down if any(name in s for name in ORIGINAL)] == []
    assert sum("DROP COLUMN IF EXISTS" in s for s in down) == 4
    assert sum("DROP CONSTRAINT IF EXISTS ck_" in s for s in down) == 4


def test_the_model_states_the_columns_checks_and_keys():
    from juli_backend.models.market import MarketKeywordSnapshot, MarketListingSnapshot

    for model, name, original in (
        (MarketListingSnapshot, LISTING_INDEX, ORIGINAL[0]),
        (MarketKeywordSnapshot, SUMMARY_INDEX, ORIGINAL[1]),
    ):
        table = model.__table__
        assert table.c.keyword.nullable is True
        assert table.c.capture_kind.nullable is False
        assert table.c.category_id.nullable is True
        assert table.c.category_id.type.length == 32
        unique = {i.name: i for i in table.indexes if i.unique}
        assert list(unique) == [name]
        assert str(unique[name].dialect_options["postgresql"]["where"]) == (
            "capture_kind = 'category'"
        )
        checks = {c.name for c in table.constraints if c.__class__.__name__ == "CheckConstraint"}
        assert f"ck_{table.name}_capture_kind" in checks
        assert f"ck_{table.name}_capture_subject" in checks
        uniques = {c.name for c in table.constraints if c.__class__.__name__ == "UniqueConstraint"}
        assert uniques == {original}
