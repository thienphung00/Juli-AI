#!/usr/bin/env python3
"""Read-only prod dry run of a data job's read path (W49 A4, G2).

    fasttrack/bin/dryrun_job.py <job> [--shop ID] [--limit-seconds N] [--dsn-file PATH]

Runs the job's READ path (the shop enumeration it would work through) against the database
in ``~/.juli-prod-ro.dsn`` (owner-approved for dry runs, decision #139) and prints how many
shops / rows it would touch and the wall time. It never writes:

- one transaction, ``SET TRANSACTION READ ONLY`` as its first statement, and
  ``default_transaction_read_only`` on for the connection (a COMMIT inside the read path
  cannot open a writable transaction);
- ``statement_timeout`` = the limit, plus an overall ``asyncio`` timeout of the same length;
- always rolled back;
- ``SET LOCAL ROLE juli_app`` is tried inside a savepoint, so RLS is what the worker sees.
  When the DSN's role may not switch, it runs as the DSN role and says so (A3 covers RLS).
  A read-only role usually may not EXECUTE the SECURITY DEFINER ``enumerate_*`` functions the
  jobs list shops with; then each such call is INLINED from the function's own stored body
  (``pg_proc.prosrc``, LANGUAGE sql only), so the predicate is prod's, not a copy.

Exit 0: > 0 rows. Exit 1: 0 rows, the limit was hit, or a write was attempted (SQLSTATE
25006). Exit 2: usage / connection / other error. Output goes to stdout only. The DSN is
never printed; shop ids are printed only when ``--shop`` names one (local notes, never commits).
"""

from __future__ import annotations

import argparse
import asyncio
import os
import re
import sys
import time
import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

REPO = Path(__file__).resolve().parents[2]
for _p in (REPO / "backend" / "src", REPO):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

DEFAULT_DSN_FILE = Path.home() / ".juli-prod-ro.dsn"
DEFAULT_LIMIT_SECONDS = 60
APP_ROLE = "juli_app"
SQLSTATE_READ_ONLY = "25006"  # read_only_sql_transaction
SQLSTATE_TIMEOUT = "57014"  # query_canceled (statement_timeout)

ReadPath = Callable[[Any], Awaitable[list[uuid.UUID]]]

_NOT_EXECUTABLE_SQL = """
SELECT p.proname, p.prosrc, p.proargnames, p.proargmodes::text[],
       ARRAY(SELECT format_type(t, NULL) FROM unnest(p.proargtypes) AS t)
  FROM pg_proc AS p
  JOIN pg_namespace AS n ON n.oid = p.pronamespace
  JOIN pg_language AS l ON l.oid = p.prolang
 WHERE n.nspname = 'public' AND l.lanname = 'sql' AND p.prosecdef
   AND NOT has_function_privilege(p.oid, 'EXECUTE')
"""


@dataclass(frozen=True)
class InlineFn:
    """A SECURITY DEFINER SQL function the role may not call, rewritten as a subquery."""

    name: str
    body: str
    in_names: tuple[str, ...]
    in_types: tuple[str, ...]
    out_names: tuple[str, ...]

    def subquery(self, call_args: list[str]) -> str | None:
        if len(call_args) != len(self.in_names) or re.search(r"\$\d", self.body):
            return None
        params = (
            ", ".join(
                f"CAST({arg} AS {typ}) AS {name}"
                for arg, typ, name in zip(call_args, self.in_types, self.in_names, strict=True)
            )
            or "1 AS _no_args"
        )
        cols = f"({', '.join(self.out_names)})" if self.out_names else ""
        return (
            f"(SELECT q.* FROM (SELECT {params}) AS _args, "
            f"LATERAL ({self.body.strip().rstrip(';')}) AS q) AS {self.name}{cols}"
        )


def parse_inline_fns(rows: list[Any]) -> dict[str, InlineFn]:
    found: dict[str, InlineFn] = {}
    for name, body, arg_names, modes, in_types in rows:
        names = list(arg_names or [])
        modes = list(modes or ["i"] * len(names))
        ins = tuple(n for n, m in zip(names, modes, strict=False) if m in ("i", "b"))
        outs = tuple(n for n, m in zip(names, modes, strict=False) if m in ("o", "t"))
        if len(ins) != len(in_types or []):
            continue  # unnamed IN arguments: cannot be inlined by name
        found[name] = InlineFn(name, body, ins, tuple(in_types or []), outs)
    return found


def _split_args(raw: str) -> list[str]:
    out, depth, cur = [], 0, ""
    for ch in raw:
        if ch == "," and depth == 0:
            out.append(cur.strip())
            cur = ""
            continue
        depth += ch in "([" and 1 or (ch in ")]" and -1 or 0)
        cur += ch
    return [a for a in [*out, cur.strip()] if a]


def inline_calls(statement: str, fns: dict[str, InlineFn]) -> tuple[str, list[str]]:
    """Replace `public.<fn>(args)` calls the role may not EXECUTE; returns the names inlined."""
    used: list[str] = []

    def _sub(match: re.Match[str]) -> str:
        fn = fns.get(match.group(1))
        replaced = fn.subquery(_split_args(match.group(2))) if fn else None
        if replaced is None:
            return match.group(0)
        used.append(fn.name)
        return replaced

    return re.sub(r"public\.(\w+)\(([^()]*(?:\([^()]*\)[^()]*)*)\)", _sub, statement), used


# --------------------------------------------------------------------------------------
# Read paths: the enumeration each job works through (the step #2367 got wrong)
# --------------------------------------------------------------------------------------
async def _pollable(session: Any) -> list[uuid.UUID]:
    from juli_backend.workers.services.polling.ingestion import enumerate_pollable_shops

    return [shop.shop_id for shop in await enumerate_pollable_shops(session)]


async def _history(session: Any) -> list[uuid.UUID]:
    from juli_backend.workers.tasks.card_events_backfill import enumerate_backfill_shops

    return [shop.shop_id for shop in await enumerate_backfill_shops(session)]


async def _shopee(session: Any) -> list[uuid.UUID]:
    from juli_backend.services.ops.overview import list_shops

    return [s.shop_id for s in await list_shops(session) if s.platform == "shopee"]


JOBS: dict[str, ReadPath] = {
    "juli_backend.shop_poll_fanout": _pollable,
    "juli_backend.shop_history_extend": _pollable,
    "juli_backend.tiktok_canonical_reconcile": _pollable,
    "juli_backend.tiktok_layer4_rebuild": _pollable,
    "juli_backend.product_history_fanout": _pollable,
    "juli_backend.content_runs_poll": _pollable,
    "juli_backend.card_events_backfill_fanout": _history,
    "juli_backend.shopee_reco_refresh": _shopee,
    "juli_backend.shopee_daily_cards": _shopee,
    "juli_backend.card_change_verification": _shopee,
    "juli_backend.stock_alert_daily": _shopee,
}


def resolve_job(name: str) -> str | None:
    """Accept the task name or its short form (``shop_history_extend``)."""
    if name in JOBS:
        return name
    full = f"juli_backend.{name}"
    return full if full in JOBS else None


# --------------------------------------------------------------------------------------
# The read-only run
# --------------------------------------------------------------------------------------
@dataclass
class Outcome:
    code: int
    shops: int = 0
    rows: int = 0
    seconds: float = 0.0
    role: str = ""
    reason: str = ""
    inlined: tuple[str, ...] = ()

    def lines(self, job: str) -> list[str]:
        out = [
            f"job: {job}",
            f"role: {self.role or 'unknown'}"
            + ("" if self.role == APP_ROLE else " (not juli_app: RLS not applied; A3 covers RLS)"),
            "inlined_enumerations: " + (", ".join(self.inlined) or "none"),
            f"shops: {self.shops}",
            f"rows: {self.rows}",
            f"wall_seconds: {self.seconds:.2f}",
            "writes: none (read-only transaction, rolled back)",
        ]
        out.append(
            f"result: {'OK' if self.code == 0 else 'FAIL'}"
            + (f" - {self.reason}" if self.reason else "")
        )
        return out


def _sqlstate(exc: BaseException) -> str | None:
    seen: BaseException | None = exc
    while seen is not None:
        for attr in ("sqlstate", "pgcode"):
            value = getattr(seen, attr, None)
            if value:
                return str(value)
        seen = getattr(seen, "orig", None) or seen.__cause__
    return None


async def run(
    url: str,
    read_path: ReadPath,
    *,
    shop: uuid.UUID | None = None,
    limit_seconds: float = DEFAULT_LIMIT_SECONDS,
) -> Outcome:
    from sqlalchemy import event, text
    from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine
    from sqlalchemy.pool import NullPool

    from juli_backend.core.config.runtime import async_database_url

    engine = create_async_engine(async_database_url(url), poolclass=NullPool)
    started = time.monotonic()
    out = Outcome(code=2)
    fns: dict[str, InlineFn] = {}
    inlined: list[str] = []

    @event.listens_for(engine.sync_engine, "before_cursor_execute", retval=True)
    def _inline(_conn, _cursor, statement, parameters, _context, _many):
        if not fns:
            return statement, parameters
        statement, used = inline_calls(statement, fns)
        inlined.extend(u for u in used if u not in inlined)
        return statement, parameters

    try:
        async with engine.connect() as conn:
            await conn.execute(text("SET TRANSACTION READ ONLY"))
            await conn.execute(
                text("SELECT set_config('default_transaction_read_only', 'on', false)")
            )
            await conn.execute(
                text("SELECT set_config('statement_timeout', :ms, true)"),
                {"ms": str(int(limit_seconds * 1000))},
            )
            savepoint = await conn.begin_nested()
            try:
                await conn.execute(text("SELECT set_config('role', :r, true)"), {"r": APP_ROLE})
                await savepoint.commit()
            except Exception:
                await savepoint.rollback()
            out.role = str((await conn.execute(text("SELECT current_user"))).scalar())
            fns.update(
                parse_inline_fns(list((await conn.execute(text(_NOT_EXECUTABLE_SQL))).all()))
            )
            session = AsyncSession(bind=conn)
            try:
                found = await asyncio.wait_for(read_path(session), timeout=limit_seconds)
            finally:
                await session.close()
                await conn.rollback()
        ids = set(found)
        if shop is not None:
            ids &= {shop}
        out.shops = out.rows = len(ids)
        out.code, out.reason = (0, "") if ids else (1, "0 rows: the job would touch nothing")
    except TimeoutError:
        out.code, out.reason = 1, f"limit {limit_seconds:g}s reached"
    except Exception as exc:  # classified by SQLSTATE; the message can carry values, so no text
        state = _sqlstate(exc)
        if state == SQLSTATE_READ_ONLY:
            out.code, out.reason = 1, "write attempted inside the read-only transaction"
        elif state == SQLSTATE_TIMEOUT:
            out.code, out.reason = 1, f"limit {limit_seconds:g}s reached (statement_timeout)"
        else:
            out.code, out.reason = 2, f"error {type(exc).__name__} sqlstate={state}"
    finally:
        out.inlined = tuple(inlined)
        out.seconds = time.monotonic() - started
        await engine.dispose()
    return out


def read_dsn(path: Path) -> str:
    dsn = path.read_text().strip()
    if not dsn.startswith(("postgresql://", "postgres://")):
        raise ValueError(f"{path} does not hold a postgresql:// DSN")
    return dsn.replace("postgres://", "postgresql://", 1)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("job", help="task name, e.g. shop_history_extend; 'list' prints the jobs")
    parser.add_argument("--shop", help="count only this shop id")
    parser.add_argument("--limit-seconds", type=float, default=DEFAULT_LIMIT_SECONDS)
    parser.add_argument("--dsn-file", type=Path, default=DEFAULT_DSN_FILE)
    args = parser.parse_args(argv)
    if args.job == "list":
        print("\n".join(sorted(JOBS)))
        return 0
    job = resolve_job(args.job)
    if job is None:
        print(f"unknown job {args.job!r}; known: {', '.join(sorted(JOBS))}", file=sys.stderr)
        return 2
    try:
        shop = uuid.UUID(args.shop) if args.shop else None
        dsn = read_dsn(args.dsn_file)
    except (ValueError, OSError) as exc:
        print(f"usage error: {type(exc).__name__}: {exc}", file=sys.stderr)
        return 2
    # Importing a worker task module runs the worker boot checks; placeholders, never used.
    os.environ.setdefault("SUPABASE_JWT_SECRET", "dryrun-unused")
    os.environ.setdefault("SUPABASE_URL", "https://dryrun.invalid")
    outcome = asyncio.run(run(dsn, JOBS[job], shop=shop, limit_seconds=args.limit_seconds))
    print("\n".join(outcome.lines(job)))
    return outcome.code


if __name__ == "__main__":
    sys.exit(main())
