#!/usr/bin/env python3
"""One read-only snapshot of prod database usage, appended as one JSON line (EG-1).

    fasttrack/bin/db_usage_snapshot.py [--out FILE] [--dsn-file PATH]

Run it hourly (cron/launchd) to attribute egress and memory by caller: connections by
(usename, application_name, state), pg_stat_database counters, and the top 20
pg_stat_statements by rows. The RO DSN (default ~/.juli-prod-ro.dsn) is never printed; the
session is READ ONLY with statement_timeout 15s and application_name "ro:db_usage_snapshot".
--out defaults to <git common dir>/fasttrack-state/db-usage.jsonl. On a connection or query
failure it prints one error line (exception type and SQLSTATE only) and exits 0, so a cron
run never alarms. Query text is cut to 120 chars with uuids and long digit runs as <id>.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import re
import subprocess
import sys
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

DEFAULT_DSN_FILE = Path.home() / ".juli-prod-ro.dsn"
APPLICATION_NAME = "ro:db_usage_snapshot"
STATEMENT_TIMEOUT_MS = 15_000
QUERY_CHARS = 120

ACTIVITY_SQL = (
    "SELECT usename, application_name, state, count(*) AS n FROM pg_stat_activity "
    "WHERE datname = current_database() GROUP BY 1, 2, 3 ORDER BY 4 DESC"
)
DATABASE_SQL = (
    "SELECT tup_returned, tup_fetched, temp_bytes, temp_files, blks_read FROM pg_stat_database "
    "WHERE datname = current_database()"
)
STARTED_SQL = "SELECT pg_postmaster_start_time() AS started"
STATEMENTS_SQL = (
    "SELECT s.queryid, r.rolname, s.calls, s.rows, s.total_exec_time, s.temp_blks_written, "
    "left(s.query, 400) AS query FROM extensions.pg_stat_statements s "
    "LEFT JOIN pg_roles r ON r.oid = s.userid ORDER BY s.rows DESC LIMIT 20"
)

Fetch = Callable[[str], Awaitable[list[dict[str, Any]]]]

_ID_RE = re.compile(
    r"[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}|\d{6,}"
)


def clean_query(text: Any) -> str | None:
    """First 120 chars of a statement, ids masked; None when the role cannot see it."""
    if not isinstance(text, str) or text.startswith("<insufficient"):
        return None
    return _ID_RE.sub("<id>", " ".join(text.split()))[:QUERY_CHARS]


def _num(value: Any) -> Any:
    return float(value) if hasattr(value, "as_tuple") else value  # Decimal -> float


def shape_activity(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [
        {
            "usename": r["usename"],
            "application_name": r["application_name"] or "",
            "state": r["state"],
            "n": int(r["n"]),
        }
        for r in rows
    ]


def shape_database(rows: list[dict[str, Any]]) -> dict[str, Any]:
    keys = ("tup_returned", "tup_fetched", "temp_bytes", "temp_files", "blks_read")
    return {k: _num(rows[0][k]) for k in keys} if rows else {}


def shape_statements(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [
        {
            "queryid": None if r["queryid"] is None else str(r["queryid"]),
            "rolname": r["rolname"],
            "calls": int(r["calls"]),
            "rows": int(r["rows"]),
            "total_exec_time": round(float(r["total_exec_time"]), 1),
            "temp_blks_written": int(r["temp_blks_written"]),
            "query": clean_query(r.get("query")),
        }
        for r in rows[:20]
    ]


def _failure(exc: BaseException) -> str:
    return f"{type(exc).__name__} sqlstate={getattr(exc, 'sqlstate', None)}"


async def collect(fetch: Fetch, now: datetime) -> dict[str, Any]:
    """Build the snapshot record; pg_stat_statements trouble is recorded, not fatal."""
    started = (await fetch(STARTED_SQL))[0]["started"]
    record: dict[str, Any] = {
        "ts": now.isoformat(),
        "postmaster_start": started.isoformat() if hasattr(started, "isoformat") else started,
        "activity": shape_activity(await fetch(ACTIVITY_SQL)),
        "database": shape_database(await fetch(DATABASE_SQL)),
    }
    try:
        record["statements"] = shape_statements(await fetch(STATEMENTS_SQL))
    except Exception as exc:  # extension missing or no privilege
        record["statements"] = []
        record["statements_error"] = _failure(exc)
    return record


def default_out() -> Path:
    common = subprocess.run(
        ["git", "rev-parse", "--git-common-dir"], capture_output=True, text=True, check=True
    ).stdout.strip()
    return Path(common).resolve() / "fasttrack-state" / "db-usage.jsonl"


def read_dsn(path: Path) -> str:
    dsn = path.read_text().strip()
    if not dsn.startswith(("postgresql://", "postgres://")):
        raise ValueError(f"{path} does not hold a postgresql:// DSN")
    return dsn.split("?")[0]


async def snapshot(dsn: str) -> dict[str, Any]:
    import asyncpg

    conn = await asyncpg.connect(
        dsn,
        ssl="require",
        statement_cache_size=0,
        timeout=15,
        server_settings={
            "application_name": APPLICATION_NAME,
            "default_transaction_read_only": "on",
            "statement_timeout": str(STATEMENT_TIMEOUT_MS),
        },
    )
    try:
        # Supavisor overwrites the startup application_name; a SET after connect sticks.
        await conn.execute(f"SET application_name = '{APPLICATION_NAME}'")

        async def fetch(sql: str) -> list[dict[str, Any]]:
            return [dict(r) for r in await conn.fetch(sql)]

        return await collect(fetch, datetime.now(UTC))
    finally:
        await conn.close()


def append_line(out: Path, record: dict[str, Any]) -> None:
    out.parent.mkdir(parents=True, exist_ok=True)
    with out.open("a") as fh:
        fh.write(json.dumps(record, sort_keys=True, default=str) + "\n")


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--out", type=Path, default=None)
    ap.add_argument("--dsn-file", type=Path, default=DEFAULT_DSN_FILE)
    args = ap.parse_args(argv)
    try:
        out = args.out or default_out()
        record = asyncio.run(snapshot(read_dsn(args.dsn_file)))
    except Exception as exc:  # the message can carry the DSN: type and SQLSTATE only
        print(f"db_usage_snapshot: error {_failure(exc)}", file=sys.stderr)
        return 0
    append_line(out, record)
    print(f"db_usage_snapshot: 1 line -> {out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
