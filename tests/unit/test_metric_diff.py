"""`fasttrack/bin/metric_diff.py` (W50 A8): base vs head headline metrics, read-only.

Postgres cases run on the LOCAL throwaway database (`fasttrack/bin/pg-test.sh
tests/unit/test_metric_diff.py`); they skip without one.
"""

from __future__ import annotations

import importlib.util
import os
import subprocess
import sys
import uuid
from decimal import Decimal
from pathlib import Path

import pytest
from sqlalchemy import Column, MetaData, Numeric, Table, Text, create_engine, func, select
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

REPO = Path(__file__).resolve().parents[2]
_spec = importlib.util.spec_from_file_location("metric_diff", REPO / "fasttrack/bin/metric_diff.py")
md = importlib.util.module_from_spec(_spec)
sys.modules["metric_diff"] = md
_spec.loader.exec_module(md)

PG_URL = os.environ.get("DATABASE_URL", "").strip()
requires_postgres = pytest.mark.skipif(
    not PG_URL.startswith("postgresql"), reason="DATABASE_URL is not set to a Postgres instance"
)
pytestmark = pytest.mark.timeout(120)

METRICS = (("gmv", "GMV", "money"), ("orders", "Đơn", "count"), ("margin", "Biên", "pp"))
SHOP = uuid.uuid4()


def _rows(gmv: str, orders: str = "10", margin: str | None = "12.5") -> list[dict]:
    return [{"platform": "shopee", "values": {"gmv": gmv, "orders": orders, "margin": margin}}]


def test_identical_sides_have_no_difference():
    lines, code = md.compare(_rows("1000"), _rows("1000"), {}, METRICS)
    assert code == 0 and "unexplained_differences=0" in lines[-1]


def test_a_difference_without_a_reason_fails():
    lines, code = md.compare(_rows("1000"), _rows("900"), {}, METRICS)
    assert code == 1 and "UNEXPLAINED" in "\n".join(lines)
    assert "-10.00%" in "\n".join(lines) and "unexplained_differences=1" in lines[-1]


def test_a_reason_line_explains_it():
    lines, code = md.compare(
        _rows("1000"), _rows("900"), {"gmv": "cancelled orders now dropped"}, METRICS
    )
    assert code == 0 and "cancelled orders now dropped" in "\n".join(lines)


def test_missing_on_one_side_is_a_difference_not_a_zero():
    _, code = md.compare(_rows("1000"), _rows("1000", margin=None), {}, METRICS)
    assert code == 1


def test_a_reason_for_another_metric_does_not_cover_it():
    _, code = md.compare(_rows("1000"), _rows("900"), {"orders": "x"}, METRICS)
    assert code == 1


def test_reasons_file_is_one_metric_per_line(tmp_path):
    f = tmp_path / "reasons.txt"
    f.write_text("# comment\ngmv: dropped cancelled\n\norders : none\nbad line\n")
    assert md.read_reasons(f) == {"gmv": "dropped cancelled", "orders": "none"}
    assert md.read_reasons(None) == {}


def test_export_holds_the_commit_tree_and_not_the_working_changes(tmp_path):
    dest = md.export_sha("HEAD", tmp_path / "x")
    committed = subprocess.run(
        ["git", "show", "HEAD:fasttrack/bin/live_check.py"],
        capture_output=True,
        text=True,
        check=True,
    ).stdout
    assert (dest / "fasttrack" / "bin" / "live_check.py").read_text() == committed
    tracked = subprocess.run(
        ["git", "ls-tree", "--name-only", "HEAD", "backend/src/juli_backend/"],
        capture_output=True,
        text=True,
        check=True,
    ).stdout.split()
    exported = {
        p.name for p in (dest / "backend" / "src" / "juli_backend").iterdir() if p.suffix == ".py"
    }
    assert exported == {n.rsplit("/", 1)[-1] for n in tracked if n.endswith(".py")}


def test_bad_shop_id_is_a_usage_error(capsys):
    assert md.main(["--base", "HEAD", "--shop", "not-a-uuid"]) == 2


# ------------------------------------------- Postgres fixture: a reader that drops rows
@pytest.fixture
def orders_table():
    name = "metric_diff_t_" + uuid.uuid4().hex[:10]
    eng = create_engine(PG_URL)
    tbl = _orders(name)
    with eng.begin() as c:
        tbl.create(c)
        c.execute(
            tbl.insert(),
            [
                {"shop_id": SHOP, "status": st, "gmv": g}
                for st, g in (("completed", 100), ("completed", 50), ("cancelled", 30))
            ],
        )
    yield name
    with eng.begin() as c:
        tbl.drop(c, checkfirst=True)
    eng.dispose()


def _orders(name: str) -> Table:
    return Table(
        name,
        MetaData(schema="public"),
        Column("shop_id", UUID(as_uuid=True)),
        Column("status", Text),
        Column("gmv", Numeric),
    )


def _reader(table: str, *, drop_cancelled: bool):
    async def read(session, shop, _win):
        t = _orders(table)
        query = select(func.sum(t.c.gmv), func.count()).where(t.c.shop_id == shop)
        if drop_cancelled:
            query = query.where(t.c.status != "cancelled")
        row = (await session.execute(query)).one()
        return {"gmv": Decimal(row[0]), "orders": Decimal(row[1]), "_platform": "shopee"}

    return read


async def _side(table: str, *, drop_cancelled: bool) -> list[dict]:
    from juli_backend.core.config.runtime import async_database_url

    eng = create_async_engine(async_database_url(PG_URL))
    try:
        factory = async_sessionmaker(eng, expire_on_commit=False)
        return await md.collect(
            factory, [SHOP], None, _reader(table, drop_cancelled=drop_cancelled)
        )
    finally:
        await eng.dispose()


@requires_postgres
async def test_head_that_drops_rows_is_flagged_and_a_reason_clears_it(orders_table):
    base = await _side(orders_table, drop_cancelled=False)
    head = await _side(orders_table, drop_cancelled=True)
    assert base[0]["values"]["orders"] == "3" and head[0]["values"]["orders"] == "2"
    lines, code = md.compare(base, head, {}, METRICS[:2])
    assert code == 1 and "UNEXPLAINED" in "\n".join(lines)
    reasons = {"gmv": "cancelled excluded by design", "orders": "cancelled excluded by design"}
    assert md.compare(base, head, reasons, METRICS[:2])[1] == 0


@requires_postgres
async def test_same_code_both_sides_exits_0(orders_table):
    base = await _side(orders_table, drop_cancelled=False)
    head = await _side(orders_table, drop_cancelled=False)
    assert md.compare(base, head, {}, METRICS[:2])[1] == 0


@requires_postgres
async def test_a_write_in_the_read_path_is_rejected(orders_table):
    async def writer(session, _shop, _win):
        await session.execute(_orders(orders_table).delete())
        return {}

    from juli_backend.core.config.runtime import async_database_url

    eng = create_async_engine(async_database_url(PG_URL))
    try:
        with pytest.raises(DBAPIError) as err:
            await md.collect(async_sessionmaker(eng, expire_on_commit=False), [SHOP], None, writer)
        assert getattr(err.value.orig, "sqlstate", None) == "25006"
    finally:
        await eng.dispose()
