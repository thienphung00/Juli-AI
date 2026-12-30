"""One writer per table (GAP-w5-one-writer-test-missing; ETL-R5, D684 rule 5, D702, D708).

Every table the backend writes has one real writer module; the others call it. The writer map
is ``scripts/arch/extract.py`` (ETL-V2) run on the tree: no database, no import of the scanned
code. A writer file is classified by kind (``extract.writer_kind``):

  real         insert, update, upsert or delete paths: the only kind the rule counts
  reset        the sample-shop reset's catalogue-driven delete (``delete_dynamic``)
  sample_seed  a ``services/sample_shop/`` file writing the sample shop's rows
  build        a factory that only returns an unsaved row (its caller adds it)

Migrations, models and tests are never scanned. Known exceptions are the per-table rows of
``tests/unit/one_writer_allowlist.py``. The match is exact: a new real writer file on any table
fails, and a row whose writers changed (or dropped to one) fails as stale, so the list only
shrinks. Each row names the ledger item that burns it down.

What it does not prove: a write the extractor cannot see statically (a row reached through a
helper in another file, a model passed as a generic parameter, SQL assembled at run time) is
not counted; ``DOCUMENTED`` names the one such write kept on purpose.
"""

from __future__ import annotations

import ast
import importlib.util
import re
import sys
from collections import Counter
from functools import cache
from pathlib import Path
from typing import Any

import pytest

from tests.unit.one_writer_allowlist import ALLOWED, DOCUMENTED, PENDING_WRITER, Allow

REPO = Path(__file__).resolve().parents[2]
SRC = REPO / "backend" / "src" / "juli_backend"
PREFIX = "backend/src/juli_backend/"
# One extractor run over the whole tree (~20 s, more on a loaded machine): own budget.
pytestmark = pytest.mark.timeout(240)
ITEM = re.compile(r"^(GAP|CL)-[A-Za-z0-9-]+$")

FIX_HINT = (
    "A table has a new real writer. Route the write through the table's one writer module "
    "(call it, do not write the table yourself). If a writer was removed, update or delete its "
    "row in tests/unit/one_writer_allowlist.py. Rows may only shrink, never grow."
)


@cache
def _extract_mod() -> Any:
    spec = importlib.util.spec_from_file_location(
        "arch_extract_one_writer", REPO / "scripts" / "arch" / "extract.py"
    )
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    sys.modules["arch_extract_one_writer"] = mod
    spec.loader.exec_module(mod)
    return mod


@cache
def _tree() -> dict[str, Any]:
    return _extract_mod().extract(REPO)


def _short(files: list[str]) -> tuple[str, ...]:
    return tuple(sorted(f.removeprefix(PREFIX) for f in files))


def real_writers(table_access: dict[str, Any]) -> dict[str, tuple[str, ...]]:
    """table -> its real writer files (short paths), for every table with any writer."""
    return {
        t: _short([f for f, k in body["writer_kinds"].items() if k == "real"])
        for t, body in table_access.items()
    }


def violations(
    found: dict[str, tuple[str, ...]], allowed: tuple[Allow, ...]
) -> tuple[dict[str, tuple[str, ...]], dict[str, tuple[str, ...]]]:
    """(new, stale): tables with more than one real writer that no row matches exactly, and
    rows that no longer match their table (fixed, shrunk or gone)."""
    rows = {row.table: row.writers for row in allowed}
    new = {t: w for t, w in found.items() if len(w) > 1 and rows.get(t) != w}
    stale = {t: w for t, w in rows.items() if found.get(t, ()) != w or len(w) < 2}
    return new, stale


def test_the_writer_map_classifies_every_table_by_kind() -> None:
    """The collector collected: every table is in the map, and each kind has its known size."""
    ta = _tree()["table_access"]
    kinds = Counter(k for body in ta.values() for k in body["writer_kinds"].values())
    print(f"tables={len(ta)} writer rows by kind={dict(sorted(kinds.items()))}")
    assert len(ta) >= 170, len(ta)
    written = sum(1 for body in ta.values() if "real" in body["writer_kinds"].values())
    # each table with a writer has at least one real one: moves shrink the rows, not this
    assert written >= 125, written
    assert kinds["reset"] >= 140, kinds  # the sample-shop reset touches nearly every table
    assert set(kinds) <= {"real", "reset", "sample_seed", "build"}, kinds


def test_no_table_gains_a_second_real_writer() -> None:
    new, _ = violations(real_writers(_tree()["table_access"]), ALLOWED)
    assert new == {}, f"{FIX_HINT} Tables with more than one real writer: {sorted(new.items())}"


def test_the_allowlist_has_no_stale_rows() -> None:
    _, stale = violations(real_writers(_tree()["table_access"]), ALLOWED)
    found = real_writers(_tree()["table_access"])
    assert stale == {}, (
        "These rows no longer match their table (a writer moved or the table has one writer "
        "now): update or delete them so the list only shrinks: "
        f"{[(t, stale[t], found.get(t, ())) for t in sorted(stale)]}"
    )


def test_allowlist_rows_are_well_formed_and_unique() -> None:
    tables = [row.table for row in ALLOWED]
    assert len(tables) == len(set(tables))
    for row in ALLOWED:
        assert row.reason and ITEM.match(row.item), row
        assert row.writers == tuple(sorted(row.writers)) and len(row.writers) >= 2, row
        assert all((SRC / f).is_file() for f in row.writers), row


def test_a_planted_second_writer_fails_the_gate() -> None:
    """Red-proof on the real map: a second writer on a one-writer table, and one more writer on
    an allowlisted table, both fail; deleting a writer of a row makes the row stale."""
    found = real_writers(_tree()["table_access"])
    one = "campaign_metrics_daily"
    planted = {**found, one: (*found[one], "services/planted/second.py")}
    new, _ = violations(planted, ALLOWED)
    assert set(new) == {one}

    row = ALLOWED[0]
    planted = {**found, row.table: tuple(sorted({*row.writers, "services/planted/x.py"}))}
    new, stale = violations(planted, ALLOWED)
    assert row.table in new and row.table in stale

    fixed = {**found, row.table: row.writers[:1]}
    new, stale = violations(fixed, ALLOWED)
    assert row.table not in new and row.table in stale


def test_campaign_metrics_daily_has_its_one_writer() -> None:
    """GAP-b12-campaign-metrics-writer: the ETL-B12 TikTok ads upsert is the table's writer."""
    body = _tree()["table_access"]["campaign_metrics_daily"]
    real = [s for s in body["write_sites"] if body["writer_kinds"][s["file"]] == "real"]
    assert {(s["file"].removeprefix(PREFIX), s["function"]) for s in real} == {
        ("services/ingest/tiktok_ads.py", "upsert_campaign_days")
    }


@pytest.mark.parametrize("table", ["shop_channel_metrics_daily", "product_channel_metrics_daily"])
def test_the_channel_tables_have_their_one_writer(table: str) -> None:
    """GAP-channel-split-daily-writer (v10 §6.7, D684 rule 5): the channel-split materializer is
    each channel table's one real writer (it left PENDING_WRITER when it landed)."""
    body = _tree()["table_access"][table]
    real = [s for s in body["write_sites"] if body["writer_kinds"][s["file"]] == "real"]
    assert {(s["file"].removeprefix(PREFIX), s["function"]) for s in real} == {
        ("services/shopee_analytics/materialize.py", "_write_channels")
    }


def test_documented_exceptions_still_exist_beside_one_writer() -> None:
    found = real_writers(_tree()["table_access"])
    for doc in DOCUMENTED:
        tree = ast.parse((SRC / doc.file).read_text(encoding="utf-8"))
        functions = {
            n.name for n in ast.walk(tree) if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))
        }
        names = {n.id for n in ast.walk(tree) if isinstance(n, ast.Name)}
        assert doc.function in functions and doc.model in names, doc
        assert doc.op in {"insert", "update", "delete"} and doc.reason and ITEM.match(doc.item)
        assert doc.file not in found[doc.table], f"{doc.file} is now a visible writer: {doc}"


def test_tables_waiting_for_their_writer_have_at_most_one() -> None:
    found = real_writers(_tree()["table_access"])
    for table, item in PENDING_WRITER.items():
        assert ITEM.match(item)
        assert len(found[table]) <= 1, (table, found[table], item)


def test_the_decision_tables_have_their_one_writer() -> None:
    """ETL-R5 (D684 rule 5): ``domains.decisions.writer`` writes the card and plan tables, and
    ``domains.decisions.backfill`` alone sets a shop's read switch (GAP-decision-read-switch)."""
    found = real_writers(_tree()["table_access"])
    writer, backfill = "domains/decisions/writer.py", "domains/decisions/backfill.py"
    assert {
        t: sorted(found.get(t, ()))
        for t in (
            "decision_cards",
            "decision_plans",
            "decision_plan_cards",
            "decision_read_switches",
        )
    } == {
        "decision_cards": [writer],
        "decision_plans": [writer],
        "decision_plan_cards": [writer],
        "decision_read_switches": [backfill],
    }
