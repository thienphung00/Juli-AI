"""The ONE sale-day reader (D470, D484 Q2, D487): the ``sale_calendar`` table, then base rules.

A sale day (GLOSSARY "Ngày sale") is a day a platform runs a campaign. The answer for
``(platform, day)``:

1. a ``sale_calendar`` row of that platform whose span (``start_day`` .. ``end_day``) holds the
   day: a sale day (every day of a span counts; ``peak_day`` is informational);
2. else, per kind: the day is a base day of a kind (:func:`base_spans`) that has NO row of that
   platform starting in the day's year. A kind with a row in that year is the owner's: its base
   days no longer count (so moving a row takes effect), while the other kinds keep theirs (one
   Tết row never drops that year's double days, 15th or 25th). A year nobody seeded answers as
   its seeded rows will.

The base calendar (D470, D487, the verified list of 2026-12-17) is :data:`BASE_RULES` plus
:data:`DATED_SPANS`, the only place a sale date is written: every platform's double day
(1.1 .. 12.12, kind ``mega``, one day); Shopee the 15th (``mid-month``) and the 25th (``payday``);
TikTok the spans 13-15 (``mid-month``) and 24-25 (``payday``), and for 2026 its published
campaign spans (TikTok "Lịch Chiến Dịch 2026"), each replacing that month's one-day double day,
plus Black Friday (``other``) and Tết (``tet``). No Shopee day-1 opener and no Shopee Tết row
(D487 Q-A: follow-up R1-calendar-day1-opener; no dated source for Shopee Tết).

Rows are read by ONE small query per process and refresh window (:func:`refresh`, called once
per run by Chat, the diagnosis build and the stock alert); until a process has read them it
answers from the base rules, which the seeded rows equal. The rows are seeded per
(platform, year, kind) by :func:`ensure_base_rows` (the daily sale-calendar check, as
``juli_ops``): only a kind with no row of that platform in that year is seeded, so an owner's
edit is never overwritten. The owner edits dates by a read-reviewed SQL command (D484 Q9), no
deploy.

``stock_alert`` keeps its own ``spill_days`` (D469 C2); ``shopee_kpi.flow_glm.calendar_row`` and
the KPI contract exclusions are different questions and do not read this (D484 Q2).
L1: imports only ``core``, ``models``, ``repositories``, ``database`` (D459).
"""

from __future__ import annotations

import functools
import logging
import time
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from datetime import date, timedelta
from typing import Any

from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession

from juli_backend.core.ops_access import ops_role
from juli_backend.models.sale_calendar import SALE_CALENDAR_PLATFORMS, SaleCalendarEntry

logger = logging.getLogger(__name__)

#: the platform every caller passed before the platform was wired (D487 Q-B)
DEFAULT_PLATFORM = "shopee"
#: the ``source`` of a row the base rule makes (a dated span carries its own)
BASE_RULE_SOURCE = "D470 base rule"
#: the ``source`` of TikTok's published 2026 spans
TIKTOK_2026_SOURCE = "TikTok Lịch Chiến Dịch 2026"
#: seconds a process keeps the rows it read before :func:`refresh` reads them again
REFRESH_SECONDS = 600.0


@dataclass(frozen=True)
class BaseRule:
    """One platform's base rule: the double day (kind ``mega``) and its monthly spans."""

    double_day: bool
    #: (kind, first day of month, last day of month, peak day of month, name)
    monthly: tuple[tuple[str, int, int, int, str], ...]


#: the monthly base rules (D470; Shopee pinned by the golden table, R1.S3, D487 Q-A)
BASE_RULES: dict[str, BaseRule] = {
    "shopee": BaseRule(
        double_day=True,
        monthly=(
            ("mid-month", 15, 15, 15, "Giữa tháng siêu ưu đãi"),
            ("payday", 25, 25, 25, "Sale lương về"),
        ),
    ),
    "tiktok": BaseRule(
        double_day=True,
        monthly=(
            ("mid-month", 13, 15, 15, "Giữa tháng siêu ưu đãi"),
            ("payday", 24, 25, 25, "Sale lương về"),
        ),
    ),
}


@dataclass(frozen=True)
class DatedSpan:
    """A published campaign span of one year. A ``mega`` span replaces the one-day double day of
    its month; any other kind is added."""

    kind: str
    start: date
    end: date
    peak_day: date | None
    name: str
    source: str


#: per platform, the dated spans (the verified list, 2026-12-17; sources:
#: fasttrack/LOG.md:1476 and the research note of R1-S1). Every day of a span counts.
DATED_SPANS: dict[str, tuple[DatedSpan, ...]] = {
    "shopee": (),
    "tiktok": (
        DatedSpan("tet", date(2026, 1, 24), date(2026, 2, 2), None, "Tết", TIKTOK_2026_SOURCE),
        DatedSpan(
            "mega",
            date(2026, 5, 3),
            date(2026, 5, 7),
            date(2026, 5, 5),
            "Siêu sale 5.5",
            TIKTOK_2026_SOURCE,
        ),
        DatedSpan(
            "mega",
            date(2026, 6, 1),
            date(2026, 6, 6),
            date(2026, 6, 6),
            "Siêu sale 6.6",
            TIKTOK_2026_SOURCE,
        ),
        DatedSpan(
            "mega",
            date(2026, 9, 3),
            date(2026, 9, 10),
            date(2026, 9, 9),
            "Siêu sale 9.9",
            TIKTOK_2026_SOURCE,
        ),
        DatedSpan(
            "mega",
            date(2026, 10, 7),
            date(2026, 10, 10),
            date(2026, 10, 10),
            "Siêu sale 10.10",
            TIKTOK_2026_SOURCE,
        ),
        DatedSpan(
            "mega",
            date(2026, 11, 3),
            date(2026, 11, 15),
            date(2026, 11, 11),
            "Siêu sale 11.11",
            TIKTOK_2026_SOURCE,
        ),
        DatedSpan(
            "other",
            date(2026, 11, 26),
            date(2026, 11, 27),
            None,
            "Black Friday",
            TIKTOK_2026_SOURCE,
        ),
        DatedSpan(
            "mega",
            date(2026, 12, 3),
            date(2026, 12, 15),
            date(2026, 12, 12),
            "Siêu sale 12.12",
            TIKTOK_2026_SOURCE,
        ),
    ),
}


@dataclass(frozen=True)
class SaleSpan:
    """One calendar row: every day from ``start`` to ``end`` (inclusive) is a sale day."""

    platform: str
    name: str
    kind: str
    start: date
    end: date
    peak_day: date | None
    source: str

    def days(self) -> list[date]:
        return [self.start + timedelta(days=i) for i in range((self.end - self.start).days + 1)]


def _rule(platform: str) -> BaseRule:
    if platform not in BASE_RULES:
        raise ValueError(f"unknown platform {platform!r}")
    return BASE_RULES[platform]


def base_monthly_days(platform: str = DEFAULT_PLATFORM) -> tuple[int, ...]:
    """The days of month the base rule marks besides the double day (Shopee: 15, 25)."""
    return tuple(d for _k, a, b, _p, _n in _rule(platform).monthly for d in range(a, b + 1))


def base_rule(platform: str, day: date, *, kinds: Iterable[str] | None = None) -> bool:
    """The fallback: the day is a base day of that year (of one of ``kinds``; all when None)."""
    by_kind = _base_days(platform, day.year)
    wanted = by_kind if kinds is None else kinds
    return any(day in by_kind.get(kind, frozenset()) for kind in wanted)


@functools.cache
def _base_days(platform: str, year: int) -> dict[str, frozenset[date]]:
    out: dict[str, set[date]] = {}
    for span in base_spans(platform, year):
        out.setdefault(span.kind, set()).update(span.days())
    return {kind: frozenset(days) for kind, days in out.items()}


@functools.cache
def base_spans(platform: str, year: int) -> tuple[SaleSpan, ...]:
    """The base calendar of one platform and year as rows (what :func:`ensure_base_rows` seeds):
    the monthly rule, each month's double day unless a dated ``mega`` span of that month
    replaces it, and the dated spans of the year."""
    rule = _rule(platform)
    dated = [d for d in DATED_SPANS.get(platform, ()) if d.start.year == year]
    mega_months = {
        d.peak_day.month if d.peak_day else d.start.month for d in dated if d.kind == "mega"
    }
    out: list[SaleSpan] = [
        SaleSpan(platform, d.name, d.kind, d.start, d.end, d.peak_day, d.source) for d in dated
    ]
    for month in range(1, 13):
        if rule.double_day and month not in mega_months:
            double = date(year, month, month)
            out.append(
                SaleSpan(
                    platform,
                    f"Ngày đôi {month}.{month}",
                    "mega",
                    double,
                    double,
                    double,
                    BASE_RULE_SOURCE,
                )
            )
        for kind, first, last, peak, name in rule.monthly:
            out.append(
                SaleSpan(
                    platform,
                    name,
                    kind,
                    date(year, month, first),
                    date(year, month, last),
                    date(year, month, peak),
                    BASE_RULE_SOURCE,
                )
            )
    return tuple(out)


class CalendarSnapshot:
    """The rows one process read, indexed for the day question."""

    def __init__(self, spans: Iterable[SaleSpan] = ()) -> None:
        self.spans = tuple(spans)
        self._days: dict[str, set[date]] = {}
        self._kinds: dict[tuple[str, int], set[str]] = {}
        for span in self.spans:
            self._days.setdefault(span.platform, set()).update(span.days())
            self._kinds.setdefault((span.platform, span.start.year), set()).add(span.kind)

    def manages(self, platform: str, year: int, kind: str) -> bool:
        """True when the table holds a row of ``platform`` and ``kind`` starting in ``year``."""
        return kind in self._kinds.get((platform, year), set())

    def is_sale_day(self, platform: str, day: date) -> bool:
        if day in self._days.get(platform, set()):
            return True
        held = self._kinds.get((platform, day.year), set())
        free = [k for k in _base_days(platform, day.year) if k not in held]
        return base_rule(platform, day, kinds=free)

    def sale_days(self, platform: str, start: date, end: date) -> list[date]:
        out, day = [], start
        while day <= end:
            if self.is_sale_day(platform, day):
                out.append(day)
            day += timedelta(days=1)
        return out


EMPTY = CalendarSnapshot()
_state: dict[str, object] = {"snapshot": EMPTY, "read_at": None}


def current() -> CalendarSnapshot:
    """What this process last read (the base rules only before its first read)."""
    snapshot = _state["snapshot"]
    assert isinstance(snapshot, CalendarSnapshot)
    return snapshot


def install(snapshot: CalendarSnapshot, *, read_at: float | None = None) -> None:
    """Make ``snapshot`` this process's calendar (``refresh`` and tests)."""
    _state["snapshot"] = snapshot
    _state["read_at"] = read_at


def reset() -> None:
    """Forget the rows read: base rules until the next :func:`refresh`."""
    install(EMPTY)


def is_sale_day(platform: str, day: date) -> bool:
    return current().is_sale_day(platform, day)


def sale_days(platform: str, start: date, end: date) -> list[date]:
    """The sale days in ``[start, end]``, oldest first."""
    return current().sale_days(platform, start, end)


def _span(row: SaleCalendarEntry) -> SaleSpan:
    return SaleSpan(
        row.platform, row.name, row.kind, row.start_day, row.end_day, row.peak_day, row.source
    )


async def load(session: AsyncSession) -> CalendarSnapshot:
    """ONE query: every row (a few dozen per platform and year)."""
    rows = (await session.scalars(select(SaleCalendarEntry))).all()
    return CalendarSnapshot(_span(r) for r in rows)


async def refresh(
    session: AsyncSession,
    *,
    force: bool = False,
    clock: Callable[[], float] = time.monotonic,
) -> CalendarSnapshot:
    """Read the rows unless this process read them within :data:`REFRESH_SECONDS`.

    Every caller calls it once per run before it asks (Chat per ask, within the window; the
    daily jobs with ``force``, so a job's answer never depends on which worker process ran it)."""
    read_at = _state["read_at"]
    now = clock()
    if not force and isinstance(read_at, float) and now - read_at < REFRESH_SECONDS:
        return current()
    snapshot = await load(session)
    install(snapshot, read_at=now)
    return snapshot


#: what a failed calendar read can raise (the DB driver, or the connect itself)
_READ_ERRORS = (SQLAlchemyError, OSError, TimeoutError)


async def refresh_or_base(session: AsyncSession) -> None:
    """:func:`refresh` for a caller that must not fail over the calendar (Chat, the API reads
    and exports): a failed read leaves the rows read before (or the base rules) and logs
    ``sale_calendar_read_failed`` with the error type. The read runs in a savepoint, so the
    caller's own transaction survives a failure. A read within :data:`REFRESH_SECONDS` costs no
    round trip (the window is checked before the savepoint opens)."""
    read_at = _state["read_at"]
    if isinstance(read_at, float) and time.monotonic() - read_at < REFRESH_SECONDS:
        return
    try:
        async with session.begin_nested():
            await refresh(session)
    except _READ_ERRORS as exc:
        logger.warning("sale_calendar_read_failed", extra={"error_type": type(exc).__name__})


async def refresh_or_base_from(factory: Callable[[], Any]) -> None:
    """:func:`refresh_or_base` on a session of its own (``factory`` = a session factory)."""
    try:
        async with factory() as session:
            await refresh(session)
    except _READ_ERRORS as exc:
        logger.warning("sale_calendar_read_failed", extra={"error_type": type(exc).__name__})


async def ensure_base_rows(session: AsyncSession, years: Iterable[int]) -> int:
    """Seed the base rows of each (platform, year, kind) that has no row yet, as ``juli_ops``.

    A kind with any row of the platform in that year is the owner's (never touched again); the
    other kinds of that year are still seeded. Returns the rows added; the caller commits."""
    added = 0
    async with ops_role(session):
        for platform in SALE_CALENDAR_PLATFORMS:
            for year in sorted(set(years)):
                held = set(
                    await session.scalars(
                        select(SaleCalendarEntry.kind)
                        .where(
                            SaleCalendarEntry.platform == platform,
                            SaleCalendarEntry.start_day >= date(year, 1, 1),
                            SaleCalendarEntry.start_day <= date(year, 12, 31),
                        )
                        .distinct()
                    )
                )
                for span in base_spans(platform, year):
                    if span.kind in held:
                        continue
                    session.add(
                        SaleCalendarEntry(
                            platform=span.platform,
                            name=span.name,
                            kind=span.kind,
                            start_day=span.start,
                            end_day=span.end,
                            peak_day=span.peak_day,
                            source=span.source,
                        )
                    )
                    added += 1
    return added


__all__ = [
    "BASE_RULES",
    "BASE_RULE_SOURCE",
    "DATED_SPANS",
    "TIKTOK_2026_SOURCE",
    "DatedSpan",
    "BaseRule",
    "DEFAULT_PLATFORM",
    "EMPTY",
    "REFRESH_SECONDS",
    "CalendarSnapshot",
    "SaleSpan",
    "base_monthly_days",
    "base_rule",
    "base_spans",
    "current",
    "ensure_base_rows",
    "install",
    "is_sale_day",
    "load",
    "refresh",
    "refresh_or_base",
    "refresh_or_base_from",
    "reset",
    "sale_days",
]
