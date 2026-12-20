"""R1-S1 (D470, R1.S6): an edited ``sale_calendar`` row reaches all three callers, no deploy.

Each caller reads the table once per run (``facts.calendar.refresh``): Chat per ask (within the
refresh window), the diagnosis build and the stock-alert job on every run (``force``), the
plan-stock route and the Kế hoạch export through ``refresh_or_base`` (the lifecycle sweep reads no
sale day). The
seeded rows equal the base rules (the golden table holds with them loaded); the owner moves the
March payday from the 25th to the 24th, and each caller's next run answers the 24th. Synthetic
data only (SQLite)."""

from __future__ import annotations

import asyncio
import uuid
from datetime import date
from typing import Any, cast

import pytest
from sqlalchemy import update
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from juli_backend.facts import calendar
from juli_backend.models.sale_calendar import SaleCalendarEntry
from juli_backend.orm_base import Base

MOVED_FROM, MOVED_TO = date(2026, 3, 25), date(2026, 3, 24)
#: a port the stubbed run never touches
_PORT: Any = object()


@pytest.fixture(autouse=True)
def _fresh_calendar():
    calendar.reset()
    yield
    calendar.reset()


class _Stop(Exception):
    """Ends a caller's run right after it asked the calendar."""


async def _seeded_then_edited() -> Any:
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all, tables=[SaleCalendarEntry.__table__])
    factory = async_sessionmaker(engine, expire_on_commit=False)
    async with factory() as session:
        await calendar.ensure_base_rows(session, (2026,))
        await session.commit()
        # the seeded rows answer as the base rules (golden: the 25th is a sale day)
        seeded = await calendar.load(session)
        assert seeded.is_sale_day("shopee", MOVED_FROM)
        assert not seeded.is_sale_day("shopee", MOVED_TO)
        # the owner's edit (the read-reviewed UPDATE of the report, here through the ORM)
        await session.execute(
            update(SaleCalendarEntry)
            .where(
                SaleCalendarEntry.platform == "shopee",
                SaleCalendarEntry.kind == "payday",
                SaleCalendarEntry.start_day == MOVED_FROM,
            )
            .values(start_day=MOVED_TO, end_day=MOVED_TO, peak_day=MOVED_TO)
        )
        await session.commit()
    # a process that read the table before the edit (stale snapshot, read long ago)
    calendar.install(calendar.CalendarSnapshot(seeded.spans), read_at=-1e9)
    assert calendar.is_sale_day("shopee", MOVED_FROM)
    return engine, factory


def test_chat_reads_the_edited_row(monkeypatch) -> None:
    from juli_backend.services.analytics_agent import engine as chat
    from juli_backend.services.analytics_agent import windows
    from juli_backend.services.analytics_agent.types import AskRequest

    seen: list[list[date]] = []

    async def _run(*_a: Any, **_k: Any) -> None:
        seen.append(windows.campaign_days(date(2026, 3, 20), date(2026, 3, 31)))

    monkeypatch.setattr(chat, "_run", _run)

    class _Sink:
        async def emit(self, _event: dict[str, Any]) -> None:
            return None

    async def scenario() -> None:
        engine, factory = await _seeded_then_edited()
        await chat.run(
            AskRequest(shop_id=uuid.uuid4(), platform="shopee", template="weekly"),
            read_session_factory=factory,
            llm=_PORT,
            jev=_PORT,
            sink=_Sink(),
            labels=_PORT,
        )
        await engine.dispose()

    asyncio.run(scenario())
    assert seen == [[MOVED_TO]]


def test_chat_ask_survives_a_failed_calendar_read(monkeypatch, caplog) -> None:
    from sqlalchemy.exc import OperationalError

    from juli_backend.services.analytics_agent import engine as chat

    class _Broken:
        async def __aenter__(self) -> Any:
            raise OperationalError("SELECT", {}, Exception("no table"))

        async def __aexit__(self, *_a: Any) -> None:
            return None

    asyncio.run(chat._refresh_sale_calendar(lambda: _Broken()))
    assert calendar.current() is calendar.EMPTY  # the base rules answer
    assert [r.error_type for r in caplog.records if r.getMessage() == "sale_calendar_read_failed"]
    assert asyncio.run(chat._refresh_sale_calendar(None)) is None


def test_diagnosis_build_reads_the_edited_row(monkeypatch) -> None:
    from juli_backend.services.shop_diagnosis import timeline
    from juli_backend.services.shop_diagnosis_daily import job

    seen: list[list[date]] = []

    async def _plan(*_a: Any, **_k: Any) -> Any:
        class _P:
            end = date(2026, 3, 31)
            config = None
            shop_key = "k"

        return _P()

    def _fetch_and_build(*_a: Any, **_k: Any) -> Any:
        days = [date(2026, 3, d) for d in range(20, 32)]
        seen.append(timeline.sale_days(days))
        raise _Stop

    monkeypatch.setattr(job, "_plan", _plan)
    monkeypatch.setattr(job, "_fetch_and_build", _fetch_and_build)

    async def scenario() -> None:
        engine, factory = await _seeded_then_edited()
        try:
            with pytest.raises(_Stop):
                await job.build_and_store_shop_diagnosis(
                    session_factory=factory,
                    shop_id=uuid.uuid4(),
                    app_key="k",
                    app_secret="s",
                    create_resources=lambda _config: object(),
                )
        finally:
            await engine.dispose()

    asyncio.run(scenario())
    assert seen == [[MOVED_TO]]


def test_stock_alert_job_reads_the_edited_row(monkeypatch) -> None:
    from juli_backend.domains.stock_alert.email import job
    from juli_backend.domains.stock_alert.services import forecast
    from juli_backend.services.ops import overview

    seen: list[tuple[bool, bool]] = []

    class _Listing:
        shop_id = uuid.uuid4()
        platform = "shopee"

    async def _shops(_session: Any) -> list[Any]:
        return [_Listing()]

    async def _run_shop(*_a: Any, **_k: Any) -> Any:
        seen.append((forecast.is_sale_day(MOVED_TO), forecast.is_sale_day(date(2026, 3, 26))))
        raise _Stop

    monkeypatch.setattr(overview, "list_shops", _shops)
    monkeypatch.setattr(job, "run_shop", _run_shop)

    async def scenario() -> Any:
        engine, factory = await _seeded_then_edited()
        try:
            return await job.run_all(factory)
        finally:
            await engine.dispose()

    summary = asyncio.run(scenario())
    # the 24th is a sale day; the 26th is no longer the spill day of a 25th
    assert seen == [(True, False)]
    assert (summary.shops, summary.failed) == (1, 1)  # _Stop counted as the shop's failure


def test_plan_stock_route_reads_the_edited_row(monkeypatch) -> None:
    from juli_backend.api.routes import demo_shopee_reco_plan as route
    from juli_backend.domains.stock_alert.services import forecast
    from juli_backend.services.stock_alert import restock

    seen: list[tuple[bool, bool]] = []

    async def _plan_stock(*_a: Any, **_k: Any) -> Any:
        seen.append((forecast.is_sale_day(MOVED_TO), forecast.is_sale_day(MOVED_FROM)))
        return {"ok": True}

    monkeypatch.setattr(restock, "plan_stock", _plan_stock)

    class _Shop:
        id = uuid.uuid4()

    async def scenario() -> None:
        engine, factory = await _seeded_then_edited()
        try:
            async with factory() as session:
                await route.get_plan_stock(shop=cast(Any, _Shop()), session=session)
        finally:
            await engine.dispose()

    asyncio.run(scenario())
    assert seen == [(True, True)]  # the 24th (moved) and the 25th (spill day) both count


def test_export_stock_rows_read_the_edited_row(monkeypatch) -> None:
    from datetime import UTC, datetime

    from juli_backend.domains.stock_alert.services import forecast
    from juli_backend.services.exports import collect
    from juli_backend.services.stock_alert import restock

    seen: list[tuple[bool, bool]] = []

    async def _shop_needs(*_a: Any, **_k: Any) -> Any:
        seen.append((forecast.is_sale_day(MOVED_TO), forecast.is_sale_day(MOVED_FROM)))
        raise _Stop

    monkeypatch.setattr(restock, "shop_needs", _shop_needs)

    async def scenario() -> None:
        engine, factory = await _seeded_then_edited()
        try:
            async with factory() as session:
                with pytest.raises(_Stop):
                    await collect.stock_rows_of(
                        session,
                        uuid.uuid4(),
                        shop="s",
                        platform="shopee",
                        now=datetime(2026, 3, 20, tzinfo=UTC),
                    )
        finally:
            await engine.dispose()

    asyncio.run(scenario())
    assert seen == [(True, True)]


def test_stock_tab_route_reads_the_edited_row(monkeypatch) -> None:
    from datetime import UTC, datetime

    from juli_backend.domains.stock_alert.api import demo_stock_alert as route
    from juli_backend.domains.stock_alert.services import data, forecast, settings

    seen: list[tuple[bool, bool]] = []

    async def _load_settings(*_a: Any, **_k: Any) -> Any:
        return object()

    async def _load_states(*_a: Any, **_k: Any) -> Any:
        seen.append((forecast.is_sale_day(MOVED_TO), forecast.is_sale_day(MOVED_FROM)))
        raise _Stop

    monkeypatch.setattr(settings, "load_settings", _load_settings)
    monkeypatch.setattr(data, "load_states", _load_states)
    monkeypatch.setattr(route, "_now", lambda: datetime(2026, 3, 20, tzinfo=UTC))

    class _Shop:
        id = uuid.uuid4()

    async def scenario() -> None:
        engine, factory = await _seeded_then_edited()
        try:
            async with factory() as session:
                with pytest.raises(_Stop):
                    await route.stock_list(shop=cast(Any, _Shop()), session=session)
        finally:
            await engine.dispose()

    asyncio.run(scenario())
    assert seen == [(True, True)]


def test_export_sku_rows_read_the_edited_row(monkeypatch) -> None:
    from datetime import UTC, datetime

    from juli_backend.domains.stock_alert.services import forecast
    from juli_backend.services.exports import collect

    seen: list[tuple[bool, bool]] = []

    async def _load_states(*_a: Any, **_k: Any) -> Any:
        seen.append((forecast.is_sale_day(MOVED_TO), forecast.is_sale_day(MOVED_FROM)))
        return [], None

    monkeypatch.setattr(collect.stock_data, "load_states", _load_states)

    async def scenario() -> None:
        engine, factory = await _seeded_then_edited()
        try:
            async with factory() as session:
                await collect._stock_facts(session, uuid.uuid4(), datetime(2026, 3, 20, tzinfo=UTC))
        finally:
            await engine.dispose()

    asyncio.run(scenario())
    assert seen == [(True, True)]


def test_a_fresh_cache_makes_no_database_call() -> None:
    """m1: within the refresh window ``refresh_or_base`` returns before it opens a savepoint."""
    import time

    calendar.install(calendar.EMPTY, read_at=time.monotonic())

    class _NoDb:
        def begin_nested(self) -> Any:
            raise AssertionError("opened a savepoint on a fresh cache")

    asyncio.run(calendar.refresh_or_base(cast(Any, _NoDb())))


def test_failed_read_falls_back_to_the_base_rules_for_any_read_error(caplog) -> None:
    """One helper for every reader: a driver, OS or timeout error is logged, never raised."""
    from sqlalchemy.exc import OperationalError

    class _Fails:
        def __init__(self, exc: BaseException) -> None:
            self.exc = exc

        async def __aenter__(self) -> Any:
            raise self.exc

        async def __aexit__(self, *_a: Any) -> None:
            return None

    for exc in (OperationalError("SELECT", {}, Exception("x")), OSError("down"), TimeoutError()):

        def _factory(e: BaseException = exc) -> _Fails:
            return _Fails(e)

        asyncio.run(calendar.refresh_or_base_from(_factory))
    types = [r.error_type for r in caplog.records if r.getMessage() == "sale_calendar_read_failed"]
    assert types == ["OperationalError", "OSError", "TimeoutError"]
    assert calendar.current() is calendar.EMPTY
