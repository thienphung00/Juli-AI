"""D420 F4 on real Postgres: the card row lock (``SELECT ... FOR UPDATE``) serialises the
start-time tick and ``mark_executed`` across two connections.

Each racer runs in its own session on its own connection and commits. Whatever the order, the
card ends executed, its run is cancelled before any worker takes it, and no write is recorded.
The ordered tests hold one side's lock and prove the other side waits for it. Synthetic data only.
"""

from __future__ import annotations

import asyncio
import json
import uuid
from datetime import date, datetime
from decimal import Decimal

import pytest
from sqlalchemy import delete, func, or_, select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from sqlalchemy.pool import NullPool

from juli_backend.core.config.runtime import async_database_url
from juli_backend.database.database import Base
from juli_backend.models.models import ActionCard, Product, Shop, ToolExecution, User
from juli_backend.models.models import WorkflowRun as WorkflowRunRow
from juli_backend.services import tiktok_cards
from juli_backend.services.agent import approval as approval_module
from juli_backend.services.tiktok_cards import jobs
from tests.support.postgres import database_url, requires_postgres

pytestmark = requires_postgres

APPROVED_AT = datetime(2026, 12, 10, 3, 0)
PLANNED = date(2026, 12, 12)
START_TICK = datetime(2026, 12, 11, 17, 0)  # 00:00 VN on the planned start day
EXECUTED_AT = datetime(2026, 12, 11, 9, 0)
WAIT = 0.5


class NeverReads:
    async def verdict(self, session, shop_id, execution) -> str:
        raise AssertionError("the race must not reach a read-back")


@pytest.fixture
async def factory():
    engine = create_async_engine(async_database_url(database_url()), poolclass=NullPool)
    try:
        yield async_sessionmaker(engine, expire_on_commit=False)
    finally:
        await engine.dispose()


@pytest.fixture
async def seeded(factory):
    """A shop with one approved api card whose write is parked until ``PLANNED``."""
    user_id, shop_id = uuid.uuid4(), uuid.uuid4()
    async with factory() as s:
        s.add(User(id=user_id, phone=f"+8491{uuid.uuid4().int % 10_000_000:07d}"))
        s.add(Shop(id=shop_id, user_id=user_id, shop_name="Lock race shop"))
        await s.flush()
        product = Product(
            id=uuid.uuid4(),
            shop_id=shop_id,
            tiktok_product_id=f"tt-race-{uuid.uuid4().hex[:8]}",
            name="Synthetic product",
            status="active",
            revenue=Decimal("10.00"),
            update_time=APPROVED_AT,
        )
        card = ActionCard(
            id=uuid.uuid4(),
            shop_id=shop_id,
            workflow_key="optimize_product_2",
            subject_type="product",
            subject_id=str(product.id),
            priority=1,
            severity="high",
            title="Synthetic card",
            description="Synthetic reason.",
            recommendation_payload="{}",
            status="active",
            computed_at=APPROVED_AT,
        )
        s.add_all([product, card])
        await s.flush()
        result = await approval_module.approve_action_card(
            s,
            shop_id=shop_id,
            action_card_id=card.id,
            approved_by_user_id=user_id,
            now=lambda: APPROVED_AT,
            planned_start=PLANNED,
        )
        await s.commit()
    run_id = result.run_id
    yield shop_id, card.id, run_id
    async with factory() as s:
        # every row the approval, tick and mark_executed wrote for this shop, children first
        keys = {"shop_id": [shop_id], "action_card_id": [card.id], "workflow_run_id": [run_id]}
        for table in reversed(Base.metadata.sorted_tables):
            hits = [table.c[k].in_(v) for k, v in keys.items() if k in table.c]
            if hits and table.name != "shops":
                await s.execute(delete(table).where(or_(*hits)))
        await s.execute(delete(Shop).where(Shop.id == shop_id))
        await s.execute(delete(User).where(User.id == user_id))
        await s.commit()


async def _tick(factory, shop_id, *, hold: asyncio.Event | None = None):
    async with factory() as s:
        result = await jobs.tick(s, shop_id, now=START_TICK, read_back=NeverReads())
        if hold is not None:
            await hold.wait()
        await s.commit()
        return result


async def _mark(factory, shop_id, card_id, *, hold: asyncio.Event | None = None):
    async with factory() as s:
        await tiktok_cards.mark_executed(
            s, shop_id, card_id, executed_at=EXECUTED_AT, now=START_TICK
        )
        if hold is not None:
            await hold.wait()
        await s.commit()


async def _final(factory, shop_id, card_id, run_id):
    async with factory() as s:
        card = await s.get(ActionCard, card_id)
        run = await s.get(WorkflowRunRow, run_id)
        writes = await s.scalar(
            select(func.count()).select_from(ToolExecution).where(ToolExecution.shop_id == shop_id)
        )
    life = json.loads(card.metadata_json or "{}").get("lifecycle", {})
    return life, run.status, writes


def _assert_one_outcome(result, life, run_status, writes, run_id):
    started = run_id in result.enqueue
    # exactly one of: the tick started the write and mark_executed then cancelled it before a
    # worker took it, or mark_executed won and the tick never started it
    assert result.started == (1 if started else 0)
    assert life.get("executed_at", "").startswith("2026-12-11T09:00")
    assert run_status == "cancelled"
    assert writes == 0


async def test_mark_executed_waits_for_the_ticks_lock_then_cancels_the_started_write(
    factory, seeded
):
    shop_id, card_id, run_id = seeded
    release = asyncio.Event()
    tick = asyncio.create_task(_tick(factory, shop_id, hold=release))
    await asyncio.sleep(WAIT)
    mark = asyncio.create_task(_mark(factory, shop_id, card_id))
    await asyncio.sleep(WAIT)
    assert not mark.done(), "mark_executed did not wait for the tick's row lock"
    release.set()
    result = await tick
    await mark
    assert run_id in result.enqueue
    _assert_one_outcome(result, *await _final(factory, shop_id, card_id, run_id), run_id)


async def test_the_tick_waits_for_mark_executed_and_starts_nothing(factory, seeded):
    shop_id, card_id, run_id = seeded
    release = asyncio.Event()
    mark = asyncio.create_task(_mark(factory, shop_id, card_id, hold=release))
    await asyncio.sleep(WAIT)
    tick = asyncio.create_task(_tick(factory, shop_id))
    await asyncio.sleep(WAIT)
    assert not tick.done(), "the tick did not wait for mark_executed's row lock"
    release.set()
    await mark
    result = await tick
    assert result.enqueue == [] and result.started == 0
    _assert_one_outcome(result, *await _final(factory, shop_id, card_id, run_id), run_id)


@pytest.mark.parametrize("attempt", range(5))
async def test_a_free_race_has_exactly_one_outcome(factory, seeded, attempt):
    shop_id, card_id, run_id = seeded
    result, _ = await asyncio.gather(_tick(factory, shop_id), _mark(factory, shop_id, card_id))
    life, run_status, writes = await _final(factory, shop_id, card_id, run_id)
    # whichever side won, the tick started this card's run at most once and nothing was written
    assert result.enqueue in ([], [run_id])
    assert result.started == len(result.enqueue)
    assert life["executed_at"].startswith("2026-12-11T09:00")
    assert run_status == "cancelled"
    assert writes == 0
    _assert_one_outcome(result, life, run_status, writes, run_id)
