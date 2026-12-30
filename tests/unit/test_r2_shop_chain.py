"""ETL-R2 (R2b-job-chain): one Celery chain per shop, in the §6.3 order, plus the catch-up.

The order, the stop-on-failure rule, the coalescing and the catch-up choice are tested on the
real chain module; the idempotency of the fact and gold steps on the real writers (SQLite).
Synthetic shops only.
"""

from __future__ import annotations

import logging
import uuid
from datetime import UTC, date, datetime, timedelta
from typing import Any

import pytest
from sqlalchemy import func, select

from juli_backend.services.ingest import events, gateway, read_days
from juli_backend.services.ingest.rate_limit import InMemoryRateGate, set_ingest_rate_gate
from juli_backend.services.ingest.schemas import IngestBody
from juli_backend.workers import shop_chain
from juli_backend.workers.tasks import shop_chain as chain_tasks
from tests.support.builders import make_tenant
from tests.support.consent import grant_service_consent

TODAY = date(2026, 11, 21)
DAY = date(2026, 11, 18)
SETTLED = "2026-11-19T23:40:00+00:00"
NOW = datetime(2026, 11, 21, 0, 0)

ORDER = (
    "facts",
    "gold",
    "windows",
    "data_check",
    "bottleneck",
    "card_sync",  # ETL-B5 (spec G-1217-bottleneck-engine v3 §6.3)
    "signals",
    "cards",
    "measurement",
    "alerts",
    "market",
    "record",
)


@pytest.fixture(autouse=True)
def gate(monkeypatch):
    monkeypatch.setenv("CONNECTOR_MIN_VERSION", "0.0.0")
    monkeypatch.setattr(read_days, "vietnam_today", lambda now=None: TODAY)
    set_ingest_rate_gate(InMemoryRateGate())
    yield
    set_ingest_rate_gate(None)


def _event(shop_id: uuid.UUID, *, changed: bool = True, **over: Any) -> events.ShopIngested:
    values: dict[str, Any] = {
        "shop_id": shop_id,
        "platform": "shopee",
        "dataset": "shop_overview",
        "start": DAY,
        "end": DAY,
        "changed": changed,
    }
    values.update(over)
    return events.ShopIngested(**values)


class _Clock:
    def __init__(self) -> None:
        self.at = datetime(2026, 11, 21, 0, 0, tzinfo=UTC)

    def __call__(self) -> datetime:
        self.at += timedelta(minutes=1)
        return self.at


def _fns(ran: list[tuple[str, str]], fail: dict[str, str] | None = None) -> dict[str, Any]:
    def make(name: str):
        async def step(factory, ctx, now):
            if (fail or {}).get(ctx["shop_id"]) == name:
                raise ValueError("a client value that must never reach the log")
            ran.append((ctx["shop_id"], name))

        return step

    return {name: make(name) for name in ORDER}


class _SessionFactory:
    """``factory()`` as the steps use it, yielding one given session."""

    def __init__(self, session: Any) -> None:
        self.session = session

    def __call__(self) -> _SessionFactory:
        return self

    async def __aenter__(self) -> Any:
        return self.session

    async def __aexit__(self, *exc: Any) -> bool:
        return False


# -- order -----------------------------------------------------------------------------------


def test_the_chain_runs_the_spec_order():
    assert shop_chain.STEPS == ORDER


def test_the_celery_chain_has_one_task_per_step_in_order():
    ctx = shop_chain.new_context(uuid.uuid4(), "shopee")
    built = chain_tasks.build_chain(ctx)
    assert [t.task for t in built.tasks] == [chain_tasks.SHOP_CHAIN_STEP_TASK] * len(ORDER)
    assert [t.kwargs["step"] for t in built.tasks] == list(ORDER)
    assert tuple(built.tasks[0].args) == (ctx,)  # later steps take the previous step's result
    assert all(tuple(t.args) == () for t in built.tasks[1:])


async def test_cards_and_measurement_run_after_the_same_runs_gold():
    """G-REAL: the step times of one run show gold before signals, cards and measurement."""
    ran: list[tuple[str, str]] = []
    shop = uuid.uuid4()
    ctx = shop_chain.new_context(shop, "shopee", events=[_event(shop)])
    out = await shop_chain.run_inline(None, ctx, now_fn=_Clock(), step_fns=_fns(ran))
    assert [name for _, name in ran] == list(ORDER)
    times = out["steps"]
    assert times["gold"] < times["windows"] < times["signals"] < times["cards"]
    assert times["cards"] < times["measurement"] < times["alerts"] < times["record"]


async def test_a_failed_step_stops_that_shop_only(caplog):
    """G-NOBLOCK: shop A fails at signals; its later steps never run, shop B's chain finishes;
    the log carries the type and frames, never the message."""
    ran: list[tuple[str, str]] = []
    a, b = uuid.uuid4(), uuid.uuid4()
    fns = _fns(ran, fail={str(a): "signals"})
    ctx_a = shop_chain.new_context(a, "shopee", events=[_event(a)])
    ctx_b = shop_chain.new_context(b, "shopee", events=[_event(b)])
    with caplog.at_level(logging.ERROR), pytest.raises(ValueError):
        await shop_chain.run_inline(None, ctx_a, step_fns=fns)
    await shop_chain.run_inline(None, ctx_b, step_fns=fns)
    assert [n for s, n in ran if s == str(a)] == list(ORDER[: ORDER.index("signals")])
    assert [n for s, n in ran if s == str(b)] == list(ORDER)
    (line,) = [r for r in caplog.records if r.msg.startswith("shop_chain_step_failed")]
    text = line.getMessage()
    assert "ValueError" in text and "client value" not in text
    assert line.step == "signals" and line.shop_id == str(a)


async def test_a_post_that_changed_nothing_runs_facts_only(session, monkeypatch):
    ran: list[tuple[str, str]] = []
    shop = uuid.uuid4()
    ctx = shop_chain.new_context(shop, "shopee", events=[_event(shop, changed=False)])
    fns = _fns(ran)
    fns["facts"] = shop_chain.STEP_FNS["facts"]  # the real facts step decides the skip

    async def no_facts(*args, **kwargs):
        return None

    monkeypatch.setattr(shop_chain, "apply_facts", no_facts)
    await shop_chain.run_inline(_SessionFactory(session), ctx, step_fns=fns)
    assert ran == []  # gold, cards ... never ran


# -- coalescing (one chain per shop) ---------------------------------------------------------


class FakeRedis:
    def __init__(self) -> None:
        self.lists: dict[str, list[str]] = {}
        self.keys: dict[str, str] = {}
        self.expired: list[tuple[str, int]] = []

    def rpush(self, key, *values):
        self.lists.setdefault(key, []).extend(values)
        return len(self.lists[key])

    def set(self, key, value, nx=False, ex=None):
        if nx and key in self.keys:
            return None
        self.keys[key] = value
        return True

    def delete(self, key):
        found = key in self.keys or key in self.lists
        self.keys.pop(key, None)
        self.lists.pop(key, None)
        return int(found)

    def exists(self, key):
        return int(key in self.keys)

    def expire(self, key, seconds):
        if key in self.keys:
            self.expired.append((key, seconds))
        return int(key in self.keys)

    def llen(self, key):
        return len(self.lists.get(key, []))

    def pipeline(self, transaction=True):
        return _Pipe(self)


class _Pipe:
    def __init__(self, redis: FakeRedis) -> None:
        self.redis, self.ops = redis, []

    def lrange(self, key, start, end):
        self.ops.append(("lrange", key))

    def delete(self, key):
        self.ops.append(("delete", key))

    def execute(self):
        out: list[Any] = []
        for op, key in self.ops:
            if op == "lrange":
                out.append(list(self.redis.lists.get(key, [])))
            else:
                self.redis.lists.pop(key, None)
                out.append(1)
        return out


@pytest.fixture
def started(monkeypatch):
    got: list[dict[str, Any]] = []
    monkeypatch.setattr(chain_tasks, "start_chain", got.append)
    return got


def test_events_of_a_shop_with_a_pending_chain_join_it(started):
    redis = FakeRedis()
    shop = uuid.uuid4()
    first = _event(shop).to_json()
    second = _event(shop, dataset="traffic_overview").to_json()
    assert chain_tasks.start_or_queue(str(shop), "shopee", [first], client=redis) == "started"
    assert chain_tasks.start_or_queue(str(shop), "shopee", [second], client=redis) == "queued"
    assert len(started) == 1  # one chain for the shop
    drained = chain_tasks.drain(str(shop), "shopee", client=redis)
    assert [e["dataset"] for e in drained] == ["shop_overview", "traffic_overview"]


def test_another_shop_starts_its_own_chain(started):
    redis = FakeRedis()
    a, b = uuid.uuid4(), uuid.uuid4()
    chain_tasks.start_or_queue(str(a), "shopee", [_event(a).to_json()], client=redis)
    chain_tasks.start_or_queue(str(b), "shopee", [_event(b).to_json()], client=redis)
    assert sorted(c["shop_id"] for c in started) == sorted([str(a), str(b)])


def test_events_that_arrive_during_a_run_start_the_next_chain(started):
    redis = FakeRedis()
    shop = uuid.uuid4()
    chain_tasks.start_or_queue(str(shop), "shopee", [_event(shop).to_json()], client=redis)
    ctx = started[0]
    chain_tasks.drain(str(shop), "shopee", client=redis)
    chain_tasks.start_or_queue(str(shop), "shopee", [_event(shop).to_json()], client=redis)
    assert len(started) == 1
    chain_tasks.release(ctx, client=redis)
    assert len(started) == 2


def test_without_redis_each_commit_starts_its_own_chain_with_its_events(started):
    shop = uuid.uuid4()
    out = chain_tasks.start_or_queue(
        str(shop), "shopee", [_event(shop).to_json()], client=chain_tasks._NoRedis()
    )
    assert out == "started_direct" and len(started[0]["events"]) == 1


def test_a_failed_step_releases_the_shop(started, monkeypatch):
    redis = FakeRedis()
    shop = uuid.uuid4()
    chain_tasks.start_or_queue(str(shop), "shopee", [_event(shop).to_json()], client=redis)
    assert redis.keys  # armed
    chain_tasks.drain(str(shop), "shopee", client=redis)  # its facts step took the events

    async def boom(name, factory, ctx, **kwargs):
        raise RuntimeError("x")

    monkeypatch.setattr(chain_tasks.shop_chain, "run_step", boom)
    monkeypatch.setattr(chain_tasks, "_factory", lambda: None)
    with pytest.raises(RuntimeError):
        chain_tasks.run_step_sync("gold", started[0], client=redis)
    assert not redis.keys  # the next post starts a new chain
    assert len(started) == 1  # nothing queued: no retry loop


def test_the_dispatcher_hands_committed_events_to_a_worker(monkeypatch):
    sent: list[Any] = []
    monkeypatch.setattr(
        chain_tasks.shop_ingested, "apply_async", lambda args=(), **kw: sent.append(args)
    )
    assert events.set_dispatcher(chain_tasks.dispatch) is chain_tasks.dispatch  # registered
    events.dispatch([_event(uuid.uuid4())])
    assert len(sent) == 1 and sent[0][0][0]["dataset"] == "shop_overview"


def test_a_reviewer_request_starts_no_chain(monkeypatch, caplog):
    """P100 S2-G: a reviewer's sample-shop write queues nothing; the nightly reload and
    catch-up rebuild the sample shop. A seller's write in the same process still dispatches."""
    from juli_backend.integrations.tiktok import reviewer_session

    sent: list[Any] = []
    monkeypatch.setattr(
        chain_tasks.shop_ingested, "apply_async", lambda args=(), **kw: sent.append(args)
    )
    monkeypatch.setattr(events, "_dispatcher", chain_tasks.dispatch)
    with reviewer_session(), caplog.at_level(logging.INFO):
        events.dispatch([_event(uuid.uuid4())])
    assert sent == []
    assert "shop_ingested_reviewer_skipped" in caplog.messages
    events.dispatch([_event(uuid.uuid4())])
    assert len(sent) == 1


# -- the real steps: idempotency and linked consumers (SQLite) -------------------------------


async def _shop(session):
    _, shop = await make_tenant(session, platform="shopee", tiktok_shop_id=None)
    await grant_service_consent(session, shop.id)
    return shop


async def _post(session, shop, dataset: str, body: dict[str, Any]) -> list[events.ShopIngested]:
    await gateway.ingest(
        session,
        shop_id=shop.id,
        platform="shopee",
        dataset=dataset,
        body=IngestBody.model_validate(body),
        token_id=None,
        now=NOW,
    )
    return events.take_pending(session)


def _stock_body() -> dict[str, Any]:
    return {
        "source": "extension",
        "source_version": "0.3.41",
        "captured_at": SETTLED,
        "period": {"start": DAY.isoformat(), "end": DAY.isoformat(), "granularity": "period"},
        "rows": [
            {"item_id": "1001", "model_id": "", "total_available_stock": 5, "sellable_stock": 3},
            {"item_id": "1001", "model_id": "55", "total_available_stock": 2},
        ],
    }


async def test_the_facts_step_records_the_stock_read_once_when_run_twice(session):
    from juli_backend.domains.stock_alert.models.stock_alert import ShopeeStockHistory

    shop = await _shop(session)
    posted = await _post(session, shop, "item_snapshot", _stock_body())
    await shop_chain.apply_facts(session, shop.id, posted)
    await shop_chain.apply_facts(session, shop.id, posted)  # the same shop-day again
    stored = await session.scalar(select(func.count()).select_from(ShopeeStockHistory))
    assert stored == 2  # one row per variation, not doubled


def _overview(scale: int) -> dict[str, Any]:
    return {
        "source": "extension",
        "source_version": "0.3.41",
        "captured_at": SETTLED,
        "period": {"start": DAY.isoformat(), "end": DAY.isoformat(), "granularity": "day"},
        "order_type": "placed",
        "rows": [
            {
                "date": DAY.isoformat(),
                "sales": 500_000 * scale,
                "orders": 5 * scale,
                "visitors": 40 * scale,
                "buyers": 4 * scale,
                "cancelled_orders": 1 * scale,
            }
        ],
    }


async def test_the_gold_step_rebuilds_the_posted_day_once_when_run_twice(session):
    from juli_backend.models.shopee_metrics import ShopeeShopMetricsDaily

    shop = await _shop(session)
    posted = await _post(session, shop, "shop_overview", _overview(1))
    assert await shop_chain.apply_gold(session, shop.id, posted + posted) == 1  # deduplicated
    await shop_chain.apply_gold(session, shop.id, posted)  # the step run again
    stmt = select(ShopeeShopMetricsDaily).where(ShopeeShopMetricsDaily.shop_id == shop.id)
    rows = (await session.execute(stmt)).scalars().all()
    assert [r.day for r in rows] == [DAY]  # upserted, one row for the day


async def test_the_facts_step_verifies_what_was_read_back_and_unblocks_readers(
    session, monkeypatch
):
    """G-LINKED: the card verification and the Connector readers the gateway used to call."""
    from juli_backend.services.card_events import verification
    from juli_backend.services.shopee_recommendations import connector_state

    calls: list[tuple[str, Any]] = []

    async def verify(session, shop_id, now, *, item_ids=(), voucher_ids=()):
        calls.append(("verify", (tuple(item_ids), tuple(voucher_ids))))

    async def unblock(session, shop_id, dataset, *, captured_at):
        calls.append(("unblock", dataset))

    monkeypatch.setattr(verification, "verify_objects", verify)
    monkeypatch.setattr(connector_state, "clear_blocks_for_dataset", unblock)
    shop = uuid.uuid4()
    ev = _event(shop, item_ids=("1001",), connector_read=True, captured_at=datetime.now(UTC))
    await shop_chain.apply_facts(session, shop, [ev])
    assert calls == [("verify", (("1001",), ())), ("unblock", "shop_overview")]


async def test_a_verification_failure_never_stops_the_chain(session, monkeypatch, caplog):
    from juli_backend.services.card_events import verification

    async def broken(*args, **kwargs):
        raise KeyError("x")

    monkeypatch.setattr(verification, "verify_objects", broken)
    shop = uuid.uuid4()
    with caplog.at_level("ERROR", logger=shop_chain.logger.name):
        await shop_chain.apply_facts(session, shop, [_event(shop, item_ids=("1",))])
    logged = [r for r in caplog.records if r.getMessage().startswith("readback_verify_failed")]
    assert [(r.shop_id, r.error_type) for r in logged] == [(str(shop), "KeyError")]


# -- the nightly catch-up --------------------------------------------------------------------


async def test_the_catchup_runs_the_full_chain_for_a_shop_with_no_run(session):
    no_run = await _shop(session)
    now = datetime(2026, 11, 20, 19, 0, tzinfo=UTC)  # 02:00 VN on 21/11
    plan = {shop: mode for shop, _, mode in await shop_chain.catchup_plan(session, now=now)}
    assert plan[no_run.id] == shop_chain.MODE_CATCHUP


async def test_the_record_step_writes_the_run_row(session):
    from juli_backend.models.ops import OpsAuditLog

    shop = await _shop(session)
    _, tiktok = await make_tenant(session, platform="tiktok")
    ctx = shop_chain.new_context(tiktok.id, "tiktok")
    ctx["steps"] = {"gold": "2026-11-20T09:00:00"}
    await shop_chain.run_step(
        "record",
        _SessionFactory(session),
        ctx,
        now=datetime(2026, 11, 20, 10, 0, tzinfo=UTC),
    )
    rows = (
        await session.execute(
            select(OpsAuditLog.shop_id, OpsAuditLog.after).where(
                OpsAuditLog.action == shop_chain.RUN_ACTION
            )
        )
    ).all()
    assert [(r.shop_id, r.after["run_id"]) for r in rows] == [(tiktok.id, ctx["run_id"])]
    assert shop.id not in {r.shop_id for r in rows}
