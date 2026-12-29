"""db_usage_snapshot row shaping and failure handling, with a fake fetch (no DB)."""

from __future__ import annotations

import asyncio
import importlib.util
import json
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any

BIN = Path(__file__).resolve().parents[2] / "fasttrack" / "bin"
_spec = importlib.util.spec_from_file_location("db_usage_snapshot", BIN / "db_usage_snapshot.py")
snap = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(snap)

NOW = datetime(2026, 1, 2, 3, 4, 5, tzinfo=UTC)
UUID = "11111111-2222-3333-4444-555555555555"


class FakeFetch:
    def __init__(self, statements: Any) -> None:
        self.statements = statements

    async def __call__(self, sql: str) -> list[dict[str, Any]]:
        if sql == snap.STARTED_SQL:
            return [{"started": NOW}]
        if sql == snap.ACTIVITY_SQL:
            return [
                {"usename": "app", "application_name": "api", "state": "idle", "n": 5},
                {"usename": "app", "application_name": None, "state": None, "n": 1},
            ]
        if sql == snap.DATABASE_SQL:
            return [
                {
                    "tup_returned": 10,
                    "tup_fetched": 4,
                    "temp_bytes": Decimal("2048"),
                    "temp_files": 1,
                    "blks_read": 7,
                }
            ]
        if isinstance(self.statements, Exception):
            raise self.statements
        return self.statements


def test_collect_shapes_every_section() -> None:
    stmts = [
        {
            "queryid": -123,
            "rolname": "app",
            "calls": 3,
            "rows": 900,
            "total_exec_time": 12.345,
            "temp_blks_written": 0,
            "query": f"SELECT *   FROM t WHERE shop_id = '{UUID}' AND n = 1234567",
        },
        {
            "queryid": None,
            "rolname": None,
            "calls": 1,
            "rows": 2,
            "total_exec_time": 0.5,
            "temp_blks_written": 4,
            "query": "<insufficient privilege>",
        },
    ]
    record = asyncio.run(snap.collect(FakeFetch(stmts), NOW))
    assert record["ts"] == NOW.isoformat()
    assert record["postmaster_start"] == NOW.isoformat()
    assert record["activity"][1] == {
        "usename": "app",
        "application_name": "",
        "state": None,
        "n": 1,
    }
    assert record["database"]["temp_bytes"] == 2048.0
    first, second = record["statements"]
    assert first["queryid"] == "-123" and first["total_exec_time"] == 12.3
    assert first["query"] == "SELECT * FROM t WHERE shop_id = '<id>' AND n = <id>"
    assert second["query"] is None and second["queryid"] is None
    assert "statements_error" not in record


def test_statements_failure_is_recorded_not_raised() -> None:
    class Boom(Exception):
        sqlstate = "42P01"

    record = asyncio.run(snap.collect(FakeFetch(Boom()), NOW))
    assert record["statements"] == []
    assert record["statements_error"] == "Boom sqlstate=42P01"
    assert record["activity"]


def test_every_query_is_a_select_and_statements_are_top_20_by_rows() -> None:
    assert "ORDER BY s.rows DESC LIMIT 20" in snap.STATEMENTS_SQL
    for sql in (snap.ACTIVITY_SQL, snap.DATABASE_SQL, snap.STARTED_SQL, snap.STATEMENTS_SQL):
        assert sql.startswith("SELECT")


def test_query_text_is_cut_to_120_chars() -> None:
    assert len(snap.clean_query("SELECT " + "x" * 500)) == 120


def test_connection_failure_exits_zero_without_the_dsn(tmp_path: Path, capsys: Any) -> None:
    dsn = tmp_path / "ro.dsn"
    dsn.write_text("postgresql://user:secretpw@127.0.0.1:1/db")
    out = tmp_path / "usage.jsonl"
    code = snap.main(["--out", str(out), "--dsn-file", str(dsn)])
    captured = capsys.readouterr()
    assert code == 0
    assert not out.exists()
    assert "error" in captured.err
    assert "secretpw" not in captured.err + captured.out


def test_append_line_writes_one_json_line_per_run(tmp_path: Path) -> None:
    out = tmp_path / "sub" / "usage.jsonl"
    snap.append_line(out, {"a": 1})
    snap.append_line(out, {"a": 2})
    assert [json.loads(x) for x in out.read_text().splitlines()] == [{"a": 1}, {"a": 2}]
