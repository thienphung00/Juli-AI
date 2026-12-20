"""ETL-R2 verifier round (t1-r2-chain F1-F8): the chain's safety net and its edges.

F1 a KPI refusal in ``windows`` never stops the chain; F2 the catch-up runs the full chain
(full gold window) for every active shop every night; F3 the catch-up drains a stranded pending
list and the shop lock expires within an hour; F7 the catch-up and the event chains share the
per-shop lock; F4a the Connector's daily-run tick goes through the chain; F5 the sample loader
starts one chain after its load; F6 every step lands its cache bumps; F8 each step run twice
writes no second row. Synthetic shops only (SQLite).
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from sqlalchemy import func, select

from juli_backend.models.ops import OpsAuditLog
from juli_backend.services.ingest import events
from juli_backend.workers import shop_chain
from juli_backend.workers.tasks import shop_chain as chain_tasks
from tests.unit.test_r2_shop_chain import (
    ORDER,
    FakeRedis,
    _event,
    _fns,
    _SessionFactory,
    _shop,
)

NIGHT = datetime(2026, 11, 20, 19, 0, tzinfo=UTC)  # 02:00 VN on 21/11


@pytest.fixture
def started(monkeypatch):
    got: list[dict[str, Any]] = []
    monkeypatch.setattr(chain_tasks, "start_chain", got.append)
    return got


# -- F1 --------------------------------------------------------------------------------------


@pytest.mark.parametrize("where", ["landed_since_last_run", "inputs_unchanged"])
async def test_a_kpi_refusal_in_the_windows_step_lets_the_rest_of_the_chain_run(
    session, monkeypatch, where
):
    from juli_backend.services import shopee_kpi_daily
    from juli_backend.services.shopee_kpi import job

    shop = uuid.uuid4()

    async def contracts(_session):
        return [shop]

    async def landed(_session, _shop_id):
        return True

    async def unchanged(_session, _shop_id):
        return False

    async def refuse(_session, _shop_id):
        raise job.NoMetrics("no confirmed metrics")

    monkeypatch.setattr(shopee_kpi_daily, "contract_shop_ids", contracts)
    monkeypatch.setattr(shopee_kpi_daily, "landed_since_last_run", landed)
    monkeypatch.setattr(shopee_kpi_daily, "inputs_unchanged", unchanged)
    monkeypatch.setattr(shopee_kpi_daily, where, refuse)
    ran: list[tuple[str, str]] = []
    fns = _fns(ran)
    fns["windows"] = shop_chain.STEP_FNS["windows"]
    ctx = shop_chain.new_context(shop, "shopee", events=[_event(shop)])
    await shop_chain.run_inline(_SessionFactory(session), ctx, step_fns=fns)
    assert [name for _, name in ran] == [n for n in ORDER if n != "windows"]


# -- F2 --------------------------------------------------------------------------------------


async def _run_row(session, shop_id, at: datetime) -> None:
    from juli_backend.services.ops import audit

    await audit.record(
        session,
        audit.SYSTEM_ACTOR,
        shop_chain.RUN_ACTION,
        shop_id=shop_id,
        after={"run_id": str(uuid.uuid4()), "steps": {}},
        at=at,
    )
    await session.flush()


async def test_every_active_shop_gets_the_full_chain_every_night(session):
    ran_today = await _shop(session)
    no_run = await _shop(session)
    await _run_row(session, ran_today.id, datetime(2026, 11, 20, 9, 0))  # 16:00 VN on 20/11
    plan = {shop: mode for shop, _, mode in await shop_chain.catchup_plan(session, now=NIGHT)}
    assert plan[ran_today.id] == plan[no_run.id] == shop_chain.MODE_CATCHUP
    assert not hasattr(shop_chain, "MODE_LIGHT")


async def test_a_lost_event_day_of_a_shop_that_ran_is_rebuilt_that_night(session, monkeypatch):
    """The shop ran at 16:00 VN; a later post's event was lost (its day never marked outdated).
    The catch-up's gold step rebuilds the shop's whole 14-day window, so that day is rebuilt."""
    from juli_backend.services.shop_keywords import roles
    from juli_backend.services.shopee_analytics import nightly

    shop = await _shop(session)
    await _run_row(session, shop.id, datetime(2026, 11, 20, 9, 0))
    rebuilt: list[tuple[list[uuid.UUID], int]] = []

    async def no_roles(*args, **kwargs):
        return 0

    async def rebuild(factory, *, today, days, enumerate_fn):
        rebuilt.append((await enumerate_fn(None), days))
        return type("Report", (), {"failed": 0})()

    monkeypatch.setattr(roles, "assign_missing", no_roles)
    monkeypatch.setattr(nightly, "run_shopee_rebuild", rebuild)
    (mode,) = [m for s, _, m in await shop_chain.catchup_plan(session, now=NIGHT) if s == shop.id]
    ctx = shop_chain.new_context(shop.id, "shopee", mode=mode)
    await shop_chain.run_step("gold", _SessionFactory(session), ctx, now=NIGHT)
    assert rebuilt == [([shop.id], shop_chain.SHOPEE_WINDOW_DAYS)]


async def test_the_tiktok_catchup_rebuilds_the_full_window(monkeypatch):
    from juli_backend.workers.tasks import shop_ingestion

    calls: list[bool] = []

    async def rebuild_one(factory, shop_id, *, full, now=None):
        calls.append(full)
        return 0

    monkeypatch.setattr(shop_ingestion, "layer4_rebuild_one", rebuild_one)
    ctx = shop_chain.new_context(uuid.uuid4(), "tiktok", mode=shop_chain.MODE_CATCHUP)
    await shop_chain.run_step("gold", None, ctx, now=NIGHT)
    assert calls == [True]


# -- F3 / F7: the catch-up through the shop lock ----------------------------------------------


def test_the_shop_lock_expires_within_an_hour():
    assert chain_tasks.ARMED_TTL_SECONDS <= 3600


def test_a_stranded_list_behind_an_expired_lock_is_drained_by_the_catchup(started, monkeypatch):
    redis = FakeRedis()
    shop = uuid.uuid4()
    stranded = [
        _event(shop, stock_snapshot=True).to_json(),
        _event(shop, item_ids=("7",)).to_json(),
    ]
    redis.rpush(chain_tasks.pending_key(str(shop), "shopee"), *map(_dumps, stranded))
    # the armed key of the chain that queued them has expired: no key left
    out = chain_tasks.start_or_queue(str(shop), "shopee", [], client=redis, catchup=True)
    assert out == "started" and started[0]["mode"] == shop_chain.MODE_CATCHUP
    seen: list[dict[str, Any]] = []

    async def capture(name, factory, ctx, **kwargs):
        seen.append(ctx)
        return ctx

    monkeypatch.setattr(chain_tasks.shop_chain, "run_step", capture)
    monkeypatch.setattr(chain_tasks, "_factory", lambda: None)
    chain_tasks.run_step_sync("facts", started[0], client=redis)
    assert [e["item_ids"] for e in seen[0]["events"]] == [[], ["7"]]
    assert redis.llen(chain_tasks.pending_key(str(shop), "shopee")) == 0


def test_every_step_keeps_the_lock_of_a_live_chain(started, monkeypatch):
    redis = FakeRedis()
    shop = uuid.uuid4()
    chain_tasks.start_or_queue(str(shop), "shopee", [_event(shop).to_json()], client=redis)

    async def passthrough(name, factory, ctx, **kwargs):
        return ctx

    monkeypatch.setattr(chain_tasks.shop_chain, "run_step", passthrough)
    monkeypatch.setattr(chain_tasks, "_factory", lambda: None)
    chain_tasks.run_step_sync("gold", started[0], client=redis)
    assert redis.expired == [
        (chain_tasks.armed_key(str(shop), "shopee"), chain_tasks.ARMED_TTL_SECONDS)
    ]


def test_the_catchup_waits_for_a_running_event_chain(started):
    redis = FakeRedis()
    shop = str(uuid.uuid4())
    chain_tasks.start_or_queue(shop, "shopee", [_event(uuid.UUID(shop)).to_json()], client=redis)
    event_run = started[0]
    assert chain_tasks.start_or_queue(shop, "shopee", [], client=redis, catchup=True) == "queued"
    assert len(started) == 1  # never two chains of one shop at once
    chain_tasks.drain(shop, "shopee", client=redis)
    chain_tasks.release(event_run, client=redis)
    assert len(started) == 2 and started[1]["mode"] == shop_chain.MODE_CATCHUP


def test_an_event_waits_for_a_running_catchup_chain(started):
    redis = FakeRedis()
    shop = str(uuid.uuid4())
    chain_tasks.start_or_queue(shop, "shopee", [], client=redis, catchup=True)
    catchup_run = started[0]
    assert catchup_run["mode"] == shop_chain.MODE_CATCHUP
    event = _event(uuid.UUID(shop)).to_json()
    assert chain_tasks.start_or_queue(shop, "shopee", [event], client=redis) == "queued"
    assert len(started) == 1
    chain_tasks.release(catchup_run, client=redis)
    assert len(started) == 2 and started[1]["mode"] == shop_chain.MODE_EVENT


def test_the_catchup_task_arms_every_planned_shop_through_the_lock(monkeypatch):
    from juli_backend.workers.tasks import product_history, shop_ingestion

    a, b = uuid.uuid4(), uuid.uuid4()

    async def plan(now):
        return [(a, "shopee", shop_chain.MODE_CATCHUP), (b, "tiktok", shop_chain.MODE_CATCHUP)]

    armed: list[tuple[str, str, bool]] = []

    def arm(shop_id, platform, payload, *, client=None, catchup=False):
        armed.append((shop_id, platform, catchup))
        return "started"

    monkeypatch.setattr(chain_tasks, "_catchup", plan)
    monkeypatch.setattr(chain_tasks, "start_or_queue", arm)
    monkeypatch.setattr(chain_tasks, "start_chain", lambda ctx: pytest.fail("bypassed the lock"))
    monkeypatch.setattr(product_history.product_history_fanout, "delay", lambda: None)
    monkeypatch.setattr(shop_ingestion.shop_history_extend, "delay", lambda: None)
    chain_tasks.shop_chain_catchup()
    assert armed == [(str(a), "shopee", True), (str(b), "tiktok", True)]


def _dumps(item: dict[str, Any]) -> str:
    import json

    return json.dumps(item)


# -- F6 --------------------------------------------------------------------------------------


@pytest.mark.parametrize("step", ["facts", "measurement"])
async def test_the_step_lands_its_cache_bumps(monkeypatch, step):
    from juli_backend.services.kpi_cache import data_version

    flushed: list[int] = []

    async def flush():
        flushed.append(1)

    monkeypatch.setattr(data_version, "flush_pending", flush)
    shop = uuid.uuid4()
    ctx = shop_chain.new_context(shop, "shopee", events=[_event(shop)])
    await shop_chain.run_step(step, None, ctx, step_fns=_fns([]))
    assert flushed == [1]


# -- F4a -------------------------------------------------------------------------------------


def test_the_daily_run_tick_arms_the_shop_chain_not_the_card_task(monkeypatch):
    from juli_backend.api.routes import ingest_connector_ticks as ticks
    from juli_backend.workers.celery_app import celery_app

    sent: list[Any] = []
    monkeypatch.setattr(celery_app, "send_task", lambda *a, **k: sent.append(a))
    got: list[list[events.ShopIngested]] = []
    previous = events.set_dispatcher(got.append)
    try:
        shop = uuid.uuid4()
        ticks._enqueue_daily_cards(shop)
    finally:
        events.set_dispatcher(previous)
    assert sent == []
    assert [(e.shop_id, e.dataset, e.changed) for (e,) in got] == [(shop, events.SHOP_INPUTS, True)]


# -- F8: each step run twice writes no second row ---------------------------------------------


async def _count(session, model, **where) -> int:
    stmt = select(func.count()).select_from(model)
    for key, value in where.items():
        stmt = stmt.where(getattr(model, key) == value)
    return await session.scalar(stmt)


async def test_the_windows_step_run_twice_stores_one_forecast(session, monkeypatch):
    """The step asks the job's own guards before it writes; the guards' database behaviour is
    tested on Postgres (tests/integration/test_shopee_kpi_db.py)."""
    from juli_backend.services import shopee_kpi_daily
    from juli_backend.services.shopee_kpi import job

    shop = uuid.uuid4()
    stored: list[str] = []

    async def contracts(_session):
        return [shop]

    async def landed(_session, _shop_id):
        return not stored

    async def unchanged(_session, _shop_id):
        return "sha" in stored

    async def run(_session, _shop_id, *, now):
        stored.append("sha")

    monkeypatch.setattr(shopee_kpi_daily, "contract_shop_ids", contracts)
    monkeypatch.setattr(shopee_kpi_daily, "landed_since_last_run", landed)
    monkeypatch.setattr(shopee_kpi_daily, "inputs_unchanged", unchanged)
    monkeypatch.setattr(job, "run_shop_kpi", run)
    for _ in range(2):
        ctx = shop_chain.new_context(shop, "shopee", mode=shop_chain.MODE_CATCHUP)
        await shop_chain.run_step("windows", _SessionFactory(session), ctx, now=NIGHT)
    assert stored == ["sha"]


async def test_the_data_check_step_run_twice_writes_nothing(session):
    from tests.support.shopee_reco import seed_reco_shop

    seeded = await seed_reco_shop(session)
    await session.commit()
    before = await _count(session, OpsAuditLog)
    for _ in range(2):
        ctx = shop_chain.new_context(seeded.shop_id, "shopee", mode=shop_chain.MODE_CATCHUP)
        await shop_chain.run_step("data_check", _SessionFactory(session), ctx, now=NIGHT)
    assert await _count(session, OpsAuditLog) == before


async def test_the_cards_step_run_twice_adds_no_card(session, monkeypatch):
    from juli_backend.models.shop_proposals import ShopProposal
    from tests.support.shopee_reco import AS_OF, seed_reco_shop

    monkeypatch.setattr("juli_backend.services.forecast.triggers.clears_band", lambda *a: True)
    seeded = await seed_reco_shop(session)
    await session.commit()
    now = datetime(AS_OF.year, AS_OF.month, AS_OF.day, 3, 0, tzinfo=UTC) + timedelta(days=1)
    counts: list[int] = []
    for minutes in (0, 5):
        ctx = shop_chain.new_context(seeded.shop_id, "shopee", mode=shop_chain.MODE_CATCHUP)
        await shop_chain.run_step(
            "cards", _SessionFactory(session), ctx, now=now + timedelta(minutes=minutes)
        )
        counts.append(await _count(session, ShopProposal, shop_id=seeded.shop_id))
    assert counts[0] >= 1 and counts[1] == counts[0]


async def test_the_signals_step_uses_the_chain_clock(monkeypatch):
    """One clock per run: the reco refresh reads the chain's ``now``, not its own."""
    from juli_backend.services import shopee_reco_refresh

    seen: list[Any] = []

    async def refresh_one(factory, shop_id, reason, *, now=None):
        seen.append(now)
        return {}

    monkeypatch.setattr(shopee_reco_refresh, "refresh_one", refresh_one)
    ctx = shop_chain.new_context(uuid.uuid4(), "shopee", mode=shop_chain.MODE_CATCHUP)
    await shop_chain.run_step("signals", None, ctx, now=NIGHT)
    assert seen == [NIGHT.replace(tzinfo=None)]


async def test_the_measurement_step_run_twice_writes_one_set_of_results(session):
    from juli_backend.models.shop_proposals import ShopProposalResult
    from tests.unit import test_proposal_measurement as pm

    _, shop = await pm._shop(session)
    proposal = await pm._executed(session, shop, kind="voucher")
    pm._history(session, shop.id, post_days=3)
    await session.commit()
    now = pm.NOW.replace(tzinfo=UTC)
    counts: list[int] = []
    for hours in (0, 1):
        ctx = shop_chain.new_context(shop.id, "shopee", mode=shop_chain.MODE_CATCHUP)
        await shop_chain.run_step(
            "measurement", _SessionFactory(session), ctx, now=now + timedelta(hours=hours)
        )
        counts.append(await _count(session, ShopProposalResult, proposal_id=proposal.id))
    assert counts == [3, 3]


async def test_the_record_step_run_twice_writes_one_run_row(session):
    _, tiktok = await _tiktok(session)
    ctx = shop_chain.new_context(tiktok.id, "tiktok")
    for minutes in (0, 5):
        await shop_chain.run_step(
            "record",
            _SessionFactory(session),
            dict(ctx, steps=dict(ctx["steps"])),
            now=NIGHT + timedelta(minutes=minutes),
        )
    rows = await _count(session, OpsAuditLog, shop_id=tiktok.id, action=shop_chain.RUN_ACTION)
    assert rows == 1


async def _tiktok(session):
    from tests.support.builders import make_tenant

    return await make_tenant(session, platform="tiktok")


# -- F5 --------------------------------------------------------------------------------------


async def test_the_sample_load_starts_one_chain_after_the_load(engine):
    from sqlalchemy.ext.asyncio import async_sessionmaker

    from juli_backend.services.sample_shop import loader
    from tests.unit.test_sample_shop import END, NOW, generate

    batches: list[list[events.ShopIngested]] = []
    previous = events.set_dispatcher(batches.append)
    try:
        report = await loader.load(
            async_sessionmaker(engine, expire_on_commit=False), generate(END), now=NOW
        )
    finally:
        events.set_dispatcher(previous)
    posts = [b for b in batches if any(e.dataset != events.SHOP_INPUTS for e in b)]
    assert len(posts) == 1, "one chain after the load, not one per post"
    assert len(posts[0]) == sum(report.outcome.values())
    assert {e.shop_id for e in posts[0]} == {report.shop_id}
    assert not hasattr(loader, "_no_hook")
