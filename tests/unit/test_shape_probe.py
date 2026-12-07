"""`fasttrack/bin/shape_probe.py` (W50 A7): what a table really holds, read-only.

The Postgres cases run on the LOCAL throwaway database (`fasttrack/bin/pg-test.sh
tests/unit/test_shape_probe.py`); they skip without one. Fixtures are synthetic: a planted
duplicate on a declared key, a cancelled status, nulls, a partial day and a gap.
"""

from __future__ import annotations

import asyncio
import importlib.util
import os
import sys
import textwrap
import uuid
from datetime import date, timedelta
from pathlib import Path

import pytest
from sqlalchemy import (
    Column,
    Date,
    MetaData,
    Numeric,
    Table,
    Text,
    create_engine,
    func,
    select,
)
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.exc import DBAPIError

REPO = Path(__file__).resolve().parents[2]
_spec = importlib.util.spec_from_file_location("shape_probe", REPO / "fasttrack/bin/shape_probe.py")
shape = importlib.util.module_from_spec(_spec)
sys.modules["shape_probe"] = shape
_spec.loader.exec_module(shape)

PG_URL = os.environ.get("DATABASE_URL", "").strip()
requires_postgres = pytest.mark.skipif(
    not PG_URL.startswith("postgresql"), reason="DATABASE_URL is not set to a Postgres instance"
)
pytestmark = pytest.mark.timeout(120)

SHOP = uuid.uuid4()
OTHER = uuid.uuid4()
DAY0 = date(2026, 1, 1)


def test_hash_is_short_stable_and_not_the_value():
    h = shape.hash_value("abc-123")
    assert h == shape.hash_value("abc-123") and h != shape.hash_value("abc-124")
    assert len(h) == 10 and "abc" not in h


def test_assumed_keys_come_from_the_code(tmp_path):
    src = tmp_path / "pkg"
    (src / "models").mkdir(parents=True)
    (src / "models" / "m.py").write_text(
        textwrap.dedent(
            """
            class Widget(Base):
                __tablename__ = "widgets"
            """
        )
    )
    (src / "repo.py").write_text(
        textwrap.dedent(
            '''
            from sqlalchemy.dialects.postgresql import insert as pg_insert

            def up(rows):
                stmt = pg_insert(Widget).values(rows).on_conflict_do_update(
                    index_elements=["shop_id", "sku"], set_={}
                )
                return stmt

            def up2(rows):
                stmt = pg_insert(Widget)
                return stmt.on_conflict_do_nothing(
                    index_elements=[Widget.shop_id, Widget.day]
                )

            RAW = """
            INSERT INTO public.gadgets (a, b) VALUES (1, 2)
            ON CONFLICT (a, b) DO NOTHING
            """
            '''
        )
    )
    found = shape.scan_assumed_keys(src)
    assert ("shop_id", "sku") in found["widgets"]
    assert ("shop_id", "day") in found["widgets"]
    assert ("a", "b") in found["gadgets"]


# ---------------------------------------------------------------- Postgres
def _table_name() -> str:
    return "shape_probe_t_" + uuid.uuid4().hex[:10]


@pytest.fixture
def table():
    name = _table_name()
    eng = create_engine(PG_URL)
    tbl = _orders_table(name)
    with eng.begin() as c:
        tbl.create(c)
        rows = []
        for d in range(10):
            n = 1 if d == 4 else 6  # day 4 is a partial day; day 7 is missing: a gap
            if d == 7:
                continue
            for i in range(n):
                rows.append((uuid.uuid4(), SHOP, f"ord-{d}-{i}", "completed", 10 + i, None, d))
        rows.append((uuid.uuid4(), SHOP, "ord-0-0", "cancelled", 5, "x", 0))  # duplicate key
        rows.append((uuid.uuid4(), OTHER, "ord-9-0", "completed", 7, "y", 9))
        c.execute(
            tbl.insert(),
            [
                {
                    "id": rid,
                    "shop_id": shop,
                    "order_no": order_no,
                    "status": status,
                    "amount": amount,
                    "note": note,
                    "day": DAY0 + timedelta(days=d),
                }
                for rid, shop, order_no, status, amount, note, d in rows
            ],
        )
    yield name
    with eng.begin() as c:
        tbl.drop(c, checkfirst=True)
    eng.dispose()


def _orders_table(name: str) -> Table:
    return Table(
        name,
        MetaData(schema="public"),
        Column("id", UUID(as_uuid=True), primary_key=True),
        Column("shop_id", UUID(as_uuid=True), nullable=False),
        Column("order_no", Text),
        Column("status", Text),
        Column("amount", Numeric),
        Column("note", Text),
        Column("day", Date, nullable=False),
    )


async def _probe(name: str, **kw):
    async with shape.open_ro(PG_URL, limit_seconds=30) as conn:
        return await shape.probe(conn, name, **kw)


@requires_postgres
async def test_probe_reports_every_edge_case(table):
    rep = await _probe(table, keys=[("shop_id", "order_no")], shop=SHOP)
    assert rep["rows"] == 50
    cols = {c["name"]: c for c in rep["columns"]}
    assert cols["note"]["null_rate"] > 0.9
    assert {v["value"]: v["count"] for v in cols["status"]["values"]} == {
        "completed": 49,
        "cancelled": 1,
    }
    dup = next(k for k in rep["keys"] if k["columns"] == ("shop_id", "order_no"))
    assert dup["duplicate_groups"] == 1 and dup["extra_rows"] == 1
    pk = next(k for k in rep["keys"] if k["kind"] == "PRIMARY KEY")
    assert pk["duplicate_groups"] == 0
    assert cols["amount"]["min"] == "5" and cols["amount"]["max"] is not None
    assert [d["day"] for d in rep["gaps"]] == [str(DAY0 + timedelta(days=7))]
    assert [d["day"] for d in rep["partial_days"]] == [str(DAY0 + timedelta(days=4))]
    assert rep["partial_ratio"] == 0.5


@requires_postgres
async def test_ids_and_free_text_are_hashed_numbers_kept(table):
    rep = await _probe(table, shop=SHOP)
    text_out = shape.render(rep)
    assert str(SHOP) not in text_out and "ord-0-0" not in text_out
    cols = {c["name"]: c for c in rep["columns"]}
    assert cols["id"]["hashed"] and cols["order_no"]["hashed"] and not cols["amount"]["hashed"]


@requires_postgres
async def test_a_write_inside_the_probe_session_is_rejected(table):
    async with shape.open_ro(PG_URL, limit_seconds=30) as conn:
        with pytest.raises(DBAPIError) as err:
            await conn.execute(_orders_table(table).delete())
        assert shape.sqlstate(err.value) == "25006"
    with create_engine(PG_URL).connect() as c:
        assert c.execute(select(func.count()).select_from(_orders_table(table))).scalar() > 0


@requires_postgres
async def test_unknown_table_is_reported_not_guessed():
    name = "no_such_table_" + uuid.uuid4().hex[:6]
    with pytest.raises(shape.NoSuchTable) as excinfo:
        await _probe(name)
    assert name in str(excinfo.value)


@requires_postgres
async def test_main_writes_the_report_outside_the_repo(table, tmp_path, capsys):
    dsn = tmp_path / "ro.dsn"
    dsn.write_text(PG_URL.replace("postgresql+asyncpg://", "postgresql://") + "\n")
    out = tmp_path / "probe.md"
    args = [table, "--dsn-file", str(dsn), "--out", str(out), "--shop", str(SHOP)]
    code = await asyncio.to_thread(shape.main, args)
    assert code == 0 and out.exists()
    printed = capsys.readouterr().out
    assert str(SHOP) not in printed and str(SHOP) not in out.read_text()


def test_out_path_inside_the_repo_is_refused(tmp_path, capsys):
    dsn = tmp_path / "ro.dsn"
    dsn.write_text("postgresql://u:pw@localhost/db\n")
    code = shape.main(["t", "--dsn-file", str(dsn), "--out", str(REPO / "probe.md")])
    assert code == 2 and "inside the repo" in capsys.readouterr().err


def test_bad_dsn_file_is_a_usage_error_and_never_printed(tmp_path, capsys):
    dsn = tmp_path / "bad.dsn"
    dsn.write_text("nope")
    assert shape.main(["t", "--dsn-file", str(dsn), "--out", str(tmp_path / "o.md")]) == 2
    err = capsys.readouterr()
    assert "nope" not in err.out


@requires_postgres
async def test_partial_ratio_flag_changes_what_counts_as_partial(table, tmp_path):
    dsn = tmp_path / "ro.dsn"
    dsn.write_text(PG_URL.replace("postgresql+asyncpg://", "postgresql://") + "\n")
    out = tmp_path / "probe.md"
    args = [table, "--dsn-file", str(dsn), "--out", str(out), "--shop", str(SHOP)]
    assert await asyncio.to_thread(shape.main, [*args, "--partial-ratio", "0.5"]) == 0
    assert "partial days: " + str(DAY0 + timedelta(days=4)) in out.read_text()
    assert await asyncio.to_thread(shape.main, [*args, "--partial-ratio", "0.1"]) == 0
    text_out = out.read_text()
    assert "partial = < 0.1 x median" in text_out and "partial days: none" in text_out


@requires_postgres
async def test_read_only_session_sets_idle_and_keepalive_timeouts():
    """A killed run must not leave its session open: the server drops it after 120 s idle."""
    from sqlalchemy import text as sql

    async with shape.open_ro(PG_URL, limit_seconds=30) as conn:
        idle = (await conn.execute(sql("SHOW idle_in_transaction_session_timeout"))).scalar_one()
    # tcp_keepalives_* read 0 on a unix-socket test connection (they only apply to TCP): the
    # keepalive statements are asserted through the shared tuple below
    assert idle == "2min"
    assert "SET tcp_keepalives_idle = 30" in shape.dryrun.RO_SESSION_SETTINGS
    assert shape.dryrun.RO_SESSION_SETTINGS[0] == "SET idle_in_transaction_session_timeout = '120s'"


def test_metric_diff_and_dryrun_issue_the_same_session_settings():
    spec = importlib.util.spec_from_file_location(
        "metric_diff_t", REPO / "fasttrack/bin/metric_diff.py"
    )
    md = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(md)
    assert md.RO_SESSION_SETTINGS == shape.dryrun.RO_SESSION_SETTINGS
