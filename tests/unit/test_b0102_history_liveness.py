"""b0102 t1: a product-history run leaves a record, the alert reads it, the writes commit per batch.

Quiet is not broken: a shop whose runs listed products and found nothing to store stays clean.
"""

from __future__ import annotations

import asyncio
import uuid
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from typing import Any

import pytest
import pytest_asyncio
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker

from juli_backend.integrations.tiktok.merchant import TikTokCapability
from juli_backend.models.history import ProductSnapshot
from juli_backend.models.models import Shop, User
from juli_backend.models.ops import OpsAuditLog
from juli_backend.repositories import TikTokCredentialRepo
from juli_backend.services.ingest import freshness
from juli_backend.services.product_history import job as history_job
from juli_backend.services.product_history import runs
from juli_backend.workers.tasks import product_history as tasks
from tests.unit.test_p23_product_history import NOW, FakeResources, _detail

DAY = datetime(2027, 1, 2, 12, 0)  # naive UTC


class _Factory:
    """``factory()`` yielding one given session (the audit writes go through the test's)."""

    def __init__(self, session: Any) -> None:
        self.session = session

    def __call__(self) -> _Factory:
        return self

    async def __aenter__(self) -> Any:
        return self.session

    async def __aexit__(self, *exc: Any) -> bool:
        return False


@pytest.fixture
def factory(engine):
    return async_sessionmaker(engine, expire_on_commit=False)


@pytest_asyncio.fixture
async def seeded(factory):
    async with factory() as session:
        user = User(id=uuid.uuid4(), phone=f"+8491{uuid.uuid4().int % 10_000_000:07d}")
        shop = Shop(
            id=uuid.uuid4(),
            user_id=user.id,
            shop_name="ClientShopA",
            tiktok_shop_id=f"tt-{uuid.uuid4().hex[:8]}",
            is_active=True,
        )
        session.add_all([user, shop])
        await session.flush()
        await TikTokCredentialRepo(session).create(
            shop_id=shop.id,
            access_token="access",
            refresh_token="refresh",
            token_expires_at=datetime.now(UTC).replace(tzinfo=None) + timedelta(days=7),
            merchant_authorization_id="merchant-client-shop-a",
            capability=TikTokCapability.SELLER_CONNECT.value,
            shop_cipher="cipher",
        )
        await session.commit()
        return SimpleNamespace(id=shop.id)


async def _rows(factory, action: str = runs.RUN_ACTION) -> list[OpsAuditLog]:
    async with factory() as session:
        found = await session.execute(select(OpsAuditLog).where(OpsAuditLog.action == action))
        return list(found.scalars())


class _Lock:
    def __init__(self, token: str | None = "t") -> None:
        self.token = token
        self.released = False

    def try_acquire(self, *_a: Any, **_kw: Any) -> str | None:
        return self.token

    def release(self, *_a: Any, **_kw: Any) -> None:
        self.released = True


async def _daily(factory, shop_id, fake, **kw: Any):
    return await tasks.run_daily(
        str(shop_id),
        session_factory=factory,
        app_key="k",
        app_secret="s",
        create_resources=lambda _c: fake,
        lock=kw.pop("lock", _Lock()),
        now=NOW,
        **kw,
    )


# -- (a) a record on every exit path ----------------------------------------------------------


@pytest.mark.asyncio
async def test_a_successful_run_records_its_counts(factory, seeded):
    fake = FakeResources()
    fake.details = {pid: _detail(pid) for pid in ("p1", "p2")}
    await _daily(factory, seeded.id, fake)
    [row] = await _rows(factory)
    assert row.shop_id == seeded.id
    assert row.after["outcome"] == runs.OUTCOME_RAN
    assert {k: row.after[k] for k in ("listed", "to_read", "read", "failed", "snapshots")} == {
        "listed": 2,
        "to_read": 2,
        "read": 2,
        "failed": 0,
        "snapshots": 2,
    }
    assert row.after["deferred"] == 0


@pytest.mark.asyncio
async def test_a_quiet_run_is_a_ran_record_with_zero_snapshots(factory, seeded):
    fake = FakeResources()
    fake.details = {"p1": _detail("p1")}
    await _daily(factory, seeded.id, fake)
    await _daily(factory, seeded.id, fake)
    second = sorted(await _rows(factory), key=lambda r: r.at)[-1]
    assert second.after["outcome"] == runs.OUTCOME_RAN
    assert (second.after["listed"], second.after["snapshots"]) == (1, 0)


@pytest.mark.asyncio
async def test_a_held_lock_records_locked(factory, seeded):
    assert await _daily(factory, seeded.id, FakeResources(), lock=_Lock(None)) is None
    [row] = await _rows(factory)
    assert row.after["outcome"] == runs.OUTCOME_LOCKED


@pytest.mark.asyncio
async def test_an_unusable_credential_records_failed_with_the_error_class(factory, seeded):
    async def refuse(_session, _shop_id):
        raise ValueError("no credential")

    assert await _daily(factory, seeded.id, FakeResources(), resolve=refuse) is None
    [row] = await _rows(factory)
    assert row.after["outcome"] == runs.OUTCOME_FAILED
    assert row.after["reason"] == "ValueError"


@pytest.mark.asyncio
async def test_a_failed_products_pass_records_failed(factory, seeded, monkeypatch):
    async def boom(*_a: Any, **_kw: Any):
        raise RuntimeError("search broke")

    monkeypatch.setattr("juli_backend.services.product_history.reconcile_products", boom)
    out = await _daily(factory, seeded.id, FakeResources())
    assert out is not None and "products" not in out
    [row] = await _rows(factory)
    assert (row.after["outcome"], row.after["reason"]) == (runs.OUTCOME_FAILED, "RuntimeError")
    assert row.after["listed"] == 0


@pytest.mark.asyncio
async def test_a_record_that_cannot_be_written_never_breaks_the_run(factory, seeded, caplog):
    def broken():
        raise RuntimeError("db down")

    assert await runs.record_run(broken, seeded.id, outcome=runs.OUTCOME_RAN) is False
    fake = FakeResources()
    fake.details = {"p1": _detail("p1")}
    out = await tasks.run_daily(
        str(seeded.id),
        session_factory=factory,
        app_key="k",
        app_secret="s",
        create_resources=lambda _c: fake,
        now=NOW,
    )
    assert out is not None and out["products"]["snapshots"] == 1


def _wire_wrapper(monkeypatch, captured: list[dict[str, Any]]) -> None:
    async def capture(_factory, shop_id, **fields: Any) -> bool:
        captured.append({"shop_id": str(shop_id), **fields})
        return True

    monkeypatch.setattr(runs, "record_run", capture)
    monkeypatch.setattr(tasks, "_factory", lambda: None)


def test_a_missing_env_records_skipped_with_the_reason(monkeypatch):
    captured: list[dict[str, Any]] = []
    _wire_wrapper(monkeypatch, captured)
    monkeypatch.setattr(tasks, "_env", lambda: None)
    tasks.product_history_daily("shop-a")
    assert captured == [{"shop_id": "shop-a", "outcome": runs.OUTCOME_SKIPPED, "reason": "env"}]


def test_a_timeout_records_timeout(monkeypatch):
    captured: list[dict[str, Any]] = []
    _wire_wrapper(monkeypatch, captured)
    monkeypatch.setattr(tasks, "_env", lambda: ("k", "s", "redis://localhost:1"))
    monkeypatch.setattr(tasks, "DAILY_BUDGET_SECONDS", 0.05)

    async def hang(*_a: Any, **_kw: Any) -> None:
        await asyncio.sleep(5)

    monkeypatch.setattr(tasks, "run_daily", hang)
    tasks.product_history_daily(str(uuid.uuid4()))
    assert [c["outcome"] for c in captured] == [runs.OUTCOME_TIMEOUT]


@pytest.mark.asyncio
async def test_the_fanout_reports_shops_and_enqueued():
    shops = [
        SimpleNamespace(shop_id=uuid.uuid4(), fast_done=True),
        SimpleNamespace(shop_id=uuid.uuid4(), fast_done=False),
    ]
    seen: list[tuple[int, int, list[str]]] = []

    async def enumerate_fn(_session):
        return shops

    async def record(total: int, enqueued: int, ids: list[str]) -> None:
        seen.append((total, enqueued, ids))

    await tasks.run_fanout(None, enqueue=lambda _s: None, enumerate_fn=enumerate_fn, record=record)
    assert seen == [(2, 1, [str(shops[0].shop_id)])]


@pytest.mark.asyncio
async def test_record_fanout_writes_one_system_row(factory):
    ids = [str(uuid.uuid4()), str(uuid.uuid4())]
    assert await runs.record_fanout(factory, shops=3, enqueued=2, shop_ids=ids, at=DAY) is True
    [row] = await _rows(factory, runs.FANOUT_ACTION)
    assert row.shop_id is None
    assert (row.after["shops"], row.after["enqueued"], row.after["shop_ids"]) == (3, 2, ids)


# -- (b) the alert: no signal from a quiet catalogue ------------------------------------------


async def _record(session, shop_id, *, days_ago: float = 0.0, **fields: Any) -> None:
    outcome = fields.pop("outcome", runs.OUTCOME_RAN)
    await runs.record_run(
        _Factory(session),
        shop_id,
        outcome=outcome,
        products=fields,
        at=DAY - timedelta(days=days_ago),
    )


_QUIET = {"listed": 40, "to_read": 0, "read": 0, "failed": 0, "snapshots": 0, "deferred": 0}


async def _fanout(session, shop_ids, *, hours_ago: float) -> None:
    await runs.record_fanout(
        _Factory(session),
        shops=len(shop_ids),
        enqueued=len(shop_ids),
        shop_ids=[str(s) for s in shop_ids],
        at=DAY - timedelta(hours=hours_ago),
    )


@pytest.mark.asyncio
async def test_a_shop_enqueued_past_the_grace_with_no_run_since_is_flagged(session):
    never, stale, fine = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
    await _record(session, stale, days_ago=1.5, **_QUIET)  # before the fan-out below
    await _fanout(session, [never, stale, fine], hours_ago=runs.GRACE_HOURS + 1)
    await _record(session, fine, days_ago=0.1, **_QUIET)
    found = await runs.silent_shops(session, [never, stale, fine], now=DAY)
    assert found == {never: runs.SILENT_NO_RUN, stale: runs.SILENT_NO_RUN}


@pytest.mark.asyncio
async def test_a_fresh_deploy_with_no_record_yet_flags_nothing(session):
    """No fan-out recorded yet: the first nightly run has not happened, nothing is dead."""
    assert await runs.silent_shops(session, [uuid.uuid4(), uuid.uuid4()], now=DAY) == {}


@pytest.mark.asyncio
async def test_a_fan_out_inside_the_grace_or_a_shop_it_did_not_enqueue_is_not_flagged(session):
    new_shop, queued = uuid.uuid4(), uuid.uuid4()  # new_shop: just past its fast phase
    await _fanout(session, [queued], hours_ago=runs.GRACE_HOURS - 1)
    assert await runs.silent_shops(session, [new_shop, queued], now=DAY) == {}


@pytest.mark.asyncio
async def test_no_fan_out_in_the_window_while_recording_is_live_flags_every_shop(session):
    a, b = uuid.uuid4(), uuid.uuid4()
    await _fanout(session, [a, b], hours_ago=24 * (runs.WINDOW_DAYS + 1))
    found = await runs.silent_shops(session, [a, b], now=DAY)
    assert found == {a: runs.SILENT_NO_FANOUT, b: runs.SILENT_NO_FANOUT}


@pytest.mark.asyncio
@pytest.mark.parametrize("outcome", ["timeout", "failed", "skipped"])
async def test_a_run_that_did_not_finish_is_named_by_its_outcome_not_listed_zero(session, outcome):
    shop = uuid.uuid4()
    await _fanout(session, [shop], hours_ago=runs.GRACE_HOURS + 1)
    await _record(session, shop, days_ago=0.1, outcome=outcome)
    assert await runs.silent_shops(session, [shop], now=DAY) == {shop: outcome}


@pytest.mark.asyncio
async def test_a_shop_with_only_locked_runs_is_flagged_locked(session):
    shop = uuid.uuid4()
    await _fanout(session, [shop], hours_ago=runs.GRACE_HOURS + 1)
    await _record(session, shop, days_ago=0.1, outcome=runs.OUTCOME_LOCKED)
    assert await runs.silent_shops(session, [shop], now=DAY) == {shop: runs.SILENT_LOCKED}


def test_a_missing_database_url_on_the_env_skip_path_never_raises(monkeypatch, caplog):
    def broken_factory():
        raise RuntimeError("no url")

    monkeypatch.setattr(tasks, "_env", lambda: None)
    monkeypatch.setattr(tasks, "_factory", broken_factory)
    tasks.product_history_daily(str(uuid.uuid4()))  # logged, not raised
    assert "product_history_run_record_failed" in caplog.text


@pytest.mark.asyncio
async def test_a_latest_run_that_listed_nothing_is_flagged(session):
    shop = uuid.uuid4()
    await _fanout(session, [shop], hours_ago=1)  # inside the grace: judged on runs
    await _record(session, shop, days_ago=1, **_QUIET)
    await _record(session, shop, **{**_QUIET, "listed": 0})
    assert await runs.silent_shops(session, [shop], now=DAY) == {shop: runs.SILENT_LISTED_ZERO}


@pytest.mark.asyncio
async def test_a_latest_run_with_failed_reads_is_flagged(session):
    shop = uuid.uuid4()
    await _fanout(session, [shop], hours_ago=1)  # inside the grace: judged on runs
    await _record(session, shop, **{**_QUIET, "to_read": 5, "failed": 2})
    assert await runs.silent_shops(session, [shop], now=DAY) == {shop: runs.SILENT_FAILED_READS}


@pytest.mark.asyncio
async def test_a_quiet_catalogue_with_recorded_runs_stays_clean(session):
    shop = uuid.uuid4()
    await _fanout(session, [shop], hours_ago=1)  # inside the grace: judged on runs
    await _record(session, shop, days_ago=1, **_QUIET)
    await _record(session, shop, **_QUIET)
    assert await runs.silent_shops(session, [shop], now=DAY) == {}


@pytest.mark.asyncio
async def test_a_shop_outside_the_polled_set_is_never_judged(session):
    unpolled = uuid.uuid4()  # no live credential: the fan-out never polls it, so it is not passed
    assert await runs.silent_shops(session, [], now=DAY) == {}
    assert unpolled not in await runs.silent_shops(session, [uuid.uuid4()], now=DAY)


@pytest.mark.asyncio
async def test_the_alert_row_carries_the_silent_shop_reason(session):
    shop = uuid.uuid4()
    after = await freshness.alert_shop(
        session, shop, now=DAY.replace(tzinfo=UTC), connector=False, history=runs.SILENT_NO_RUN
    )
    assert after is not None and after["product_history"] == {"reason": runs.SILENT_NO_RUN}
    _, body = freshness.alert_body([(shop, after)])
    assert str(shop) in body and "lịch sử sản phẩm" in body


@pytest.mark.asyncio
async def test_no_history_flag_and_nothing_else_writes_no_alert(session):
    shop = uuid.uuid4()
    now = DAY.replace(tzinfo=UTC)
    assert await freshness.alert_shop(session, shop, now=now, connector=False) is None


# -- (c) commit per batch ---------------------------------------------------------------------


@pytest.mark.asyncio
async def test_a_failure_mid_run_keeps_the_batches_already_committed(factory, seeded, monkeypatch):
    fake = FakeResources()
    fake.details = {pid: _detail(pid) for pid in ("p1", "p2", "p3")}
    plan = await history_job.plan_reads(factory, seeded.id, app_key="k", app_secret="s")
    resources = history_job.build_resources(plan, app_key="k", create_resources=lambda _c: fake)
    monkeypatch.setattr(history_job, "WRITE_BATCH", 1)
    real = history_job.record_read
    seen: list[str] = []

    async def flaky(session, **kw: Any):
        seen.append(kw["new"].tiktok_product_id)
        if len(seen) == 2:
            raise RuntimeError("write failed")
        return await real(session, **kw)

    monkeypatch.setattr(history_job, "record_read", flaky)
    with pytest.raises(RuntimeError):
        await history_job.reconcile_products(factory, seeded.id, resources, now=NOW)
    async with factory() as session:
        kept = (await session.execute(select(ProductSnapshot.tiktok_product_id))).scalars().all()
    assert sorted(kept) == [seen[0]]


def test_the_alert_beat_task_reaches_the_history_check():
    """Importing the alert's task module (as a worker does) registers the judgment: the tasks
    package ``__init__`` imports ``product_history``, so ``run_all`` is never left without it."""
    import importlib

    importlib.import_module("juli_backend.workers.tasks.connector_freshness_alert")
    assert freshness._history_check is tasks.silent_history
