"""R1-S1 (D470, D487): ``facts/calendar.py``, the one sale-day reader.

Rows first, base rules per (platform, year, kind) with no row; a span counts every day; the
refresh window; the seed fills only an empty (platform, year, kind); stock alert keeps its own
spill day; the module imports only L1-allowed layers."""

from __future__ import annotations

import ast
import asyncio
from datetime import date
from pathlib import Path

import pytest
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from juli_backend.domains.stock_alert.services import forecast
from juli_backend.facts import calendar
from juli_backend.models.sale_calendar import SaleCalendarEntry
from juli_backend.orm_base import Base

REPO = Path(__file__).resolve().parents[2]
CALENDAR_SRC = REPO / "backend/src/juli_backend/facts/calendar.py"


@pytest.fixture(autouse=True)
def _fresh_calendar():
    calendar.reset()
    yield
    calendar.reset()


def _span(platform: str, kind: str, start: date, end: date) -> calendar.SaleSpan:
    return calendar.SaleSpan(platform, "test", kind, start, end, None, "test")


def test_calendar_reader_base_rules() -> None:
    assert calendar.is_sale_day("shopee", date(2026, 11, 11))
    assert calendar.is_sale_day("shopee", date(2026, 3, 15))
    assert calendar.is_sale_day("shopee", date(2026, 3, 25))
    assert not calendar.is_sale_day("shopee", date(2026, 3, 14))
    assert not calendar.is_sale_day("shopee", date(2026, 3, 1))  # no day-1 opener (D487 Q-A)
    assert calendar.base_monthly_days("shopee") == (15, 25)
    assert calendar.sale_days("shopee", date(2026, 12, 10), date(2026, 12, 16)) == [
        date(2026, 12, 12),
        date(2026, 12, 15),
    ]
    with pytest.raises(ValueError, match="unknown platform") as excinfo:
        calendar.is_sale_day("lazada", date(2026, 3, 15))
    assert "lazada" in str(excinfo.value)


def test_tiktok_base_spans_count_every_day() -> None:
    assert calendar.base_monthly_days("tiktok") == (13, 14, 15, 24, 25)
    assert [d.day for d in calendar.sale_days("tiktok", date(2026, 3, 1), date(2026, 3, 31))] == [
        3,
        13,
        14,
        15,
        24,
        25,
    ]
    spans = calendar.base_spans("tiktok", 2027)  # no dated span: the rule only
    assert len(spans) == 36
    mid = next(s for s in spans if s.kind == "mid-month" and s.start.month == 3)
    assert (mid.start, mid.end, mid.peak_day) == (
        date(2027, 3, 13),
        date(2027, 3, 15),
        date(2027, 3, 15),
    )


def test_tiktok_2026_dated_spans() -> None:
    """The verified list (2026-12-17): a dated ``mega`` span replaces its month's double day."""
    spans = calendar.base_spans("tiktok", 2026)
    # 24 monthly spans + 6 one-day double days + 6 dated mega spans + Black Friday + Tết
    assert len(spans) == 38
    mega = sorted((s.start, s.end) for s in spans if s.kind == "mega")
    assert mega == [
        (date(2026, 1, 1), date(2026, 1, 1)),
        (date(2026, 2, 2), date(2026, 2, 2)),
        (date(2026, 3, 3), date(2026, 3, 3)),
        (date(2026, 4, 4), date(2026, 4, 4)),
        (date(2026, 5, 3), date(2026, 5, 7)),
        (date(2026, 6, 1), date(2026, 6, 6)),
        (date(2026, 7, 7), date(2026, 7, 7)),
        (date(2026, 8, 8), date(2026, 8, 8)),
        (date(2026, 9, 3), date(2026, 9, 10)),
        (date(2026, 10, 7), date(2026, 10, 10)),
        (date(2026, 11, 3), date(2026, 11, 15)),
        (date(2026, 12, 3), date(2026, 12, 15)),
    ]
    assert [(s.kind, s.start, s.end) for s in spans if s.kind in ("tet", "other")] == [
        ("tet", date(2026, 1, 24), date(2026, 2, 2)),
        ("other", date(2026, 11, 26), date(2026, 11, 27)),
    ]
    assert all(s.peak_day is None or s.start <= s.peak_day <= s.end for s in spans)
    keys = [(s.platform, s.kind, s.start) for s in spans]
    assert len(keys) == len(set(keys))  # uq_sale_calendar_key holds
    # every day of a span counts, with or without the rows loaded
    nov = [d.day for d in calendar.sale_days("tiktok", date(2026, 11, 1), date(2026, 11, 30))]
    assert nov == [*range(3, 16), 24, 25, 26, 27]
    calendar.install(calendar.CalendarSnapshot(spans))
    assert calendar.sale_days("tiktok", date(2026, 11, 1), date(2026, 11, 30)) == [
        date(2026, 11, d) for d in nov
    ]
    # Shopee keeps the golden rule: no dated row, no Tết, no day 1
    shopee = calendar.base_spans("shopee", 2026)
    assert len(shopee) == 36 and {s.kind for s in shopee} == {"mega", "mid-month", "payday"}
    assert {s.source for s in shopee} == {calendar.BASE_RULE_SOURCE}
    assert not calendar.is_sale_day("shopee", date(2026, 1, 24))


def test_calendar_row_overrides_rule() -> None:
    # 2026 holds one payday row (moved to the 24th) and a Tết span; no mega / mid-month row
    calendar.install(
        calendar.CalendarSnapshot(
            [
                _span("shopee", "payday", date(2026, 3, 24), date(2026, 3, 24)),
                _span("shopee", "tet", date(2026, 2, 14), date(2026, 2, 16)),
            ]
        )
    )
    assert calendar.is_sale_day("shopee", date(2026, 3, 24))
    assert not calendar.is_sale_day("shopee", date(2026, 3, 25))  # the payday rows decide
    assert not calendar.is_sale_day("shopee", date(2026, 4, 25))  # ... every month of the year
    assert [d.day for d in calendar.sale_days("shopee", date(2026, 2, 13), date(2026, 2, 17))] == [
        14,
        15,
        16,
    ]
    # another year and another platform still follow the base rule
    assert calendar.is_sale_day("shopee", date(2027, 3, 25))
    assert calendar.is_sale_day("tiktok", date(2026, 3, 25))


def test_one_kind_row_keeps_the_other_kinds_base_days() -> None:
    """N2: base days fill per (platform, year, kind): an owner's Tết row in a year nobody seeded
    drops no double day, 15th or 25th of that year."""
    calendar.install(
        calendar.CalendarSnapshot([_span("shopee", "tet", date(2027, 2, 5), date(2027, 2, 9))])
    )
    feb = [d.day for d in calendar.sale_days("shopee", date(2027, 2, 1), date(2027, 2, 28))]
    assert feb == [2, 5, 6, 7, 8, 9, 15, 25]
    assert calendar.sale_days("shopee", date(2027, 3, 1), date(2027, 3, 31)) == [
        date(2027, 3, 3),
        date(2027, 3, 15),
        date(2027, 3, 25),
    ]
    assert calendar.current().manages("shopee", 2027, "tet")
    assert not calendar.current().manages("shopee", 2027, "mega")


def test_stock_alert_spill_days_kept() -> None:
    assert forecast.SALE_CALENDAR.spill_days == 1
    assert forecast.SALE_CALENDAR.monthly_days == (15, 25)
    assert forecast.is_sale_day(date(2026, 3, 26))  # the day after the 25th
    assert not forecast.is_sale_day(date(2026, 3, 27))
    calendar.install(
        calendar.CalendarSnapshot([_span("shopee", "other", date(2026, 3, 5), date(2026, 3, 6))])
    )
    march = calendar.sale_days("shopee", date(2026, 3, 1), date(2026, 3, 31))
    assert [d.day for d in march] == [3, 5, 6, 15, 25]  # the other kinds keep their base days
    assert forecast.is_sale_day(date(2026, 3, 7))  # spill day after the row's span
    assert not forecast.is_sale_day(date(2026, 3, 8))
    assert forecast.SaleCalendar(spill_days=0).is_sale_day(date(2026, 3, 6))
    assert not forecast.SaleCalendar(spill_days=0).is_sale_day(date(2026, 3, 7))


def _sqlite():
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")

    async def _setup() -> None:
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all, tables=[SaleCalendarEntry.__table__])

    return engine, _setup


def test_seed_fills_only_an_empty_kind_and_refresh_reads_once() -> None:
    async def scenario() -> None:
        engine, setup = _sqlite()
        await setup()
        factory = async_sessionmaker(engine, expire_on_commit=False)
        async with factory() as session:
            session.add(
                SaleCalendarEntry(
                    platform="shopee",
                    name="owner row",
                    kind="payday",
                    start_day=date(2027, 3, 24),
                    end_day=date(2027, 3, 24),
                    source="owner",
                )
            )
            await session.commit()
            added = await calendar.ensure_base_rows(session, (2026, 2027))
            await session.commit()
            # shopee 2026 + tiktok 2026 (38 with its dated spans) + tiktok 2027 + shopee 2027
            # without its 12 payday rows (that kind is the owner's)
            assert added == 36 + 38 + 36 + 24
            assert await calendar.ensure_base_rows(session, (2026, 2027)) == 0

            ticks = iter([1000.0, 1100.0, 2000.0])
            snap = await calendar.refresh(session, clock=lambda: next(ticks))
            assert calendar.current() is snap
            assert snap.is_sale_day("shopee", date(2027, 3, 24))
            assert not snap.is_sale_day("shopee", date(2027, 3, 25))
            assert snap.is_sale_day("shopee", date(2026, 3, 25))
            assert await calendar.refresh(session, clock=lambda: next(ticks)) is snap
            again = await calendar.refresh(session, clock=lambda: next(ticks))
            assert again is not snap and again.spans == snap.spans
        await engine.dispose()

    asyncio.run(scenario())


def test_calendar_imports_only_l1_layers() -> None:
    allowed = (
        "juli_backend.core",
        "juli_backend.models",
        "juli_backend.repositories",
        "juli_backend.database",
        "juli_backend.facts",
    )
    tree = ast.parse(CALENDAR_SRC.read_text("utf-8"))
    imported = [
        n.module
        for n in ast.walk(tree)
        if isinstance(n, ast.ImportFrom) and n.module and n.module.startswith("juli_backend")
    ] + [
        a.name
        for n in ast.walk(tree)
        if isinstance(n, ast.Import)
        for a in n.names
        if a.name.startswith("juli_backend")
    ]
    assert imported, "the reader imports the model"
    assert [m for m in imported if not m.startswith(allowed)] == []
