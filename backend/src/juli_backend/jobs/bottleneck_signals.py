"""ETL-B4: store the bottleneck engine's result per (shop, window, end day) (spec G-1217 v3 §6).

Two callers, one write path (``repositories/bottleneck_signals.BottleneckSignalsRepo.replace``):

- the per-shop chain's ``bottleneck`` step (``jobs/shop_chain``, after ``windows``): for each
  window 7 / 30 / 90, the newest stored end day not after the newest complete day
  (:func:`write_newest`);
- the deploy backfill (``workers/tasks/bottleneck_signals_backfill``, queued when a worker
  starts, i.e. right after the deploy migrates and restarts it): every active shop's
  :data:`BACKFILL_PREVIOUS` stored end days before the newest JUDGED end day (the chain step's:
  a marker with ``stale`` stated; none: the newest stored end day at or before yesterday VN),
  per window, so rule 6 ("2 clear days in a row") has two earlier end days at the first deploy
  (:func:`run_backfill`). Never the
  anchor itself or a day after yesterday: the chain step writes the anchor and knows ``stale``;
  on a version bump the next chain run rewrites it. The stamp is re-checked under the key's lock
  before the write (verify F3).

Rules:

- The rows ARE ``run_engine``'s output on ``metric_windows.load_engine_input`` (no figure is
  recomputed, G-ONE-CALC): one row per ``Signal`` (``rank`` = its place in the engine's one
  ranked list, 1 = first) and one per ``Skipped`` (its reason; figures NULL). The engine can
  name one key twice (a funnel metric skipped as ``not_evaluable`` and then judged on the (b)
  path, or skipped twice); the table holds one row per key, so the first signal wins, else the
  first skip (:func:`signal_rows`, counted in ``duplicates`` and logged per run as
  ``bottleneck_signals_duplicate_keys``: shop, window, end day, count; no item, no figure).
- Marker: every write adds ONE ``judged`` row (key ``shop`` / ``''`` / ``__judged__``, figures
  NULL) in the same DELETE + INSERT, so a clear day (marker only) differs from a day the step did
  not run (no row). It carries the stamp too, so the backfill does not rewrite a clear day.
- ETL-B5 t5 (D846): an (a) candidate whose single-day check had no matching worst-day row is
  kept as before and counted per run as ``a_leave_one_out_unavailable`` (shop, window, end day,
  count; no item, no figure).
- Figures: the engine's floats become ``Decimal`` of their shortest repr (exact) for the metric's
  own figures, quantised to the cent for VND (numeric(18, 2)); ratios stay floats. A non-finite
  figure raises (the step logs it and writes nothing for that window).
- End day and ``stale`` (rule A, S1 D684 option 1b), both computed by :func:`write_newest` from
  ``yesterday`` (VN, passed in by the chain; never the partial current day). Shopee: the newest
  complete confirmed gold day on or before yesterday (``MetricWindowsRepo.newest_complete_day``:
  ``orders`` and ``views`` both stated, looked for over the window's length); L = yesterday less
  that day (the window's length when none); stale = L >= :data:`STALE_TAIL_DAYS`. Not stale: the
  end day is the newest stored end day at or before that complete day. Stale: the marker sits on
  the newest stored end day at or before yesterday. Logged on every Shopee run as
  ``bottleneck_stale_tail`` (shop, window, judged end day, L, flag, basis). TikTok: the newest
  stored end day at or before yesterday, ``stale`` NULL (not checked, no log). NULL is also the
  backfill's. Never defaulted to false.
- Stamp: every row carries ``ENGINE_VERSION``. The backfill skips an end day that already holds
  rows of this version, so a second run writes nothing; a version bump rewrites the stored end
  days on the next deploy, with no manual step.
- History: one row set per end day, never purged (D500).

Cheap on purpose (the TikTok chain runs about hourly, GAP-tiktok-chain-per-poll): per window one
key read of stored windows, pure CPU in the engine, one DELETE + INSERT.
"""

from __future__ import annotations

import logging
import math
import uuid
from dataclasses import asdict, dataclass, field
from datetime import date, timedelta
from decimal import Decimal
from typing import Any, cast

from sqlalchemy.ext.asyncio import AsyncSession

from juli_backend.core.observability import describe_error
from juli_backend.database.tenant_context import with_shop_scope
from juli_backend.jobs.metric_windows import load_engine_input
from juli_backend.jobs.shop_chain import chain_shops
from juli_backend.models.bottleneck_signals import (
    JUDGED_METRIC,
    SHOP_ITEM,
    STATUS_JUDGED,
    STATUS_SIGNAL,
    STATUS_SKIPPED,
)
from juli_backend.models.metric_windows import WINDOW_SIZES
from juli_backend.repositories.bottleneck_signals import BottleneckSignalsRepo
from juli_backend.repositories.metric_windows import MetricWindowsRepo
from juli_backend.services.bottleneck_engine import (
    ENGINE_VERSION,
    CardKey,
    EngineResult,
    Signal,
    Strategy,
    run_engine,
)
from juli_backend.services.bottleneck_engine.inputs import Platform, WindowDays

logger = logging.getLogger(__name__)

#: end days before the newest one the deploy backfill writes (rule 6 reads two earlier days)
BACKFILL_PREVIOUS = 2
#: a Shopee shop is stale when its newest complete gold day is at least this many days before
#: yesterday (VN). Yesterday's Seller Centre traffic lands the next afternoon VN, so at the ~06:30
#: run a tail of 1 (complete up to the day before yesterday) is the normal morning and 2 is a real
#: gap (rule A, S1 D684 option 1b). The one definition of the rule's threshold.
STALE_TAIL_DAYS = 2
#: the basis logged with the rule (``bottleneck_stale_tail``): the newest complete day
STALE_BASIS = "newest_complete"


def stale_from_tail(tail_days: int) -> bool:
    """The rule: stale = the newest complete day is :data:`STALE_TAIL_DAYS` or more days before
    yesterday."""
    return tail_days >= STALE_TAIL_DAYS


@dataclass
class WindowWrite:
    """What one (window, end day) wrote (counts only: no figure, no item id). ``kept``: the key
    already held this engine version's rows under the lock, so nothing was written."""

    end_day: str
    signals: int = 0
    skipped: int = 0
    duplicates: int = 0
    kept: bool = False

    def as_json(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class BackfillReport:
    shops: int = 0
    failed: int = 0
    end_days_written: int = 0
    rows: int = 0
    by_window: dict[int, int] = field(default_factory=dict)

    def as_log(self) -> dict[str, Any]:
        out = asdict(self)
        out["by_window"] = {str(k): v for k, v in self.by_window.items()}
        return out


# -- engine output -> rows ------------------------------------------------------------------------


def _strategy(s: Strategy) -> dict[str, Any]:
    return {"name": s.name, "level": s.level, "write": s.write, "trade_off": list(s.trade_off)}


def _key(key: CardKey) -> tuple[str, str, str]:
    return key.level, key.item_id or SHOP_ITEM, key.metric


CENT = Decimal("0.01")


def _exact(x: float | None) -> Decimal | None:
    """The float's shortest decimal (``repr``), exact both ways; a non-finite figure raises."""
    if x is None:
        return None
    if not math.isfinite(x):
        raise ValueError("bottleneck figure is not finite")
    return Decimal(repr(float(x)))


def _vnd(x: float | None) -> Decimal | None:
    """VND to the cent (numeric(18, 2), as money is elsewhere)."""
    d = _exact(x)
    return None if d is None else d.quantize(CENT)


def _signal_row(s: Signal, rank: int) -> dict[str, Any]:
    level, item_id, metric = _key(s.key)
    return {
        "level": level,
        "item_id": item_id,
        "metric": metric,
        "status": STATUS_SIGNAL,
        "skip_reason": None,
        "rank": rank,
        "kind": s.kind,
        "path": s.path,
        "current": _exact(s.current),
        "reference": _exact(s.reference),
        "bound": _exact(s.bound),
        "sigma": _exact(s.sigma),
        "drop_pct": s.drop_pct,
        "delta_gmv": _vnd(s.delta_gmv),
        "delta_profit": _vnd(s.delta_profit),
        "share_of_period_gmv": s.share_of_period_gmv,
        "explained_share": s.explained_share,
        "strategies": [_strategy(x) for x in s.strategies],
        "hidden_strategies": [
            {**_strategy(h.strategy), "reason": h.reason} for h in s.hidden_strategies
        ],
        "notes": list(s.notes),
    }


_FIGURES = (
    "rank", "kind", "path", "current", "reference", "bound", "sigma", "drop_pct", "delta_gmv",
    "delta_profit", "share_of_period_gmv", "explained_share", "strategies", "hidden_strategies",
    "notes",
)  # fmt: skip


def signal_rows(
    result: EngineResult, *, platform: str, stale: bool | None
) -> tuple[list[dict[str, Any]], int]:
    """The table rows of one engine result, in the engine's order (signals ranked first, then
    the skipped keys, then the one ``judged`` marker), and how many duplicate keys were
    dropped."""
    rows: dict[tuple[str, str, str], dict[str, Any]] = {}
    duplicates = 0
    for rank, s in enumerate(result.signals, start=1):
        if _key(s.key) in rows:
            duplicates += 1
            continue
        rows[_key(s.key)] = _signal_row(s, rank)
    for sk in result.skipped:
        if _key(sk.key) in rows:
            duplicates += 1
            continue
        level, item_id, metric = _key(sk.key)
        rows[_key(sk.key)] = {
            "level": level,
            "item_id": item_id,
            "metric": metric,
            "status": STATUS_SKIPPED,
            "skip_reason": sk.reason,
            **dict.fromkeys(_FIGURES),
        }
    rows[(STATUS_JUDGED, SHOP_ITEM, JUDGED_METRIC)] = {
        "level": "shop",
        "item_id": SHOP_ITEM,
        "metric": JUDGED_METRIC,
        "status": STATUS_JUDGED,
        "skip_reason": None,
        **dict.fromkeys(_FIGURES),
    }
    common = {"platform": platform, "engine_version": ENGINE_VERSION, "stale": stale}
    return [{**r, **common} for r in rows.values()], duplicates


# -- write ----------------------------------------------------------------------------------------


async def write_end_day(
    session: AsyncSession,
    shop_id: uuid.UUID,
    platform: str,
    window_days: int,
    end_day: date,
    *,
    stale: bool | None,
    keep_current: bool = False,
) -> WindowWrite:
    """Run the engine on the stored windows of (shop, window, end day) and replace that key's
    rows with its output (no commit). ``keep_current`` (the backfill): write nothing when the
    key already holds this engine version's rows, checked under the key's lock."""
    inp = await load_engine_input(
        session, shop_id, cast(Platform, platform), cast(WindowDays, window_days), end_day
    )
    result = run_engine(inp)
    rows, duplicates = signal_rows(result, platform=platform, stale=stale)
    written = await BottleneckSignalsRepo(session).replace(
        shop_id,
        window_days,
        end_day,
        rows,
        unless_version=ENGINE_VERSION if keep_current else None,
    )
    if written is None:
        return WindowWrite(end_day.isoformat(), kept=True)
    if result.a_leave_one_out_unavailable:
        logger.info(
            "a_leave_one_out_unavailable",
            extra={
                "shop_id": str(shop_id),
                "window_days": window_days,
                "end_day": end_day.isoformat(),
                "count": result.a_leave_one_out_unavailable,
            },
        )
    if duplicates:
        logger.info(
            "bottleneck_signals_duplicate_keys",
            extra={
                "shop_id": str(shop_id),
                "window_days": window_days,
                "end_day": end_day.isoformat(),
                "duplicates": duplicates,
            },
        )
    signals = sum(r["status"] == STATUS_SIGNAL for r in rows)
    skipped = sum(r["status"] == STATUS_SKIPPED for r in rows)
    return WindowWrite(end_day.isoformat(), signals, skipped, duplicates)


async def write_newest(
    session: AsyncSession,
    shop_id: uuid.UUID,
    platform: str,
    window_days: int,
    *,
    yesterday: date,
    check_tail: bool,
) -> WindowWrite | None:
    """The chain step's unit (no commit): judge the newest stored end day of this window that is
    not after ``yesterday`` (VN, from the caller) and, with ``check_tail`` (the chain passes it for
    Shopee), not after the shop's newest complete day; ``stale`` is the rule's flag, else NULL
    (not checked). ``None`` when no stored window qualifies (nothing written)."""
    windows = MetricWindowsRepo(session)
    bound = yesterday
    stale: bool | None = None
    tail = 0
    if check_tail:
        complete = await windows.newest_complete_day(shop_id, yesterday, window_days)
        tail = window_days if complete is None else (yesterday - complete).days
        stale = stale_from_tail(tail)
        if not stale and complete is not None:
            bound = complete
    newest = await windows.newest_end_days(shop_id, window_days, 1, on_or_before=bound)
    if not newest:
        return None
    end_day = newest[0]
    if check_tail:
        logger.info(
            "bottleneck_stale_tail",
            extra={
                "shop_id": str(shop_id),
                "window_days": window_days,
                "end_day": end_day.isoformat(),
                "stale_tail_days": tail,
                "stale": stale,
                "basis": STALE_BASIS,
            },
        )
    return await write_end_day(session, shop_id, platform, window_days, end_day, stale=stale)


# -- the deploy backfill --------------------------------------------------------------------------


async def pending_end_days(
    session: AsyncSession, shop_id: uuid.UUID, *, yesterday: date
) -> list[tuple[int, date]]:
    """``(window, end day)`` the backfill would write for one shop (read-only, in its scope):
    per window, the :data:`BACKFILL_PREVIOUS` stored end days strictly before the anchor, never
    after ``yesterday``, less those already holding rows of this engine version. The anchor is
    the newest end day the chain step judged (a marker with ``stale`` stated, not after
    ``yesterday``); without one (no row yet, TikTok's unchecked rows, the backfill's own) it is the
    newest stored end day at or before ``yesterday``, which is what the step judges then. So a
    second run anchors where the first did and writes nothing. ``yesterday`` (VN) comes from the
    caller: no clock is read here."""
    windows = MetricWindowsRepo(session)
    signals = BottleneckSignalsRepo(session)
    out: list[tuple[int, date]] = []
    for n in WINDOW_SIZES:
        judged = await signals.latest_judged(shop_id, n)
        if judged is None or judged.stale is None or judged.end_day > yesterday:
            older = (await windows.newest_end_days(
                shop_id, n, BACKFILL_PREVIOUS + 1, on_or_before=yesterday
            ))[1:]  # fmt: skip
        else:
            bound = judged.end_day - timedelta(days=1)
            older = await windows.newest_end_days(shop_id, n, BACKFILL_PREVIOUS, on_or_before=bound)
        for end in older:
            if not await signals.has_version(shop_id, n, end, ENGINE_VERSION):
                out.append((n, end))
    return out


async def backfill_shop(
    session: AsyncSession,
    shop_id: uuid.UUID,
    platform: str,
    report: BackfillReport,
    *,
    yesterday: date,
) -> None:
    """One shop's pending end days (no commit; the caller commits the shop as one unit).
    ``stale`` is NULL: no data check judged these days."""
    for n, end in await pending_end_days(session, shop_id, yesterday=yesterday):
        wrote = await write_end_day(
            session, shop_id, platform, n, end, stale=None, keep_current=True
        )
        if wrote.kept:
            continue
        report.end_days_written += 1
        report.rows += wrote.signals + wrote.skipped
        report.by_window[n] = report.by_window.get(n, 0) + 1


async def run_backfill(factory: Any, *, yesterday: date) -> BackfillReport:
    """Every active shop (the Ops listing, a SECURITY DEFINER function: RLS sees no shop outside
    a shop scope), one transaction per shop. A failed shop is logged by type and frames only
    and the next shop goes on; the next worker start retries it (stamped, idempotent)."""
    report = BackfillReport()
    async with factory() as session:
        shops = await chain_shops(session)
    for shop_id, platform in shops:
        report.shops += 1
        try:
            async with factory() as session:
                async with with_shop_scope(session, shop_id):
                    before = report.end_days_written
                    await backfill_shop(session, shop_id, platform, report, yesterday=yesterday)
                    if report.end_days_written > before:
                        await session.commit()
        except Exception as exc:  # one shop never stops the fleet's backfill
            report.failed += 1
            logger.error(
                "bottleneck_signals_backfill_shop_failed %s",
                describe_error(exc),
                extra={"shop_id": str(shop_id), "error_type": type(exc).__name__},
            )
    logger.info("bottleneck_signals_backfill_done", extra=report.as_log())
    return report


__all__ = [
    "BACKFILL_PREVIOUS",
    "BackfillReport",
    "WindowWrite",
    "backfill_shop",
    "pending_end_days",
    "run_backfill",
    "signal_rows",
    "write_end_day",
    "write_newest",
]
