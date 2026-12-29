"""EG-3: the read-only pipeline tools read a bounded slice of prod by default.

Default = the sample shop + one real shop, a bounded window and a LIMIT on raw-row queries;
`--full` restores every shop and no LIMIT. No database: fake connections and cursors.
"""

from __future__ import annotations

import argparse
import asyncio
import importlib.util
import sys
import uuid
from pathlib import Path
from types import SimpleNamespace
from typing import Any

BIN = Path(__file__).resolve().parents[2] / "fasttrack" / "bin"


def _load(name: str) -> Any:
    spec = importlib.util.spec_from_file_location(name, BIN / f"{name}.py")
    mod = importlib.util.module_from_spec(spec)
    sys.modules.setdefault(name, mod)
    spec.loader.exec_module(mod)
    return mod


scope = _load("ro_scope")
dryrun = _load("dryrun_job")
shape = _load("shape_probe")
md = _load("metric_diff")

SAMPLE = uuid.UUID(int=900)
REAL_LOW = uuid.UUID(int=5)
REAL_MID = uuid.UUID(int=7)
REAL_HIGH = uuid.UUID(int=9)
SANDBOX = uuid.UUID(int=1)
ROWS = [
    {"id": REAL_HIGH, "kind": "real"},
    {"id": SANDBOX, "kind": "sandbox"},
    {"id": REAL_LOW, "kind": "real"},
    {"id": SAMPLE, "kind": "sample"},
    {"id": REAL_MID, "kind": "real"},
]


class _Result:
    def __init__(self, rows: list[Any]) -> None:
        self._rows = rows

    def mappings(self) -> _Result:
        return self

    def all(self) -> list[Any]:
        return self._rows


class _DiscoverConn:
    """A connection that answers the shop discovery query and records every statement."""

    def __init__(self, rows: list[dict[str, Any]]) -> None:
        self.rows = rows
        self.sql: list[str] = []

    async def execute(self, stmt: Any, params: Any = None) -> _Result:
        self.sql.append(str(stmt))
        return _Result(self.rows)


# ---------------------------------------------------------------- default shop selection
def test_default_is_the_sample_shop_plus_the_first_real_shop() -> None:
    assert scope.pick_default_shops(ROWS) == [SAMPLE, REAL_LOW]


def test_default_without_a_sample_shop_is_one_real_shop() -> None:
    real_only = [r for r in ROWS if r["kind"] == "real"]
    assert scope.pick_default_shops(real_only) == [REAL_LOW]


def test_resolve_default_reads_the_shops_table_once() -> None:
    conn = _DiscoverConn(ROWS)
    got, mode = asyncio.run(scope.resolve_shops(conn, [], full=False))
    assert (got, mode) == ([SAMPLE, REAL_LOW], "default")
    assert len(conn.sql) == 1 and "shops" in conn.sql[0]


def test_resolve_full_is_every_sample_and_real_shop_and_never_the_sandbox() -> None:
    got, mode = asyncio.run(scope.resolve_shops(_DiscoverConn(ROWS), [], full=True))
    assert (got, mode) == ([SAMPLE, REAL_LOW, REAL_MID, REAL_HIGH], "full")


def test_resolve_explicit_shops_skip_discovery() -> None:
    conn = _DiscoverConn(ROWS)
    got, mode = asyncio.run(scope.resolve_shops(conn, [REAL_HIGH, REAL_MID], full=False))
    assert (got, mode) == ([REAL_HIGH, REAL_MID], "explicit")
    assert conn.sql == []


def test_full_with_explicit_shops_keeps_those_shops() -> None:
    got, mode = asyncio.run(scope.resolve_shops(_DiscoverConn(ROWS), [REAL_MID], full=True))
    assert (got, mode) == ([REAL_MID], "explicit")


# ---------------------------------------------------------------- limits and printed lines
def test_row_limit_is_set_by_default_and_gone_with_full() -> None:
    assert scope.row_limit(full=False) == scope.DEFAULT_ROW_LIMIT
    assert scope.row_limit(full=True) is None


def test_full_read_line_is_one_line() -> None:
    line = scope.full_read_line()
    assert line.startswith("FULL READ") and "\n" not in line


def test_scope_line_shows_shops_rows_and_mode() -> None:
    assert scope.scope_line(2, 41, "default") == "ROWS_READ shops=2 rows=41 scope=default"


def test_row_counter_adds_rowcounts_and_ignores_unknown() -> None:
    counter = scope.RowCounter()
    counter.on_execute(None, SimpleNamespace(rowcount=5), "s", (), None, False)
    counter.on_execute(None, SimpleNamespace(rowcount=-1), "s", (), None, False)
    counter.on_execute(None, SimpleNamespace(rowcount=3), "s", (), None, False)
    assert counter.rows == 8


# ---------------------------------------------------------------- shape_probe
class _ProbeConn:
    def __init__(self) -> None:
        self.sql: list[str] = []

    async def execute(self, stmt: Any, params: Any = None) -> Any:
        text = str(stmt)
        self.sql.append(text)
        low = text.lower()
        if "information_schema.columns" in low and "user-defined" not in low:
            return _Rows([("shop_id", "uuid"), ("day", "date"), ("status", "text")])
        if "user-defined" in low or "pg_get_constraintdef" in low or "key_column_usage" in low:
            return _Rows([])
        if "pg_index" in low:
            return _Rows([])
        if "group by" in low and "having" in low:
            return _Rows([(0, 0)])
        if "group by" in low and "as date" in low:
            return _Rows([(__import__("datetime").date(2026, 12, 1), 4)])
        if "group by" in low:
            return _Rows([("paid", 3)])
        if "count(" in low and "min(" not in low and "count(distinct" not in low:
            return _Rows([4])
        return _Rows([(4, 3, None, None)])


class _Rows:
    def __init__(self, rows: list[Any]) -> None:
        self._rows = rows

    def all(self) -> list[Any]:
        return self._rows

    def one(self) -> Any:
        return self._rows[0]

    def scalar_one(self) -> Any:
        return self._rows[0]


def _probe(**kw: Any) -> tuple[dict[str, Any], _ProbeConn]:
    conn = _ProbeConn()
    return asyncio.run(shape.probe(conn, "t", **kw)), conn


def test_probe_raw_row_queries_carry_a_limit_by_default() -> None:
    _rep, conn = _probe(shops=[SAMPLE], row_limit=scope.row_limit(full=False))
    day_sql = [s for s in conn.sql if "AS DATE" in s and "GROUP BY" in s]
    enum_sql = [s for s in conn.sql if "GROUP BY public.t." in s and "AS DATE" not in s]
    assert day_sql and all("LIMIT" in s for s in day_sql)
    assert enum_sql and all("LIMIT" in s for s in enum_sql)


def test_probe_full_has_no_limit() -> None:
    _rep, conn = _probe(row_limit=None)
    assert [s for s in conn.sql if "LIMIT" in s] == []


def test_probe_restricts_a_shop_table_to_the_given_shops() -> None:
    _rep, conn = _probe(shops=[SAMPLE, REAL_LOW], row_limit=100)
    counted = [s for s in conn.sql if "count(*)" in s.lower()]
    assert counted and all("IN (" in s.upper() for s in counted)


def test_probe_report_lists_shop_hashes_only() -> None:
    rep, _conn = _probe(shops=[SAMPLE, REAL_LOW], row_limit=100)
    assert rep["shop_hashes"] == [shape.hash_value(SAMPLE), shape.hash_value(REAL_LOW)]
    assert str(SAMPLE) not in shape.render(rep)


def test_shape_probe_parses_repeated_shops_and_full() -> None:
    a = shape.parse_args(["t", "--shop", str(SAMPLE), "--shop", str(REAL_LOW), "--full"])
    assert (a.shop, a.full) == ([str(SAMPLE), str(REAL_LOW)], True)
    assert shape.parse_args(["t"]).full is False


def test_shape_probe_fails_closed_when_no_shop_resolves(
    monkeypatch: Any, tmp_path: Path, capsys: Any
) -> None:
    import contextlib

    probed: list[Any] = []

    @contextlib.asynccontextmanager
    async def fake_open_ro(url: str, **kw: Any) -> Any:
        yield _DiscoverConn([])  # the shops table holds no sample and no real shop

    async def fake_probe(conn: Any, table: str, **kw: Any) -> dict[str, Any]:
        probed.append(kw)
        return {}

    monkeypatch.setattr(shape, "open_ro", fake_open_ro)
    monkeypatch.setattr(shape, "probe", fake_probe)
    monkeypatch.setattr(shape.dryrun, "read_dsn", lambda p: "postgresql://x/y")
    monkeypatch.setattr(shape, "_inside_repo", lambda p: False)
    rc = shape.main(["some_table", "--out", str(tmp_path / "o.md")])
    assert rc != 0
    assert probed == []  # nothing was read, in particular nothing unscoped
    assert "no shop" in capsys.readouterr().err


# ---------------------------------------------------------------- dryrun_job
def test_dryrun_scope_filters_a_shop_list_inside_the_read_path() -> None:
    token = dryrun.SCOPE.set(frozenset({SAMPLE}))
    try:
        assert dryrun.scoped([SAMPLE, REAL_LOW, SAMPLE]) == [SAMPLE, SAMPLE]
    finally:
        dryrun.SCOPE.reset(token)


def test_dryrun_scope_unset_keeps_every_shop() -> None:
    assert dryrun.scoped([SAMPLE, REAL_LOW]) == [SAMPLE, REAL_LOW]


def test_dryrun_connector_select_is_limited_unless_full() -> None:
    assert "LIMIT" in str(dryrun.connector_stmt(100)).upper()
    assert "LIMIT" not in str(dryrun.connector_stmt(None)).upper()


class _RecSession:
    """Records the compiled SQL and bound params of the statement the tool owns."""

    def __init__(self) -> None:
        self.sql: list[str] = []
        self.params: list[dict[str, Any]] = []

    async def execute(self, stmt: Any) -> Any:
        compiled = stmt.compile()
        self.sql.append(str(compiled).upper())
        self.params.append(dict(compiled.params))
        return SimpleNamespace(scalars=lambda: iter([]))


def _run_connector(scope_ids: Any) -> _RecSession:
    rec = _RecSession()
    token = dryrun.SCOPE.set(scope_ids)
    try:
        asyncio.run(dryrun._connector_shops(rec))
    finally:
        dryrun.SCOPE.reset(token)
    return rec


def test_dryrun_default_connector_query_filters_shops_in_sql_with_bound_ids() -> None:
    rec = _run_connector(frozenset({SAMPLE, REAL_LOW}))
    assert "WHERE" in rec.sql[0] and "SHOP_ID IN" in rec.sql[0]
    bound = [v for k, v in rec.params[0].items() if k.startswith("shop_id")]
    assert {x for b in bound for x in (b if isinstance(b, (list, tuple, set)) else [b])} == {
        SAMPLE,
        REAL_LOW,
    }


def test_dryrun_full_connector_query_has_no_shop_filter() -> None:
    rec = _run_connector(None)
    assert "WHERE" not in rec.sql[0]


def test_dryrun_outcome_prints_rows_read_and_scope() -> None:
    out = dryrun.Outcome(code=0, shops=2, rows=2, role="juli_app", rows_read=77, scope="default")
    lines = out.lines("j")
    assert "rows_read: 77" in lines
    assert "scope: default" in lines


def test_dryrun_full_outcome_says_full_read() -> None:
    out = dryrun.Outcome(code=0, shops=9, rows=9, role="juli_app", rows_read=5, scope="full")
    assert scope.full_read_line() in out.lines("j")


def test_dryrun_parses_repeated_shops_and_full() -> None:
    a = dryrun.parse_args(["shop_history_extend", "--shop", str(SAMPLE), "--shop", str(REAL_LOW)])
    assert (a.shop, a.full) == ([str(SAMPLE), str(REAL_LOW)], False)
    assert dryrun.parse_args(["shop_history_extend", "--full"]).full is True


# ---------------------------------------------------------------- metric_diff
def test_metric_diff_shop_is_optional_and_full_is_a_flag() -> None:
    a = md.parse_args(["--base", "HEAD"])
    assert (a.shop, a.full) == ([], False)
    b = md.parse_args(["--base", "HEAD", "--shop", str(SAMPLE), "--full"])
    assert (b.shop, b.full) == ([str(SAMPLE)], True)


def test_metric_diff_worker_command_carries_shops_and_full() -> None:
    args = argparse.Namespace(
        window="7d", limit_seconds=5.0, shop=[str(SAMPLE)], end=None, full=True
    )
    cmd = md.worker_command("py", args)
    assert cmd.count("--shop") == 1 and "--full" in cmd
    default = md.worker_command(
        "py", argparse.Namespace(**{**vars(args), "full": False, "shop": []})
    )
    assert "--full" not in default and "--shop" not in default


def test_metric_diff_window_default_is_still_bounded() -> None:
    assert md.parse_args(["--base", "HEAD"]).window == "7d"


def test_metric_diff_worker_payload_round_trips_rows_read() -> None:
    payload = md.encode_worker({"rows": [{"platform": "shopee", "values": {}}], "rows_read": 12})
    got = md.decode_worker("noise\n" + payload)
    assert got["rows_read"] == 12 and got["rows"][0]["platform"] == "shopee"


def test_metric_diff_reader_reports_a_shop_without_data_as_empty(monkeypatch: Any) -> None:
    class NoShopeeData(Exception):
        pass

    class _Lc:
        @staticmethod
        async def in_process_api(*_a: Any) -> dict[str, Any]:
            raise NoShopeeData

    class _Sess:
        async def execute(self, *_a: Any) -> Any:
            return SimpleNamespace(scalar_one=lambda: "shopee")

    monkeypatch.setattr(md, "_load", lambda _name: _Lc)
    got = asyncio.run(md.default_reader(_Sess(), SAMPLE, None))
    assert got == {"_platform": "shopee"}
