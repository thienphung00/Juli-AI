"""R1-S1 (D470, D487 Q-D): the daily sale-calendar check.

A spike = shop GMV > 3.0x the median of the trailing 28 non-sale days, with at least 14 baseline
days, on a day the calendar does not list; each run checks ONE day (3 days back), so a day is
logged by one day's run only; a re-run writes nothing and logs the same line; the run never
installs its calendar process-wide. Synthetic data only."""

from __future__ import annotations

import asyncio
import logging
import uuid
from datetime import date, timedelta
from decimal import Decimal

import pytest
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from juli_backend.facts import calendar
from juli_backend.models.sale_calendar import SaleCalendarEntry
from juli_backend.models.shopee_metrics import ShopeeShopMetricsDaily
from juli_backend.orm_base import Base
from juli_backend.services import sale_calendar_check as check

TODAY = date(2026, 3, 13)
LAST = TODAY - timedelta(days=1)
SPIKE_DAY = date(2026, 3, 10)  # the day TODAY's run checks


@pytest.fixture(autouse=True)
def _fresh_calendar():
    calendar.reset()
    yield
    calendar.reset()


def _flat(first: date, last: date, gmv: int = 100) -> dict[date, Decimal]:
    return {first + timedelta(days=i): Decimal(gmv) for i in range((last - first).days + 1)}


def test_spike_check_flags_unlisted_day() -> None:
    gmv = _flat(date(2026, 1, 20), LAST)
    gmv[SPIKE_DAY] = Decimal(500)  # not a sale day: flagged
    gmv[date(2026, 3, 3)] = Decimal(900)  # 3.3, a double day: listed, never flagged
    gmv[date(2026, 2, 25)] = Decimal(10_000)  # a sale day: kept out of every baseline
    assert check.check_day(TODAY) == SPIKE_DAY
    spike = check.find_spike(gmv, platform="shopee", day=SPIKE_DAY, snapshot=calendar.EMPTY)
    # 28 days before 3.10 hold 3 sale days (2.15, 2.25, 3.3): 25 baseline days
    assert spike == check.Spike(SPIKE_DAY, 5.0, 25)
    one_day = date(2026, 3, 3)
    assert check.find_spike(gmv, platform="shopee", day=one_day, snapshot=calendar.EMPTY) is None
    # exactly 3x is not a spike
    gmv[SPIKE_DAY] = Decimal(300)
    assert check.find_spike(gmv, platform="shopee", day=SPIKE_DAY, snapshot=calendar.EMPTY) is None
    # once the owner lists the day, it is no spike
    gmv[SPIKE_DAY] = Decimal(500)
    listed = calendar.CalendarSnapshot(
        list(calendar.base_spans("shopee", 2026))
        + [calendar.SaleSpan("shopee", "x", "other", SPIKE_DAY, SPIKE_DAY, None, "owner")]
    )
    assert check.find_spike(gmv, platform="shopee", day=SPIKE_DAY, snapshot=listed) is None


def test_spike_check_needs_14_baseline_days_and_a_median() -> None:
    gmv = _flat(SPIKE_DAY - timedelta(days=13), LAST)  # 13 days before 3.10, two sale days
    gmv[SPIKE_DAY] = Decimal(500)
    assert check.find_spike(gmv, platform="shopee", day=SPIKE_DAY, snapshot=calendar.EMPTY) is None
    zero = _flat(date(2026, 1, 20), LAST, gmv=0)
    zero[SPIKE_DAY] = Decimal(500)
    assert check.find_spike(zero, platform="shopee", day=SPIKE_DAY, snapshot=calendar.EMPTY) is None


def _db():
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    tables = [SaleCalendarEntry.__table__, ShopeeShopMetricsDaily.__table__]

    async def setup() -> None:
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all, tables=tables)

    return engine, setup


def _rows(shop_id: uuid.UUID) -> list[ShopeeShopMetricsDaily]:
    out = []
    for day, value in _flat(date(2026, 1, 20), LAST).items():
        out.append(
            ShopeeShopMetricsDaily(
                shop_id=shop_id,
                day=day,
                order_type="confirmed",
                gmv=Decimal(500) if day == SPIKE_DAY else value,
                complete=True,
            )
        )
    # edge cases from the shape probe: a NULL GMV day and an incomplete day, both skipped
    out.append(
        ShopeeShopMetricsDaily(
            shop_id=shop_id,
            day=date(2026, 3, 8),
            order_type="placed",
            gmv=Decimal(9999),
            complete=True,
        )
    )
    for r in out:
        if r.day == date(2026, 3, 6):
            r.gmv = None
        if r.day == date(2026, 3, 7):
            r.gmv, r.complete = Decimal(9999), False
    return out


def test_stored_gmv_skips_null_and_incomplete_days() -> None:
    async def scenario() -> None:
        engine, setup = _db()
        await setup()
        shop = uuid.uuid4()
        factory = async_sessionmaker(engine, expire_on_commit=False)
        async with factory() as session:
            session.add_all(_rows(shop))
            await session.commit()
            first, last = check.window(TODAY)
            got = await check.stored_gmv(session, shop, first=first, last=last)
        assert date(2026, 3, 6) not in got and date(2026, 3, 7) not in got
        assert got[date(2026, 3, 8)] == Decimal(100)  # the confirmed row, not "placed"
        assert (min(got), max(got)) == (first, last) == (date(2026, 2, 10), SPIKE_DAY)
        await engine.dispose()

    asyncio.run(scenario())


def test_spike_check_idempotent(monkeypatch, caplog) -> None:
    from juli_backend.services.ops import overview

    shop = uuid.uuid4()

    class _Listing:
        shop_id = shop
        platform = "shopee"

    async def _shops(_session):
        return [_Listing()]

    monkeypatch.setattr(overview, "list_shops", _shops)

    async def scenario() -> tuple[list[dict], list[dict], int, int, dict]:
        engine, setup = _db()
        await setup()
        factory = async_sessionmaker(engine, expire_on_commit=False)
        async with factory() as session:
            session.add_all(_rows(shop))
            await session.commit()
        first = await check.run_all(factory, today=TODAY)
        async with factory() as session:
            seeded = await session.scalar(select(func.count()).select_from(SaleCalendarEntry))
        second = await check.run_all(factory, today=TODAY)
        next_day = await check.run_all(factory, today=TODAY + timedelta(days=1))
        async with factory() as session:
            again = await session.scalar(select(func.count()).select_from(SaleCalendarEntry))
            metric_rows = await session.scalar(
                select(func.count()).select_from(ShopeeShopMetricsDaily)
            )
        await engine.dispose()
        assert metric_rows == len(_rows(shop))
        return [first], [second], seeded, again, next_day

    with caplog.at_level(logging.WARNING, logger=check.__name__):
        (first,), (second,), seeded, again, next_day = asyncio.run(scenario())
    # 2026 + 2027 for both platforms (TikTok 2026: 38 rows) on the first run, none on the second
    assert (first["seeded"], second["seeded"], seeded, again) == (146, 0, 146, 146)
    assert first["spikes"] == second["spikes"] == 1 and first["failed"] == 0
    assert (next_day["spikes"], next_day["failed"]) == (0, 0)  # 3.11 is checked, 3.10 never again
    lines = [r for r in caplog.records if r.getMessage() == check.LOG_EVENT]
    # baseline: 28 days, minus 3 sale days, minus the NULL (3.6) and incomplete (3.7) days
    assert [(r.shop_id, r.day, r.ratio, r.baseline_days, r.platform) for r in lines] == [
        (str(shop), "2026-03-10", 5.0, 23, "shopee")
    ] * 2
    assert not hasattr(lines[0], "gmv")
    # the run kept its calendar to itself: this process still answers from the base rules
    assert calendar.current() is calendar.EMPTY
