"""ETL-I2 category half (S1 Q2): migration 173, ``capture_kind`` + ``category_id`` on both market
snapshot tables, the keyword-keyed unique constraints swapped for two partial unique indexes per
table in one transaction (no window without a unique key).

Static checks here; the Postgres behaviour (up, both kinds upserted, the down with both kinds
present) is ``tests/integration/test_market_category_pg.py`` (CI's PG shard).

- the revision id fits alembic, chains on the tip head of its base, the tree keeps ONE head and
  the deferred 101 tail follows it;
- literal SQL only (no f-string, no ``.format``), accepted by the additive gate;
- the up creates each new partial unique index BEFORE it drops the old constraint;
- the down deletes the category rows first, restores both constraints by their original names
  and definitions, and sets ``keyword`` NOT NULL again;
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

LISTING_INDEXES = (
    "uq_market_listing_snapshots_keyword_card",
    "uq_market_listing_snapshots_category_card",
)
SUMMARY_INDEXES = (
    "uq_market_keyword_snapshots_keyword_key",
    "uq_market_keyword_snapshots_category_key",
)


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
    assert mig.down_revision == "168_b3_signal_inputs"
    assert versions_head() == "173_i2_category_capture"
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


def test_up_adds_the_columns_checks_and_builds_each_new_key_before_the_old_one_goes():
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
    drop_card = _at(up, "DROP CONSTRAINT uq_market_listing_snapshots_card")
    drop_key = _at(up, "DROP CONSTRAINT uq_market_keyword_snapshots_key")
    listing = [_at(up, f"CREATE UNIQUE INDEX {name} ") for name in LISTING_INDEXES]
    summary = [_at(up, f"CREATE UNIQUE INDEX {name} ") for name in SUMMARY_INDEXES]
    assert max(listing) < drop_card
    assert max(summary) < drop_key
    assert up[listing[0]].endswith(
        "ON public.market_listing_snapshots (platform, keyword, sort, page, pos, collected_at) "
        "WHERE capture_kind = 'keyword'"
    )
    assert up[listing[1]].endswith(
        "ON public.market_listing_snapshots (platform, category_id, sort, page, pos, "
        "collected_at) WHERE capture_kind = 'category'"
    )
    assert up[summary[0]].endswith(
        "ON public.market_keyword_snapshots (platform, keyword, sort, collected_on) "
        "WHERE capture_kind = 'keyword'"
    )
    assert up[summary[1]].endswith(
        "ON public.market_keyword_snapshots (platform, category_id, sort, collected_on) "
        "WHERE capture_kind = 'category'"
    )


def test_down_deletes_category_rows_first_and_restores_the_original_constraints():
    down = _executed("downgrade")
    deletes = [
        _at(down, f"DELETE FROM public.{t} WHERE capture_kind = 'category'")
        for t in ("market_listing_snapshots", "market_keyword_snapshots")
    ]
    restore_card = _at(
        down,
        "ADD CONSTRAINT uq_market_listing_snapshots_card UNIQUE "
        "(platform, keyword, sort, page, pos, collected_at)",
    )
    restore_key = _at(
        down,
        "ADD CONSTRAINT uq_market_keyword_snapshots_key UNIQUE "
        "(platform, keyword, sort, collected_on)",
    )
    not_null = [
        _at(down, f"ALTER TABLE public.{t} ALTER COLUMN keyword SET NOT NULL")
        for t in ("market_listing_snapshots", "market_keyword_snapshots")
    ]
    drops = [_at(down, f"DROP INDEX IF EXISTS public.{n}") for n in LISTING_INDEXES]
    drops += [_at(down, f"DROP INDEX IF EXISTS public.{n}") for n in SUMMARY_INDEXES]
    assert max(deletes) < min(restore_card, restore_key, *not_null)
    # the old key is back before the new ones go: no window without a unique key
    assert restore_card < min(drops[:2])
    assert restore_key < min(drops[2:])
    assert "capture_kind" in down[-1] or "category_id" in down[-1]
    assert sum("DROP COLUMN IF EXISTS" in s for s in down) == 4


def test_the_model_states_the_columns_checks_and_partial_indexes():
    from juli_backend.models.market import MarketKeywordSnapshot, MarketListingSnapshot

    for model, names in (
        (MarketListingSnapshot, LISTING_INDEXES),
        (MarketKeywordSnapshot, SUMMARY_INDEXES),
    ):
        table = model.__table__
        assert table.c.keyword.nullable is True
        assert table.c.capture_kind.nullable is False
        assert table.c.category_id.nullable is True
        assert table.c.category_id.type.length == 32
        unique = {i.name: i for i in table.indexes if i.unique}
        assert set(names) <= set(unique)
        assert str(unique[names[0]].dialect_options["postgresql"]["where"]) == (
            "capture_kind = 'keyword'"
        )
        assert str(unique[names[1]].dialect_options["postgresql"]["where"]) == (
            "capture_kind = 'category'"
        )
        checks = {c.name for c in table.constraints if c.__class__.__name__ == "CheckConstraint"}
        assert f"ck_{table.name}_capture_kind" in checks
        assert f"ck_{table.name}_capture_subject" in checks
        uniques = {c.name for c in table.constraints if c.__class__.__name__ == "UniqueConstraint"}
        assert uniques == set()
