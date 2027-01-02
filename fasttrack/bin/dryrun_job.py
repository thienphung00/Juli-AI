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

Exit 0: > 0 rows, or the job is in ``NOT_DRY_RUNNABLE`` (its reason is printed). Exit 1: 0
rows, the limit was hit, a write was attempted (SQLSTATE 25006), or any other error (only its
type and SQLSTATE are printed: no traceback, no message, never the DSN). Exit 2: usage (unknown
job, unreadable DSN file, bad --shop). Output goes to stdout only. The DSN is never printed,
and no shop id is printed (only counts).
"""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import contextvars
import importlib.util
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

_spec = importlib.util.spec_from_file_location(
    "ro_scope", Path(__file__).resolve().parent / "ro_scope.py"
)
assert _spec and _spec.loader
ro_scope = importlib.util.module_from_spec(_spec)
sys.modules.setdefault("ro_scope", ro_scope)
_spec.loader.exec_module(ro_scope)

#: the shops this run reads (EG-3); None = unrestricted (--full). Set by run().
SCOPE: contextvars.ContextVar[frozenset[uuid.UUID] | None] = contextvars.ContextVar(
    "dryrun_scope", default=None
)
#: extra lines a read path reports (counts only, never an id; t6a); cleared by run().
NOTES: list[str] = []

DEFAULT_DSN_FILE = Path.home() / ".juli-prod-ro.dsn"
APPLICATION_NAME = "ro:dryrun_job"  # pg_stat_activity label (EG-1)
DEFAULT_LIMIT_SECONDS = 60
APP_ROLE = "juli_app"
#: right after SET TRANSACTION READ ONLY: a killed run must not leave its prod session open (W50:
#: sessions stayed `idle in transaction` for > 1 h). The server drops an idle-in-transaction
#: session after 120 s and probes a silent client every 30 s (server-side TCP keepalives).
RO_SESSION_SETTINGS = (
    "SET idle_in_transaction_session_timeout = '120s'",
    "SET tcp_keepalives_idle = 30",
    "SET tcp_keepalives_interval = 10",
    "SET tcp_keepalives_count = 3",
)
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
def scoped_shops(shops: list[Any]) -> list[Any]:
    allowed = SCOPE.get()
    return shops if allowed is None else [s for s in shops if s.shop_id in allowed]


def scoped(ids: list[uuid.UUID]) -> list[uuid.UUID]:
    """Keep only the run's shops (EG-3): the per-shop loops of the read paths then read just
    those shops. No restriction when the scope is unset (--full)."""
    allowed = SCOPE.get()
    return ids if allowed is None else [i for i in ids if i in allowed]


async def _pollable(session: Any) -> list[uuid.UUID]:
    from juli_backend.workers.services.polling.ingestion import enumerate_pollable_shops

    return scoped([shop.shop_id for shop in await enumerate_pollable_shops(session)])


async def _history(session: Any) -> list[uuid.UUID]:
    from juli_backend.workers.tasks.card_events_backfill import enumerate_backfill_shops

    return scoped([shop.shop_id for shop in await enumerate_backfill_shops(session)])


async def _shopee(session: Any) -> list[uuid.UUID]:
    return scoped(
        [s.shop_id for s in await ro_scope.list_shop_refs(session) if s.platform == "shopee"]
    )


async def _tiktok_listed(session: Any) -> list[uuid.UUID]:
    """TikTok shops as the TikTok card lifecycle lists them (services/tiktok_cards/fleet.py)."""
    return [s.shop_id for s in await ro_scope.list_shop_refs(session) if s.platform == "tiktok"]


async def _tiktok_ads_targets(session: Any) -> list[uuid.UUID]:
    """The shops the TikTok ads daily job walks (services/ingest/tiktok_ads.tiktok_shop_ids)."""
    from juli_backend.services.ingest.tiktok_ads import tiktok_shop_ids

    @contextlib.asynccontextmanager
    async def _same_session() -> Any:
        yield session

    return await tiktok_shop_ids(_same_session)


def connector_stmt(limit: int | None, shops: Any = None) -> Any:
    """The Connector token select; LIMITed unless the run is --full. With `shops` the filter is
    in the SQL (bound ids), so the default reads only the chosen shops' rows (EG-3 F1)."""
    from sqlalchemy import select

    from juli_backend.models.shopee_connector import ShopeeConnectorTokenState

    stmt = select(ShopeeConnectorTokenState.shop_id).distinct()
    if shops is not None:
        stmt = stmt.where(ShopeeConnectorTokenState.shop_id.in_(sorted(shops, key=str)))
    return stmt if limit is None else stmt.limit(limit)


async def _connector_shops(session: Any) -> list[uuid.UUID]:
    """Shopee shops with a Connector token (the freshness alert's read path)."""
    allowed = SCOPE.get()
    stmt = connector_stmt(ro_scope.row_limit(full=allowed is None), allowed)
    rows = await session.execute(stmt)
    return scoped(list(rows.scalars()))


async def _active_runs(session: Any) -> list[uuid.UUID]:
    """The reaper's three enumerations (stale runs, expired approvals, expired externals)."""
    from juli_backend.workers.tasks import reaper

    status = reaper.WorkflowRunStatus

    statuses = tuple(
        s.value
        for s in (
            status.QUEUED,
            status.RUNNING,
            status.WAITING_APPROVAL,
            status.WAITING_EXTERNAL,
        )
    )
    return [shop_id for _run, shop_id in await reaper._enumerate_active_runs(session, statuses)]


async def _measurable(session: Any) -> list[uuid.UUID]:
    from juli_backend.workers.impact_reader import queries

    return [e.shop_id for e in await queries.load_measurable_executions(session)]


async def _expiring(session: Any) -> list[uuid.UUID]:
    """The beat's own cycle; its refresh seam records the shop and refreshes nothing."""
    from sqlalchemy import text

    from juli_backend.workers.tasks import credential_refresh_beat

    seen: list[uuid.UUID] = []

    async def _record(scoped: Any, *_a: Any, **_k: Any) -> Any:
        shop = await scoped.scalar(text("SELECT current_setting('app.current_shop_id', true)"))
        seen.append(uuid.UUID(str(shop)))
        raise RuntimeError("dry run: no refresh")

    await credential_refresh_beat.run_credential_refresh_cycle(
        session, auth=None, refresh_fn=_record
    )
    return seen


async def _kpi_contracts(session: Any) -> list[uuid.UUID]:
    from juli_backend.services import shopee_kpi_daily

    return await shopee_kpi_daily.contract_shop_ids(session)


async def _sample_shop(session: Any) -> list[uuid.UUID]:
    """The sample shop reload (batch 8 tb6): one entry per generated row tonight's run would
    replace (0 when the window already ends yesterday GMT+7, or when the run's own find rules
    refuse: then the run writes nothing either)."""
    from juli_backend.services.sample_shop import loader, reload

    try:
        found = await reload.preview(session)
    except loader.SampleShopRefused:
        return []
    return [found.shop_id] * (found.generated_rows if found.stale else 0)


async def _tiktok_raw_refs(session: Any) -> list[uuid.UUID]:
    """The TikTok order-ref re-key (batch 6 B6-6b): one entry per stored raw-keyed order of each
    pollable shop (read under the shop's scope; no key needed: before the hashing writer ships
    no hashed row exists, after it ``rows`` counts what is still raw)."""
    from juli_backend.database.tenant_context import with_shop_scope
    from juli_backend.services.ingest.tiktok_order_ref_rekey import plan_shop

    out: list[uuid.UUID] = []
    for shop_id in await _pollable(session):
        async with with_shop_scope(session, shop_id):
            out.extend([shop_id] * len((await plan_shop(session, shop_id)).raw))
    return out


async def _bottleneck_end_days(session: Any) -> list[uuid.UUID]:
    """The bottleneck_signals deploy backfill (ETL-B4): one entry per (window, end day) each
    active shop's run would write (read under the shop's scope; 0 once every stored end day holds
    rows of the current engine version). Before migration 172 is live there is no table: the
    read path answers nothing, as the task does not run before the deploy that creates it."""
    from sqlalchemy import text

    from datetime import UTC, datetime, timedelta

    from juli_backend.database.tenant_context import with_shop_scope
    from juli_backend.jobs import bottleneck_signals, shop_chain

    if not await session.scalar(
        text("SELECT to_regclass('public.bottleneck_signals') IS NOT NULL")
    ):
        return []
    # the same "yesterday VN" the task computes (workers/tasks/bottleneck_signals_backfill.py)
    yesterday = shop_chain.vn_today(datetime.now(UTC)) - timedelta(days=1)
    out: list[uuid.UUID] = []
    for shop_id, _platform in await shop_chain.chain_shops(session):
        async with with_shop_scope(session, shop_id):
            pending = await bottleneck_signals.pending_end_days(
                session, shop_id, yesterday=yesterday
            )
            out.extend([shop_id] * len(pending))
    return out


async def _rederive_rows(session: Any) -> list[uuid.UUID]:
    """The item KPI re-derive (batch 1215 R0.B4): one entry per stored ``item_performance`` row
    a run would fill from its ``extra`` alias names (read under each Shopee shop's scope)."""
    from juli_backend.database.tenant_context import with_shop_scope
    from juli_backend.workers.tasks.ingest_rederive import plan_shop

    out: list[uuid.UUID] = []
    for shop_id in await _shopee(session):
        async with with_shop_scope(session, shop_id):
            out.extend([shop_id] * await plan_shop(session, shop_id))
    return out


async def _sale_calendar_days(session: Any) -> list[uuid.UUID]:
    """The sale-calendar check (batch 1215 R1-S1): the calendar read once, then one entry per
    stored day each shop's spike check reads (under the shop's scope). The seed step writes as
    juli_ops and is not part of the read path. Before migration 157 is live there is no table:
    the base rules answer, as the reader does before its first read."""
    from datetime import date

    from sqlalchemy import text

    from juli_backend.database.tenant_context import with_shop_scope
    from juli_backend.facts import calendar
    from juli_backend.services import sale_calendar_check

    if await session.scalar(text("SELECT to_regclass('public.sale_calendar') IS NOT NULL")):
        await calendar.load(session)
    first, last = sale_calendar_check.window(date.today())
    out: list[uuid.UUID] = []
    for shop in scoped_shops(await ro_scope.list_shop_refs(session)):
        async with with_shop_scope(session, shop.shop_id):
            days = await sale_calendar_check.stored_gmv(
                session, shop.shop_id, first=first, last=last
            )
        out.extend([shop.shop_id] * len(days))
    return out


async def _chain_catchup(session: Any) -> list[uuid.UUID]:
    """The shop chain's nightly catch-up (batch 1217 ETL-R2): one entry per shop its plan
    covers (the Ops shop list: every active shop). t6a: its gold step's extra re-derive is
    counted too, one note per Shopee full catch-up shop ("rederive shop N: D days / K keys
    (names)", never the shop id or a value), whether its switch is on or off; a close-rules-only
    run has no gold step."""
    from datetime import UTC, datetime, timedelta

    from juli_backend.database import tenant_context
    from juli_backend.services.ingest import extra_rederive
    from juli_backend.workers import shop_chain

    now = datetime.now(UTC)
    plan = await shop_chain.catchup_plan(session, now=now)
    shops = scoped([shop_id for shop_id, _platform, _mode in plan])
    chosen = set(shops)
    today = (now + timedelta(hours=7)).date()  # the chain's VN calendar day
    gold = [
        shop_id
        for shop_id, platform, mode in plan
        if shop_id in chosen and platform == shop_chain.SHOPEE and mode == shop_chain.MODE_CATCHUP
    ]
    for n, shop_id in enumerate(gold, start=1):
        async with tenant_context.with_shop_scope(session, shop_id):
            done = await extra_rederive.plan_detail(session, shop_id, today=today)
        # MED-2: the key names (never a value or an id), what the owner approves; reported
        # whether ``EXTRA_REDERIVE_ENABLED`` is on or off (S1, D684)
        names = ", ".join(sorted(done.key_names))
        NOTES.append(
            f"rederive shop {n}: {len(done.days)} days / {done.keys} keys"
            + (f" ({names})" if names else "")
        )
    return shops


async def _shopee_grants_live(session: Any) -> bool:
    """Before migration 159 is live there is no enumerator: the Shopee grant jobs read nothing."""
    from sqlalchemy import text

    found = await session.scalar(
        text("SELECT to_regprocedure('public.enumerate_shopee_grants()') IS NOT NULL")
    )
    return bool(found)


async def _shopee_due_grants(session: Any) -> list[uuid.UUID]:
    """The Shopee refresh beat's own cycle (SAPI-C1); its refresh seam records the shop under
    the grant's scope and refreshes nothing (no vendor call, no write)."""
    from sqlalchemy import text

    from juli_backend.workers.tasks import shopee_credential_refresh

    if not await _shopee_grants_live(session):
        return []
    seen: list[uuid.UUID] = []

    async def _record(scoped: Any, *_a: Any, **_k: Any) -> Any:
        shop = await scoped.scalar(text("SELECT current_setting('app.current_shop_id', true)"))
        seen.append(uuid.UUID(str(shop)))
        raise RuntimeError("dry run: no refresh")

    await shopee_credential_refresh.run_shopee_refresh_cycle(
        session, auth_for_app=lambda _app, _env: None, refresh_fn=_record
    )
    return seen


async def _shopee_ams_pending(session: Any) -> list[uuid.UUID]:
    """The AMS terms probe's own cycle; the probe seam records the shop and calls no vendor."""
    from juli_backend.workers.tasks import shopee_credential_refresh

    if not await _shopee_grants_live(session):
        return []
    seen: list[uuid.UUID] = []

    async def _record(_scoped: Any, shop_id: uuid.UUID, *_a: Any) -> None:
        seen.append(shop_id)
        return None

    await shopee_credential_refresh.run_ams_terms_cycle(session, probe=_record)
    return seen


async def _shopee_expiring_grants(session: Any) -> list[uuid.UUID]:
    """The grant expiry notice's own cycle with an in-memory ledger (it only logs)."""
    from juli_backend.workers.tasks import shopee_grant_expiry_notice as notice

    if not await _shopee_grants_live(session):
        return []
    found = await notice.run_expiry_notice_cycle(session, ledger=notice.InMemoryNoticeLedger())
    return [n.shop_id for n in found]


def _shopee_api_pull(job: str) -> ReadPath:
    """SAPI-R1/R2: the pull's own cycle (its SECURITY DEFINER grant list, then each shop under
    its scope); the opener seam records the shop and opens no client (no vendor call, no
    write)."""

    async def _read(session: Any) -> list[uuid.UUID]:
        from juli_backend.workers.tasks import shopee_api_pull

        if not await _shopee_grants_live(session):
            return []
        seen: list[uuid.UUID] = []

        async def _record(_scoped: Any, shop_id: uuid.UUID, *_a: Any) -> None:
            seen.append(shop_id)
            return None

        await shopee_api_pull.run_shopee_api_pull_cycle(session, job, opener=_record)
        return seen

    return _read


JOBS: dict[str, ReadPath] = {
    "juli_backend.shop_chain_catchup": _chain_catchup,
    "juli_backend.reap_abandoned_workflow_runs": _active_runs,
    "juli_backend.daily_impact_reader": _measurable,
    "juli_backend.credential_refresh_beat": _expiring,
    "juli_backend.shopee_kpi_daily": _kpi_contracts,
    "juli_backend.shop_poll_fanout": _pollable,
    "juli_backend.shop_history_extend": _pollable,
    "juli_backend.tiktok_canonical_reconcile": _pollable,
    "juli_backend.tiktok_layer4_rebuild": _pollable,
    "juli_backend.product_history_fanout": _pollable,
    "juli_backend.content_runs_poll": _pollable,
    "juli_backend.card_events_backfill_fanout": _history,
    "juli_backend.shopee_layer4_rebuild": _shopee,
    "juli_backend.shopee_reco_refresh": _shopee,
    "juli_backend.shopee_daily_cards": _shopee,
    # ETL-R5: the shops the backfill walks (domains/decisions/jobs.shopee_shops = the listing)
    "juli_backend.decisions_backfill": _shopee,
    "juli_backend.tiktok_card_lifecycle": _tiktok_listed,
    "juli_backend.tiktok_card_retry": _tiktok_listed,
    "juli_backend.card_change_verification": _shopee,
    "juli_backend.stock_alert_daily": _shopee,
    "juli_backend.connector_freshness_alert": _connector_shops,
    "juli_backend.tiktok_order_ref_rekey_backfill": _tiktok_raw_refs,
    "juli_backend.bottleneck_signals_backfill": _bottleneck_end_days,
    "juli_backend.tiktok_ads_daily": _tiktok_ads_targets,
    "juli_backend.sample_shop_reload": _sample_shop,
    "juli_backend.ingest_rederive": _rederive_rows,
    "juli_backend.sale_calendar_check": _sale_calendar_days,
    "juli_backend.shopee_credential_refresh": _shopee_due_grants,
    "juli_backend.shopee_ams_terms_probe": _shopee_ams_pending,
    "juli_backend.shopee_grant_expiry_notice": _shopee_expiring_grants,
    **{
        f"juli_backend.shopee_{job}_pull": _shopee_api_pull(job)
        for job in ("orders", "income", "products", "promotions", "returns", "ads")
    },
}


_BUSINESSES = (
    "one SECURITY DEFINER batch call (businesses_backfill_batch) selects and writes together; "
    "no separate read path (A3 runs it as juli_app)"
)

#: Registered jobs with no shop / row enumeration to dry-run, and why.
NOT_DRY_RUNNABLE: dict[str, str] = {
    "juli_backend.businesses_backfill": _BUSINESSES,
    "worker_ready:juli_backend.workers.tasks.businesses_backfill._backfill_at_worker_start": (
        _BUSINESSES
    ),
    "worker_ready:juli_backend.workers.tasks.tiktok_order_ref_rekey._rekey_at_worker_start": (
        "queues juli_backend.tiktok_order_ref_rekey_backfill: dry-run that task"
    ),
    (
        "worker_ready:juli_backend.workers.tasks.bottleneck_signals_backfill."
        "_backfill_at_worker_start"
    ): "queues juli_backend.bottleneck_signals_backfill: dry-run that task",
    "juli_backend.content_analysis_sweep": "deletes upload files from storage; no database read",
    "juli_backend.ops_audit_retention": "Ops audit retention as juli_ops; no shop enumeration",
    "juli_backend.processed_events_retention": "ETL dedup ledger retention; no shop rows",
    "juli_backend.privacy_account_purge": "juli_ops function over due accounts; no shop list",
    "juli_backend.ops_openai_system_alert": "system-wide spend alert; no shop rows",
    "juli_backend.shop_chain_restart_stranded": "reads Redis pending lists and armed locks, not "
    "database rows; its start path is shop_chain_catchup's (dry-run that task)",
    "juli_backend.card_events_backfill": "per-shop task: dry-run card_events_backfill_fanout",
    "juli_backend.shop_history_backfill": "per-shop task: dry-run shop_poll_fanout",
    "juli_backend.tiktok_ads_backfill": "per-shop task queued by the advertiser OAuth callback: "
    "dry-run tiktok_ads_daily",
}


def resolve_job(name: str) -> str | None:
    """Accept the task name or its short form (``shop_history_extend``)."""
    for known in (*JOBS, *NOT_DRY_RUNNABLE):
        if name in (known, known.removeprefix("juli_backend.")):
            return known
    return None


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
    rows_read: int = 0
    scope: str = ""

    def lines(self, job: str) -> list[str]:
        out = [
            f"job: {job}",
            f"role: {self.role or 'unknown'}"
            + ("" if self.role == APP_ROLE else " (not juli_app: RLS not applied; A3 covers RLS)"),
            "inlined_enumerations: " + (", ".join(self.inlined) or "none"),
            f"shops: {self.shops}",
            f"rows: {self.rows}",
            f"rows_read: {self.rows_read}",
            f"scope: {self.scope or 'unknown'}",
            f"wall_seconds: {self.seconds:.2f}",
            "writes: none (read-only transaction, rolled back)",
        ]
        out.extend(NOTES)  # read-path notes (counts only, never an id)
        if self.scope == "full":
            out.append(ro_scope.full_read_line())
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
    shops: list[uuid.UUID] | None = None,
    full: bool = False,
    limit_seconds: float = DEFAULT_LIMIT_SECONDS,
) -> Outcome:
    started = time.monotonic()
    out = Outcome(code=1)
    NOTES.clear()
    fns: dict[str, InlineFn] = {}
    inlined: list[str] = []
    engine = None
    counter = ro_scope.RowCounter()
    explicit = list(shops or ([shop] if shop else []))
    token = None

    try:
        from sqlalchemy import event, text
        from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine
        from sqlalchemy.pool import NullPool

        from juli_backend.core.config.runtime import async_database_url

        engine = create_async_engine(
            async_database_url(url),
            poolclass=NullPool,
            connect_args={"server_settings": {"application_name": APPLICATION_NAME}},
        )

        counter.attach(engine.sync_engine)

        @event.listens_for(engine.sync_engine, "before_cursor_execute", retval=True)
        def _inline(_conn, _cursor, statement, parameters, _context, _many):
            if not fns:
                return statement, parameters
            statement, used = inline_calls(statement, fns)
            inlined.extend(u for u in used if u not in inlined)
            return statement, parameters

        async with engine.connect() as conn:
            await conn.execute(text("SET TRANSACTION READ ONLY"))
            await conn.execute(text(f"SET application_name = '{APPLICATION_NAME}'"))  # Supavisor
            for setting in RO_SESSION_SETTINGS:
                await conn.execute(text(setting))
            await conn.execute(
                text("SELECT set_config('default_transaction_read_only', 'on', false)")
            )
            await conn.execute(
                text("SELECT set_config('statement_timeout', :ms, true)"),
                {"ms": str(int(limit_seconds * 1000))},
            )
            chosen, out.scope = await ro_scope.resolve_shops(conn, explicit, full=full)
            token = SCOPE.set(None if out.scope == "full" else frozenset(chosen))
            savepoint = await conn.begin_nested()
            try:
                await conn.execute(text("SELECT set_config('role', :r, true)"), {"r": APP_ROLE})
                await savepoint.commit()
            except Exception:
                await savepoint.rollback()
            out.role = str((await conn.execute(text("SELECT current_user"))).scalar())
            if out.role != APP_ROLE:  # as juli_app the job calls its functions like the worker
                rows = (await conn.execute(text(_NOT_EXECUTABLE_SQL))).all()
                fns.update(parse_inline_fns(list(rows)))
            session = AsyncSession(bind=conn)
            try:
                found = await asyncio.wait_for(read_path(session), timeout=limit_seconds)
            finally:
                await session.close()
                await conn.rollback()
        rows = scoped(list(found))
        out.rows, out.shops = len(rows), len(set(rows))
        out.code, out.reason = (0, "") if rows else (1, "0 rows: the job would touch nothing")
    except TimeoutError:
        out.code, out.reason = 1, f"limit {limit_seconds:g}s reached"
    except Exception as exc:  # classified by SQLSTATE; the message can carry values, so no text
        state = _sqlstate(exc)
        if state == SQLSTATE_READ_ONLY:
            out.code, out.reason = 1, "write attempted inside the read-only transaction"
        elif state == SQLSTATE_TIMEOUT:
            out.code, out.reason = 1, f"limit {limit_seconds:g}s reached (statement_timeout)"
        else:
            out.code, out.reason = 1, f"error {type(exc).__name__} sqlstate={state}"
    finally:
        if token is not None:
            SCOPE.reset(token)
        out.rows_read = counter.rows
        out.inlined = tuple(inlined)
        out.seconds = time.monotonic() - started
        if engine is not None:
            with contextlib.suppress(Exception):  # a failed dispose must not print the DSN
                await engine.dispose()
    return out


def read_dsn(path: Path) -> str:
    dsn = path.read_text().strip()
    if not dsn.startswith(("postgresql://", "postgres://")):
        raise ValueError(f"{path} does not hold a postgresql:// DSN")
    return dsn.replace("postgres://", "postgresql://", 1)


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("job", help="task name, e.g. shop_history_extend; 'list' prints the jobs")
    parser.add_argument(
        "--shop",
        action="append",
        default=[],
        help="read only this shop id, repeatable (default: the sample shop + one real shop)",
    )
    parser.add_argument(
        "--full",
        action="store_true",
        help="every sample and real shop and no LIMIT (the pre-EG-3 behaviour)",
    )
    parser.add_argument("--limit-seconds", type=float, default=DEFAULT_LIMIT_SECONDS)
    parser.add_argument("--dsn-file", type=Path, default=DEFAULT_DSN_FILE)
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    if args.job == "list":
        print("\n".join(sorted(JOBS)))
        return 0
    job = resolve_job(args.job)
    if job is None:
        print(f"unknown job {args.job!r}; known: {', '.join(sorted(JOBS))}", file=sys.stderr)
        return 2
    if job in NOT_DRY_RUNNABLE:
        print(f"job: {job}\nnot dry-runnable: {NOT_DRY_RUNNABLE[job]}")
        return 0
    try:
        shops = [uuid.UUID(x) for x in args.shop]
        dsn = read_dsn(args.dsn_file)
    except (ValueError, OSError) as exc:
        print(f"usage error: {type(exc).__name__}: {exc}", file=sys.stderr)
        return 2
    # Importing a worker task module runs the worker boot checks; placeholders, never used.
    os.environ.setdefault("SUPABASE_JWT_SECRET", "dryrun-unused")
    os.environ.setdefault("SUPABASE_URL", "https://dryrun.invalid")
    outcome = asyncio.run(
        run(dsn, JOBS[job], shops=shops, full=args.full, limit_seconds=args.limit_seconds)
    )
    print("\n".join(outcome.lines(job)))
    return outcome.code


if __name__ == "__main__":
    sys.exit(main())
