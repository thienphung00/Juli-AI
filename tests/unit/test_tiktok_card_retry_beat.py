"""Q187 (owner 2026-12-20): the TikTok card beat is hourly and retry-only.

The hourly beat does the start-time writes and the write retries, so a due start still fires
when no ingest came; the close rules (quá hạn, the 7- and 14-day closes) and the stored API
fields run in the full tick, the card step of the shop's chain. Synthetic shop (SQLite).
"""

from __future__ import annotations

import uuid
from datetime import date, datetime
from decimal import Decimal

import pytest
from sqlalchemy import text

from juli_backend.models.models import Product, Shop, User
from juli_backend.services.tiktok_cards import fleet, jobs
from juli_backend.workers.tasks import tiktok_card_lifecycle as task_module
from tests.unit.test_r2_shop_chain import _SessionFactory
from tests.unit.test_tiktok_cards_lifecycle import (
    APPROVED_AT,
    FakeReadBack,
    _approved,
    _end_run,
    _life,
)


@pytest.fixture(autouse=True)
async def _no_partial_index(session):
    """As in test_tiktok_cards_lifecycle: SQLite builds the active-run index unconditionally."""
    await session.execute(text("DROP INDEX IF EXISTS uq_workflow_runs_active_shop_product"))


@pytest.fixture
async def shop(session, user_id):
    """Owned here: importing a fixture by its name needs suppressions the ratchet refuses."""
    user = User(id=user_id, phone=f"+8491{uuid.uuid4().int % 10_000_000:07d}")
    s = Shop(id=uuid.uuid4(), user_id=user_id, shop_name="Retry beat test shop")
    session.add_all([user, s])
    await session.flush()
    return s


@pytest.fixture
async def product(session, shop):
    p = Product(
        id=uuid.uuid4(),
        shop_id=shop.id,
        tiktok_product_id="tt-life-1",
        name="Synthetic product",
        status="active",
        revenue=Decimal("10.00"),
        update_time=APPROVED_AT,
    )
    session.add(p)
    await session.flush()
    return p


async def test_a_due_start_time_write_fires_from_the_retry_beat_with_no_ingest(
    session, shop, product
):
    card, run = await _approved(session, shop, product, planned_start=date(2026, 12, 12))
    await session.commit()
    enqueued = []
    moment = datetime(2026, 12, 11, 17, 14)  # 00:14 VN on 12/12, the hourly beat's minute
    result = await fleet.run_one(
        _SessionFactory(session),
        shop.id,
        now=moment,
        read_back=FakeReadBack(False),
        enqueue=enqueued.append,
        retry_only=True,
    )
    assert result.enqueue == [run.id] and enqueued == [run.id]
    assert run.status == "queued"
    assert _life(card)["api_state"] == "executing"


async def test_the_retry_beat_runs_no_close_rule(session, shop, product):
    card, run = await _approved(session, shop, product)
    await _end_run(session, run, "cancelled")
    # 06:30 VN on 18/12, a day after the planned end: the full tick would turn it quá hạn
    late = datetime(2026, 12, 17, 23, 30)
    beat = await jobs.tick(
        session, shop.id, now=late, read_back=FakeReadBack(False), retry_only=True
    )
    assert (beat.overdue, beat.closed_inconclusive, beat.closed_finished) == (0, 0, 0)
    assert "overdue_since" not in _life(card)
    full = await jobs.tick(session, shop.id, now=late, read_back=FakeReadBack(False))
    assert full.overdue == 1


def test_the_beat_task_runs_the_fleet_retry_only(monkeypatch):
    seen = {}

    async def run_all(factory, **kw):
        seen.update(kw)
        return fleet.FleetSummary(shops=2, failed=0, enqueued=1)

    monkeypatch.setattr(task_module.fleet, "run_all", run_all)
    monkeypatch.setattr(
        "juli_backend.database.database.ensure_worker_session_factory", lambda url: object()
    )
    monkeypatch.setattr(task_module, "get_async_database_url", lambda: "sqlite://")
    out = task_module.tiktok_card_retry()
    assert seen["retry_only"] is True
    assert out == {"shops": 2, "failed": 0, "enqueued": 1}


async def _other_shop(session, *, active: bool):
    """A second TikTok shop with its own product, owned by its own user."""
    owner = User(id=uuid.uuid4(), phone=f"+8492{uuid.uuid4().int % 10_000_000:07d}")
    other = Shop(id=uuid.uuid4(), user_id=owner.id, shop_name="Second retry shop", is_active=active)
    session.add_all([owner, other])
    await session.flush()
    prod = Product(
        id=uuid.uuid4(),
        shop_id=other.id,
        tiktok_product_id="tt-life-2",
        name="Second product",
        status="active",
        revenue=Decimal("10.00"),
        update_time=APPROVED_AT,
    )
    session.add(prod)
    await session.flush()
    return other, prod


async def test_the_retry_beat_writes_nothing_for_an_inactive_shop(session, shop, product):
    """Owner 2026-12-20: no start-time write and no retry for a shop that is not active; an
    active shop's due start still fires. Closing the inactive shop's cards is the 02:00 job."""
    card, run = await _approved(session, shop, product, planned_start=date(2026, 12, 12))
    off, off_product = await _other_shop(session, active=False)
    off_card, off_run = await _approved(session, off, off_product, planned_start=date(2026, 12, 12))
    await session.commit()
    enqueued: list[uuid.UUID] = []
    moment = datetime(2026, 12, 11, 17, 14)
    summary = await fleet.run_all(
        _SessionFactory(session),
        now=moment,
        read_back=FakeReadBack(False),
        enqueue=enqueued.append,
        retry_only=True,
    )
    assert enqueued == [run.id]
    assert summary.shops == 1 and summary.enqueued == 1
    assert run.status == "queued"
    assert _life(card)["api_state"] == "executing"
    assert off_run.status != "queued"
    assert _life(off_card).get("api_state") != "executing"


async def test_the_full_fleet_tick_keeps_its_shop_list(session, shop, product):
    """The full tick's own list is unchanged (the manual run; the chain goes shop by shop)."""
    off, off_product = await _other_shop(session, active=False)
    await _approved(session, off, off_product, planned_start=date(2026, 12, 12))
    await session.commit()
    summary = await fleet.run_all(
        _SessionFactory(session),
        now=datetime(2026, 12, 11, 17, 14),
        read_back=FakeReadBack(False),
        enqueue=lambda run_id: None,
    )
    assert summary.shops == 2
