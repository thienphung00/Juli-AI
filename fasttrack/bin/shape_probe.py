#!/usr/bin/env python3
"""Read-only shape probe of one table (W50 A7, grill G4): what prod really holds, before code.

    fasttrack/bin/shape_probe.py <table> [--where SQL] [--keys col,col] [--shop ID]
                                 [--day-col COL] [--partial-ratio 0.5] [--out PATH]
                                 [--dsn-file PATH] [--limit-seconds N]

W49: fixtures assumed shapes prod lacks (duplicate campaigns, a cancelled-order bridge, a
snapshot shape). This reports the shape so the slice's tests can reproduce each edge case:

- row count; null rate per column; min / max of numeric and date columns;
- distinct values (and counts) of every column with <= 30 distinct values (enum-like);
  columns that are ids, names or free text are listed as sha256 hashes (10 hex), numbers kept;
- duplicates on every PRIMARY KEY / UNIQUE constraint and unique index, on each `--keys`
  group, and on every key the CODE treats as unique (an `ast` scan of `backend/src` for
  `ON CONFLICT` targets: `index_elements=[...]` and raw SQL), flagged "not enforced" when the
  database has no such constraint;
- rows per day (first date column, or `--day-col`), with partial days (fewer rows than
  `--partial-ratio` x the median day) and gaps flagged.

Read-only like `dryrun_job.py`: the RO DSN (`~/.juli-prod-ro.dsn`), one connection,
`SET TRANSACTION READ ONLY` first, `default_transaction_read_only` on, a statement timeout,
always rolled back. A write gives SQLSTATE 25006. Only the exception type and SQLSTATE are
printed on error, never the DSN. The report goes to a local file (default
`$JULI_WORK_DIR/_tools/shape-probes/`, default `~/Juli-AI-v2/work`), never inside the repo; stdout gets its path and a
one-line summary. The shop id is shown only as its hash.
Exit 0 ok; 1 database error; 2 usage (bad DSN file, unknown table, `--out` inside the repo).
"""

from __future__ import annotations

import argparse
import ast
import asyncio
import contextlib
import hashlib
import importlib.util
import re
import statistics
import sys
import uuid
from collections import defaultdict
from collections.abc import AsyncIterator
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any

REPO = Path(__file__).resolve().parents[2]
for _p in (REPO / "backend" / "src", REPO):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

_HERE = Path(__file__).resolve().parent
_spec = importlib.util.spec_from_file_location("dryrun_job", _HERE / "dryrun_job.py")
assert _spec and _spec.loader
dryrun = importlib.util.module_from_spec(_spec)
sys.modules.setdefault("dryrun_job", dryrun)
_spec.loader.exec_module(dryrun)
ro_scope = dryrun.ro_scope

SRC_ROOT = REPO / "backend" / "src" / "juli_backend"
sys.path.insert(0, str(_HERE.parent))
import paths  # noqa: E402


def default_out_dir() -> Path:
    return paths.tool_dir("shape-probes")


ENUM_MAX_DISTINCT = 30
DEFAULT_PARTIAL_RATIO = 0.5
HASH_LEN = 10
_NUMERIC = {"smallint", "integer", "bigint", "numeric", "real", "double precision"}
_DATES = {"date", "timestamp without time zone", "timestamp with time zone"}
_JSONISH = {"json", "jsonb"}
#: a column named like this holds an identifier or free text: listed hashed
_HASHED_NAME = re.compile(
    r"(^|_)(id|ids|no|number|ref|reference|name|names|title|email|phone|address|note|notes|description|comment|message|"
    r"url|token|sku|code|text|body|username|keyword|query)$"
)
_SCAN_MARKERS = ("on_conflict", "ON CONFLICT", "__tablename__")
_CONFLICT_SQL = re.compile(
    r"INSERT\s+INTO\s+(?:\w+\.)?(\w+)[^;]*?ON\s+CONFLICT\s*\(([^)]*)\)", re.I | re.S
)


class NoShops(Exception):
    """The default scope resolved no shop: reading on would drop the shop filter."""


class NoSuchTable(Exception):
    """The table is not in the database (nothing is guessed)."""


def hash_value(value: Any) -> str:
    return hashlib.sha256(str(value).encode()).hexdigest()[:HASH_LEN]


def sqlstate(exc: BaseException) -> str | None:
    return dryrun._sqlstate(exc)


# ---------------------------------------------------------------- keys the code treats as unique
def _str_list(node: ast.AST) -> list[str] | None:
    if not isinstance(node, ast.List | ast.Tuple):
        return None
    out: list[str] = []
    for el in node.elts:
        if isinstance(el, ast.Constant) and isinstance(el.value, str):
            out.append(el.value)
        elif isinstance(el, ast.Attribute):
            out.append(el.attr)
        else:
            return None
    return out


def _model_of(node: ast.AST) -> str | None:
    """The model class a statement chain inserts into: `insert(Model)` / `pg_insert(Model)`."""
    while isinstance(node, ast.Call | ast.Attribute):
        if isinstance(node, ast.Call):
            fn = node.func
            name = fn.id if isinstance(fn, ast.Name) else getattr(fn, "attr", "")
            if name in ("insert", "pg_insert") and node.args:
                a = node.args[0]
                return a.id if isinstance(a, ast.Name) else None
            node = fn
        else:
            node = node.value
    return None


def scan_assumed_keys(src: Path = SRC_ROOT) -> dict[str, list[tuple[str, ...]]]:
    """table -> key column tuples the code relies on via ON CONFLICT (no hand list)."""
    trees: list[tuple[Path, ast.AST]] = []
    for p in sorted(src.rglob("*.py")):
        text = p.read_text(errors="replace")
        if not any(
            m in text for m in _SCAN_MARKERS
        ):  # most files cannot hold a key: skip the parse
            continue
        try:
            trees.append((p, ast.parse(text)))
        except SyntaxError:
            continue
    tables: dict[str, str] = {}
    for _, tree in trees:
        for cls in (n for n in ast.walk(tree) if isinstance(n, ast.ClassDef)):
            for st in cls.body:
                if (
                    isinstance(st, ast.Assign)
                    and any(isinstance(t, ast.Name) and t.id == "__tablename__" for t in st.targets)
                    and isinstance(st.value, ast.Constant)
                    and isinstance(st.value.value, str)
                ):
                    tables[cls.name] = st.value.value
    found: dict[str, set[tuple[str, ...]]] = defaultdict(set)
    for _, tree in trees:
        for node in ast.walk(tree):
            if (
                isinstance(node, ast.Call)
                and isinstance(node.func, ast.Attribute)
                and node.func.attr in ("on_conflict_do_update", "on_conflict_do_nothing")
            ):
                kw = next((k.value for k in node.keywords if k.arg == "index_elements"), None)
                cols = _str_list(kw) if kw is not None else None
                if not cols:
                    continue
                model = _model_of(node.func.value)
                if model is None and isinstance(kw, ast.List) and kw.elts:  # Model.col elements
                    first = kw.elts[0]
                    if isinstance(first, ast.Attribute) and isinstance(first.value, ast.Name):
                        model = first.value.id
                table = tables.get(model or "")
                if table:
                    found[table].add(tuple(cols))
            elif isinstance(node, ast.Constant) and isinstance(node.value, str):
                for m in _CONFLICT_SQL.finditer(node.value):
                    cols = tuple(c.strip().strip('"') for c in m.group(2).split(",") if c.strip())
                    if cols:
                        found[m.group(1)].add(cols)
    return {t: sorted(v) for t, v in found.items()}


# ---------------------------------------------------------------- read-only connection
APPLICATION_NAME = "ro:shape_probe"  # pg_stat_activity label (EG-1)


@contextlib.asynccontextmanager
async def open_ro(
    url: str, *, limit_seconds: float = 60, counter: Any = None
) -> AsyncIterator[Any]:
    """One READ ONLY transaction, always rolled back; a write raises SQLSTATE 25006."""
    from sqlalchemy import text
    from sqlalchemy.ext.asyncio import create_async_engine
    from sqlalchemy.pool import NullPool

    from juli_backend.core.config.runtime import async_database_url

    engine = create_async_engine(
        async_database_url(url),
        poolclass=NullPool,
        connect_args={"server_settings": {"application_name": APPLICATION_NAME}},
    )
    if counter is not None:
        counter.attach(engine.sync_engine)
    try:
        async with engine.connect() as conn:
            await conn.execute(text("SET TRANSACTION READ ONLY"))
            await conn.execute(
                text(
                    f"SET application_name = '{APPLICATION_NAME}'"
                )  # Supavisor drops the startup one
            )
            for setting in dryrun.RO_SESSION_SETTINGS:
                await conn.execute(text(setting))
            await conn.execute(
                text("SELECT set_config('default_transaction_read_only', 'on', false)")
            )
            await conn.execute(
                text("SELECT set_config('statement_timeout', :ms, true)"),
                {"ms": str(int(limit_seconds * 1000))},
            )
            try:
                yield conn
            finally:
                with contextlib.suppress(Exception):
                    await conn.rollback()
    finally:
        with contextlib.suppress(Exception):
            await engine.dispose()


# ---------------------------------------------------------------- the probe
def _split_table(name: str) -> tuple[str, str]:
    schema, _, table = name.rpartition(".")
    return (schema or "public"), table


_KEYS_SQL = """
SELECT tc.constraint_type, tc.constraint_name,
       array_agg(kcu.column_name::text ORDER BY kcu.ordinal_position)
  FROM information_schema.table_constraints tc
  JOIN information_schema.key_column_usage kcu
    ON kcu.constraint_name = tc.constraint_name
   AND kcu.constraint_schema = tc.constraint_schema AND kcu.table_name = tc.table_name
 WHERE tc.table_schema = :s AND tc.table_name = :t
   AND tc.constraint_type IN ('PRIMARY KEY', 'UNIQUE')
 GROUP BY tc.constraint_type, tc.constraint_name
"""
_UNIQUE_INDEX_SQL = """
SELECT ic.relname,
       array_agg(a.attname::text ORDER BY k.ord)
  FROM pg_index i
  JOIN pg_class ic ON ic.oid = i.indexrelid
  JOIN pg_class tc ON tc.oid = i.indrelid
  JOIN pg_namespace n ON n.oid = tc.relnamespace
  CROSS JOIN LATERAL unnest(i.indkey) WITH ORDINALITY AS k(attnum, ord)
  JOIN pg_attribute a ON a.attrelid = tc.oid AND a.attnum = k.attnum
 WHERE n.nspname = :s AND tc.relname = :t AND i.indisunique AND i.indpred IS NULL
   AND k.attnum > 0 AND NOT i.indisprimary
 GROUP BY ic.relname
"""
_CHECK_SQL = """
SELECT pg_get_constraintdef(c.oid)
  FROM pg_constraint c
  JOIN pg_class t ON t.oid = c.conrelid
  JOIN pg_namespace n ON n.oid = t.relnamespace
 WHERE c.contype = 'c' AND n.nspname = :s AND t.relname = :t
"""


async def probe(
    conn: Any,
    table: str,
    *,
    where: str | None = None,
    keys: list[tuple[str, ...]] | None = None,
    shop: uuid.UUID | None = None,
    shops: list[uuid.UUID] | None = None,
    row_limit: int | None = None,
    day_col: str | None = None,
    partial_ratio: float = DEFAULT_PARTIAL_RATIO,
    assumed: dict[str, list[tuple[str, ...]]] | None = None,
) -> dict[str, Any]:
    import sqlalchemy as sa

    schema, tname = _split_table(table)
    shop_ids = [str(x) for x in (shops or ([shop] if shop else []))]
    cols_rows = (
        await conn.execute(
            sa.text(
                "SELECT column_name, data_type FROM information_schema.columns "
                "WHERE table_schema = :s AND table_name = :t ORDER BY ordinal_position"
            ),
            {"s": schema, "t": tname},
        )
    ).all()
    if not cols_rows:
        raise NoSuchTable(table)
    types = {c: t for c, t in cols_rows}
    if "shop_id" not in types:
        shop_ids = []  # a table without shop_id has no shop scope to apply
    t = sa.table(tname, *[sa.column(c) for c in types], schema=schema)

    def col(name: str) -> Any:
        if name not in types:
            raise ValueError(f"unknown column {name!r} in {table}")
        c = t.c[name]
        return sa.cast(c, sa.Text) if types[name] in _JSONISH else c

    def scoped(stmt: Any) -> Any:
        if shop_ids and "shop_id" in types:
            stmt = stmt.where(sa.cast(t.c.shop_id, sa.Text).in_(shop_ids))
        if where:
            stmt = stmt.where(sa.text(where))
        return stmt

    total = (await conn.execute(scoped(sa.select(sa.func.count()).select_from(t)))).scalar_one()

    # --- constraint metadata
    checks = " ".join(
        r[0] for r in (await conn.execute(sa.text(_CHECK_SQL), {"s": schema, "t": tname})).all()
    )
    enum_types = {
        r[0]
        for r in (
            await conn.execute(
                sa.text(
                    "SELECT column_name FROM information_schema.columns WHERE table_schema = :s "
                    "AND table_name = :t AND data_type = 'USER-DEFINED'"
                ),
                {"s": schema, "t": tname},
            )
        ).all()
    }

    # --- columns
    columns: list[dict[str, Any]] = []
    for name, dtype in types.items():
        c = col(name)
        aggs = [sa.func.count(c), sa.func.count(sa.distinct(c))]
        ranged = dtype in _NUMERIC or dtype in _DATES
        if ranged:
            aggs += [sa.func.min(c), sa.func.max(c)]
        row = (await conn.execute(scoped(sa.select(*aggs).select_from(t)))).one()
        nonnull, distinct = int(row[0]), int(row[1])
        info: dict[str, Any] = {
            "name": name,
            "type": dtype,
            "nulls": total - nonnull,
            "null_rate": ((total - nonnull) / total) if total else 0.0,
            "distinct": distinct,
            "min": str(row[2]) if ranged and row[2] is not None else None,
            "max": str(row[3]) if ranged and row[3] is not None else None,
            "declared_enum": name in enum_types
            or bool(re.search(rf"\b{re.escape(name)}\b", checks)),
            "values": [],
            "hashed": False,
        }
        id_like = dtype == "uuid" or bool(_HASHED_NAME.search(name))
        if dtype in _NUMERIC or dtype in _DATES or dtype == "boolean":
            id_like = False
        info["hashed"] = id_like
        if 0 < distinct <= ENUM_MAX_DISTINCT:
            grp_stmt = (
                scoped(sa.select(c, sa.func.count()).select_from(t))
                .where(c.isnot(None))
                .group_by(c)
                .order_by(sa.func.count().desc())
            )
            if row_limit is not None:
                grp_stmt = grp_stmt.limit(ENUM_MAX_DISTINCT)
            grp = (await conn.execute(grp_stmt)).all()
            info["values"] = [
                {"value": hash_value(v) if id_like else str(v), "count": int(n)} for v, n in grp
            ]
        elif distinct > ENUM_MAX_DISTINCT and dtype not in _NUMERIC | _DATES:
            info["hashed"] = id_like  # high-cardinality: no values listed
        columns.append(info)

    # --- duplicates
    declared: dict[tuple[str, ...], str] = {}
    for ctype, _cn, cols in (
        await conn.execute(sa.text(_KEYS_SQL), {"s": schema, "t": tname})
    ).all():
        declared[tuple(cols)] = ctype
    for _iname, cols in (
        await conn.execute(sa.text(_UNIQUE_INDEX_SQL), {"s": schema, "t": tname})
    ).all():
        declared.setdefault(tuple(cols), "UNIQUE INDEX")
    wanted: dict[tuple[str, ...], str] = dict(declared)
    for k in keys or []:
        wanted.setdefault(tuple(k), "--keys")
    for k in (assumed or {}).get(tname, []):
        if all(x in types for x in k):
            wanted.setdefault(tuple(k), "assumed by code (ON CONFLICT)")
    key_rows: list[dict[str, Any]] = []
    for cols, kind in wanted.items():
        kc = [col(x) for x in cols]
        grouped = (
            scoped(sa.select(*kc, sa.func.count().label("n")).select_from(t))
            .where(*[x.isnot(None) for x in kc])
            .group_by(*kc)
            .having(sa.func.count() > 1)
            .subquery()
        )
        groups, extra = (
            await conn.execute(
                sa.select(sa.func.count(), sa.func.coalesce(sa.func.sum(grouped.c.n - 1), 0))
            )
        ).one()
        key_rows.append(
            {
                "columns": cols,
                "kind": kind,
                "enforced": cols in declared,
                "duplicate_groups": int(groups),
                "extra_rows": int(extra),
            }
        )

    # --- days
    dcol = day_col or next((n for n, d in types.items() if d in _DATES), None)
    per_day: list[tuple[date, int]] = []
    if dcol:
        dc = sa.cast(col(dcol), sa.Date)
        day_stmt = (
            scoped(sa.select(dc, sa.func.count()).select_from(t)).where(dc.isnot(None)).group_by(dc)
        )
        if row_limit is None:
            day_stmt = day_stmt.order_by(dc)
        else:  # the newest `row_limit` days, put back in date order below
            day_stmt = day_stmt.order_by(dc.desc()).limit(row_limit)
        per_day = sorted((d, int(n)) for d, n in (await conn.execute(day_stmt)).all())
    median = statistics.median([n for _, n in per_day]) if per_day else 0
    partial = [
        {"day": str(d), "rows": n} for d, n in per_day if median and n < partial_ratio * median
    ]
    gaps: list[dict[str, str]] = []
    if per_day:
        have = {d for d, _ in per_day}
        d = per_day[0][0]
        while d <= per_day[-1][0]:
            if d not in have:
                gaps.append({"day": str(d)})
            d += timedelta(days=1)
    return {
        "table": table,
        "rows": int(total),
        "where": where,
        "shop_hashes": [hash_value(x) for x in shop_ids],
        "columns": columns,
        "keys": key_rows,
        "day_column": dcol,
        "days": len(per_day),
        "median_rows_per_day": median,
        "partial_ratio": partial_ratio,
        "partial_days": partial,
        "gaps": gaps,
    }


def render(rep: dict[str, Any]) -> str:
    out = [
        f"# shape probe: {rep['table']}  ({datetime.now().astimezone():%Y-%m-%d %H:%M %Z})",
        "<!-- LOCAL ONLY: ids/names/text are sha256[:10]; never commit -->",
        f"rows: {rep['rows']}" + (f"  where: {rep['where']}" if rep["where"] else ""),
        f"shops (hash): {', '.join(rep['shop_hashes'])}" if rep["shop_hashes"] else "shop: all",
        "",
        "## columns",
        "| column | type | null rate | distinct | min | max | note |",
        "|---|---|---|---|---|---|---|",
    ]
    for c in rep["columns"]:
        note = ", ".join(
            x
            for x in (
                "hashed" if c["hashed"] else "",
                "declared enum" if c["declared_enum"] else "",
            )
            if x
        )
        out.append(
            f"| {c['name']} | {c['type']} | {c['null_rate']:.1%} | {c['distinct']} | "
            f"{c['min'] or ''} | {c['max'] or ''} | {note} |"
        )
    out += ["", f"## enum-like values (<= {ENUM_MAX_DISTINCT} distinct)"]
    for c in rep["columns"]:
        if c["values"]:
            vals = ", ".join(f"{v['value']}={v['count']}" for v in c["values"])
            out.append(f"- {c['name']}: {vals}")
    out += ["", "## duplicates on keys"]
    for k in rep["keys"]:
        flag = "" if k["enforced"] else "  NOT ENFORCED by the database"
        warn = "  <-- DUPLICATES" if k["duplicate_groups"] else ""
        out.append(
            f"- ({', '.join(k['columns'])}) [{k['kind']}]: {k['duplicate_groups']} duplicated "
            f"group(s), {k['extra_rows']} extra row(s){flag}{warn}"
        )
    out += [
        "",
        f"## days (column {rep['day_column']}, {rep['days']} days, median "
        f"{rep['median_rows_per_day']} rows/day, partial = < {rep['partial_ratio']} x median)",
        "partial days: "
        + (", ".join(f"{d['day']} ({d['rows']})" for d in rep["partial_days"]) or "none"),
        "gaps: " + (", ".join(d["day"] for d in rep["gaps"]) or "none"),
    ]
    return "\n".join(out) + "\n"


def summary(rep: dict[str, Any]) -> str:
    dups = sum(1 for k in rep["keys"] if k["duplicate_groups"])
    return (
        f"SHAPE_PROBE table={rep['table']} rows={rep['rows']} keys={len(rep['keys'])} "
        f"keys_with_duplicates={dups} partial_days={len(rep['partial_days'])} "
        f"gaps={len(rep['gaps'])}"
    )


def _inside_repo(path: Path) -> bool:
    p = path.resolve()
    return p == REPO or REPO in p.parents


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("table", help="table, optionally schema-qualified")
    ap.add_argument("--where", help="SQL predicate (owner-written, runs inside the RO transaction)")
    ap.add_argument("--keys", action="append", help="col,col key to check for duplicates")
    ap.add_argument(
        "--shop",
        action="append",
        default=[],
        help="restrict to this shop_id, repeatable (printed only as its hash); "
        "default: the sample shop + one real shop",
    )
    ap.add_argument(
        "--full",
        action="store_true",
        help="every sample and real shop and no LIMIT (the pre-EG-3 behaviour)",
    )
    ap.add_argument("--day-col")
    ap.add_argument("--partial-ratio", type=float, default=DEFAULT_PARTIAL_RATIO)
    ap.add_argument("--out", type=Path)
    ap.add_argument("--dsn-file", type=Path, default=dryrun.DEFAULT_DSN_FILE)
    ap.add_argument("--limit-seconds", type=float, default=dryrun.DEFAULT_LIMIT_SECONDS)
    return ap.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    a = parse_args(argv)
    try:
        explicit = [uuid.UUID(x) for x in a.shop]
        dsn = dryrun.read_dsn(a.dsn_file)
    except (ValueError, OSError) as exc:
        print(f"usage error: {type(exc).__name__}", file=sys.stderr)
        return 2
    stamp = datetime.now().strftime("%Y%m%dT%H%M%S")
    out = a.out or default_out_dir() / f"shape-{a.table.replace('.', '_')}-{stamp}.md"
    if _inside_repo(out):
        print("usage error: --out is inside the repo; keep probe output local", file=sys.stderr)
        return 2
    keys = [tuple(k.strip() for k in g.split(",") if k.strip()) for g in a.keys or []]

    counter = ro_scope.RowCounter()
    mode = "full" if a.full and not explicit else ("explicit" if explicit else "default")
    resolved: list[uuid.UUID] = []

    async def go() -> dict[str, Any]:
        async with open_ro(dsn, limit_seconds=a.limit_seconds, counter=counter) as conn:
            resolved[:], _mode = await ro_scope.resolve_shops(conn, explicit, full=a.full)
            if not resolved and not a.full:  # fail closed: never fall back to an unscoped read
                raise NoShops
            return await probe(
                conn,
                a.table,
                where=a.where,
                keys=keys,
                shops=None if a.full and not explicit else resolved,
                row_limit=ro_scope.row_limit(full=a.full),
                day_col=a.day_col,
                partial_ratio=a.partial_ratio,
                assumed=scan_assumed_keys(),
            )

    try:
        rep = asyncio.run(go())
    except NoSuchTable:
        print("usage error: no such table", file=sys.stderr)
        return 2
    except NoShops:
        print(
            "error: no shop resolved (no sample or real shop found); nothing was read. "
            "Pass --shop ID or --full.",
            file=sys.stderr,
        )
        return 2
    except Exception as exc:  # the message can carry values or the DSN: type and SQLSTATE only
        state = sqlstate(exc)
        why = "write attempted" if state == dryrun.SQLSTATE_READ_ONLY else f"sqlstate={state}"
        print(f"error {type(exc).__name__} {why}", file=sys.stderr)
        return 1
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(render(rep))
    print(f"report: {out}")
    if a.full:
        print(ro_scope.full_read_line())
    print(summary(rep))
    print(ro_scope.scope_line(len(rep["shop_hashes"]) or len(resolved), counter.rows, mode))
    return 0


if __name__ == "__main__":
    sys.exit(main())
