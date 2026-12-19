"""B8 A8/A9/A10: the per-shop ``data_version`` read cache, the precompute store and the merged
Tổng quan endpoint. Synthetic shops only; Redis is an in-memory fake with INCR and TTL."""

from __future__ import annotations

import asyncio
import uuid
from datetime import UTC, datetime
from typing import Any

import pytest
from redis.exceptions import ConnectionError as RedisConnectionError
from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from juli_backend.services.kpi_cache import data_version, read_cache
from juli_backend.services.shopee_analytics import channel_split, queries, windows
from juli_backend.services.shopee_recommendations import precompute
from tests.support.fakes import FakeAsyncRedis
from tests.unit import test_shopee_analytics_routes as _routes
from tests.unit.test_shopee_analytics_routes import DEMO, PARAMS

# the seller-route fixtures, shared by name (pytest finds a fixture by its module attribute)
seeded = _routes.seeded
seller = _routes.seller

SHOP = uuid.UUID("00000000-0000-0000-0000-0000000000a1")
OTHER = uuid.UUID("00000000-0000-0000-0000-0000000000a2")


class RedisWithIncr(FakeAsyncRedis):
    def __init__(self) -> None:
        super().__init__()
        self.ttls: dict[str, int] = {}

    async def set(
        self, key: str, value: str, ex: int | None = None, nx: bool = False
    ) -> Any:  # redis-py: None when ``nx`` finds the key
        if nx and key in self.store:
            return None
        await super().set(key, value)
        if ex is not None:
            self.ttls[key] = ex
        return True

    async def incr(self, key: str) -> int:
        value = int(self.store.get(key, "0")) + 1
        self.store[key] = str(value)
        return value


@pytest.fixture
def redis(monkeypatch) -> RedisWithIncr:
    fake = RedisWithIncr()
    monkeypatch.setattr(read_cache, "get_shared_redis_client", lambda *a, **k: fake)
    monkeypatch.setattr(data_version, "get_shared_redis_client", lambda *a, **k: fake)
    return fake


class Counter:
    def __init__(self, body: dict[str, Any] | None = None) -> None:
        self.calls = 0
        self.body = body or {"n": 1}

    async def __call__(self) -> dict[str, Any]:
        self.calls += 1
        return dict(self.body, calls=self.calls)


# ----------------------------------------------------------------------------- A8: the cache


async def test_the_second_call_is_served_from_cache(redis):
    compute = Counter()
    first = await read_cache.cached_read(SHOP, "r", {"p": 1}, compute)
    second = await read_cache.cached_read(SHOP, "r", {"p": 1}, compute)
    assert compute.calls == 1
    assert second == first


async def test_other_params_and_other_shops_do_not_share_an_entry(redis):
    compute = Counter()
    await read_cache.cached_read(SHOP, "r", {"p": 1}, compute)
    await read_cache.cached_read(SHOP, "r", {"p": 2}, compute)
    await read_cache.cached_read(OTHER, "r", {"p": 1}, compute)
    assert compute.calls == 3


async def test_a_bump_retires_the_shops_entries_only(redis):
    compute = Counter()
    await read_cache.cached_read(SHOP, "r", {}, compute)
    await read_cache.cached_read(OTHER, "r", {}, compute)
    assert await data_version.bump([SHOP]) is True
    await read_cache.cached_read(SHOP, "r", {}, compute)
    await read_cache.cached_read(OTHER, "r", {}, compute)
    assert compute.calls == 3  # SHOP recomputed once, OTHER still cached


async def test_entries_carry_a_ttl_safety_net(redis):
    await read_cache.cached_read(SHOP, "r", {}, Counter())
    assert set(redis.ttls.values()) == {read_cache.DEFAULT_TTL_SECONDS}


async def test_a_refusal_is_never_cached(redis):
    async def refuse() -> dict[str, Any]:
        raise ValueError("no data")

    for _ in range(2):
        with pytest.raises(ValueError):
            await read_cache.cached_read(SHOP, "r", {}, refuse)
    assert [k for k in redis.store if k.startswith(read_cache.KEY_PREFIX)] == []


async def test_a_redis_outage_computes_and_never_raises(redis):
    redis.get_raises = RedisConnectionError("down")
    compute = Counter()
    await read_cache.cached_read(SHOP, "r", {}, compute)
    await read_cache.cached_read(SHOP, "r", {}, compute)
    assert compute.calls == 2


async def test_without_redis_every_call_computes(monkeypatch):
    monkeypatch.setattr(read_cache, "get_shared_redis_client", lambda *a, **k: None)
    compute = Counter()
    await read_cache.cached_read(SHOP, "r", {}, compute)
    await read_cache.cached_read(SHOP, "r", {}, compute)
    assert compute.calls == 2


# --------------------------------------------------------------- A8: every bump source invalidates


def _session() -> Session:
    return Session(create_engine("sqlite://"))


async def _count(redis: RedisWithIncr, shop: uuid.UUID = SHOP) -> int:
    """The shop's counter as a number (a missing counter is seeded first)."""
    return int(await data_version.current(shop, redis) or "-1")


async def test_a_bump_after_commit_fires_only_on_commit(redis):
    session = _session()
    session.connection()
    before = await _count(redis)
    data_version.bump_after_commit(session, SHOP)
    assert data_version.has_pending(session) is True
    assert await _count(redis) == before
    session.commit()
    await data_version.flush_pending()
    assert await _count(redis) == before + 1
    assert data_version.has_pending(session) is False


async def test_a_rollback_never_bumps(redis):
    session = _session()
    session.connection()  # a transaction is open, as in a request
    before = await _count(redis)
    data_version.bump_after_commit(session, SHOP)
    session.rollback()
    session.commit()
    await data_version.flush_pending()
    assert await _count(redis) == before
    assert data_version.has_pending(session) is False


async def test_a_released_savepoint_does_not_bump_until_the_real_commit(redis):
    session = _session()
    session.connection()
    before = await _count(redis)
    data_version.bump_after_commit(session, SHOP)
    savepoint = session.begin_nested()
    savepoint.commit()  # released: not a commit of the data
    await data_version.flush_pending()
    assert await _count(redis) == before
    assert data_version.has_pending(session) is True
    session.commit()
    await data_version.flush_pending()
    assert await _count(redis) == before + 1  # exactly one bump, after the outermost commit


async def test_a_rolled_back_savepoint_keeps_the_later_commits_bump(redis):
    session = _session()
    session.connection()
    before = await _count(redis)
    data_version.bump_after_commit(session, SHOP)
    savepoint = session.begin_nested()
    savepoint.rollback()
    assert data_version.has_pending(session) is True  # the write outside the savepoint still stands
    session.commit()
    await data_version.flush_pending()
    assert await _count(redis) == before + 1


async def test_a_bump_asked_inside_a_savepoint_that_rolls_back_still_bumps_on_commit(redis):
    """The shop's other write in the transaction commits, so the counter moves (safe side)."""
    session = _session()
    session.connection()
    before = await _count(redis)
    savepoint = session.begin_nested()
    data_version.bump_after_commit(session, SHOP)
    savepoint.rollback()
    session.commit()
    await data_version.flush_pending()
    assert await _count(redis) == before + 1


async def test_a_missing_counter_never_serves_an_old_entry(redis):
    compute = Counter()
    await read_cache.cached_read(SHOP, "r", {}, compute)
    redis.store.pop(data_version.key(SHOP))  # evicted / flushed
    second = await read_cache.cached_read(SHOP, "r", {}, compute)
    assert compute.calls == 2 and second["calls"] == 2


async def test_a_slow_redis_costs_one_short_wait_then_computes(redis, monkeypatch):
    import asyncio

    async def slow(*_a: Any, **_k: Any) -> Any:
        await asyncio.sleep(5)

    monkeypatch.setattr(redis, "get", slow)
    monkeypatch.setattr(read_cache, "REDIS_BUDGET_SECONDS", 0.1)
    compute = Counter()
    started = asyncio.get_running_loop().time()
    body = await read_cache.cached_read(SHOP, "r", {}, compute)
    spent = asyncio.get_running_loop().time() - started
    assert body["calls"] == 1 and spent < 1.0


async def test_the_precomputed_ttl_is_at_most_one_hour():
    assert read_cache.PRECOMPUTED_TTL_SECONDS == 3600


async def test_a_session_with_its_own_pending_write_bypasses_the_cache(redis):
    compute = Counter()
    await read_cache.cached_read(SHOP, "r", {}, compute)
    session = _session()
    data_version.bump_after_commit(session, SHOP)
    await read_cache.cached_read(SHOP, "r", {}, compute, session=session)
    assert compute.calls == 2  # read-your-writes: the cached copy is not used


class _Row:
    __tablename__ = "shop_proposals"

    def __init__(self, shop_id: uuid.UUID) -> None:
        self.shop_id = shop_id


@pytest.mark.parametrize(
    ("table", "bumps"),
    [
        ("shop_proposals", True),
        ("action_cards", True),
        ("shop_rule_versions", True),
        ("shop_reco_plan_cards", True),
        ("shopee_reco_calibrations", True),
        ("users", False),
        ("agent_runs", False),
    ],
)
def test_the_orm_write_watch_covers_the_watched_tables(table, bumps):
    row = _Row(SHOP)
    row.__tablename__ = table
    session = _session()
    setattr(session, "add", lambda _o: None)
    session.info.clear()
    # drive the flush listener with the row as a new instance
    object.__setattr__(session, "_new", {})
    data_version._on_flush(_FakeSync(session, row), None)
    assert data_version.has_pending(session) is bumps


class _FakeSync:
    """Just what ``_on_flush`` reads of a session: new / dirty / deleted and ``info``."""

    def __init__(self, real: Session, row: Any) -> None:
        self.new, self.dirty, self.deleted = [row], [], []
        self.info = real.info
        self.sync_session = real


def test_the_watched_prefixes_cover_the_core_written_tables():
    for table in ("shopee_fill_jobs", "card_events", "shop_proposals", "shop_rule_versions"):
        assert table.startswith(data_version.WATCHED_PREFIXES) is True, table


@pytest.mark.parametrize(
    "dataset", ["item_snapshot", "market_search", "traffic_overview_period", "product_period"]
)
async def test_after_ingest_bumps_for_every_dataset_even_when_nothing_is_rebuilt(
    session, seeded, dataset
):
    from datetime import date

    from juli_backend.services.shopee_analytics import materialize

    day = date(2026, 11, 6)
    await materialize.after_ingest(
        session, seeded.shop_id, platform="shopee", dataset=dataset, start=day, end=day
    )
    assert data_version.has_pending(session) is True


async def test_an_accepted_post_is_bumped_by_its_chain_gold_step(session):
    """ETL-R2: the gateway marks a ``shop.ingested`` event, not a bump; the shop's chain bumps
    in its gold step (after the commit, so a reader never re-caches the old rows)."""
    from datetime import UTC, date, datetime

    from juli_backend.services import ingest as svc
    from juli_backend.services.ingest import gateway
    from tests.unit.test_ingest_gateway import _shopee_tenant

    _, shop = await _shopee_tenant(session)
    await session.commit()
    day = date(2026, 11, 6)
    body = svc.IngestBody.model_validate(
        {
            "source": "extension",
            "source_version": "0.3.11",
            "captured_at": datetime(2026, 11, 9, 3, 0, tzinfo=UTC).isoformat(),
            "period": {"start": day.isoformat(), "end": day.isoformat(), "granularity": "day"},
            "order_type": "confirmed",
            "rows": [
                {
                    "date": day.isoformat(),
                    "sales": 1_000_000,
                    "orders": 4,
                    "sales_per_order": 250_000,
                    "sales_excl_shopee_subsidy": 990_000,
                    "product_clicks": 90,
                    "visitors": 120,
                    "extra": {"shop_pv": 300},
                }
            ],
        }
    )
    await gateway.ingest(
        session,
        shop_id=shop.id,
        platform="shopee",
        dataset="shop_overview",
        body=body,
        token_id=None,
        now=datetime(2026, 11, 9, 4, 0),
    )
    from juli_backend.services.ingest import events
    from juli_backend.workers import shop_chain

    posted = events.pending(session)
    assert [e.changed for e in posted] == [True]
    assert data_version.has_pending(session) is False  # ingest bumps nothing itself
    await shop_chain.apply_gold(session, shop.id, posted)
    assert data_version.has_pending(session) is True


# --------------------------------------------------- A9: the precompute store, the endpoint


async def test_a_stored_result_is_read_and_a_newer_counter_means_compute(redis):
    stored = await read_cache.store(
        SHOP,
        precompute.PLAN,
        {"k": 1},
        {"stored": True},
        version=await data_version.current(SHOP, redis) or "",
        redis_client=redis,
        ttl=read_cache.PRECOMPUTED_TTL_SECONDS,
    )
    assert stored
    compute = Counter()
    hit = await read_cache.cached_read(SHOP, precompute.PLAN, {"k": 1}, compute)
    assert hit == {"stored": True} and compute.calls == 0  # the stored result is read
    await data_version.bump([SHOP])
    fresh = await read_cache.cached_read(SHOP, precompute.PLAN, {"k": 1}, compute)
    assert compute.calls == 1 and "stored" not in fresh  # older than the counter: computed


async def test_a_missing_stored_result_falls_back_to_the_live_compute(redis):
    compute = Counter()
    body = await read_cache.cached_read(SHOP, precompute.CARDS, {"k": 1}, compute)
    assert compute.calls == 1 and body["calls"] == 1


async def test_the_job_stores_under_the_counter_it_computed_with(redis, monkeypatch):
    from juli_backend.services.shopee_recommendations import month_plan, service

    async def plan(*a: Any, **k: Any) -> dict[str, Any]:
        return {"plan": 1}

    async def cards(*a: Any, **k: Any) -> dict[str, Any]:
        return {"cards": 1}

    async def matrix(*a: Any, **k: Any) -> dict[str, Any]:
        return {"matrix": 1}

    monkeypatch.setattr(month_plan, "_plan_with_month", plan)
    monkeypatch.setattr(service, "_list_cards", cards)
    monkeypatch.setattr(precompute, "matrix_body", matrix)
    monkeypatch.setattr(precompute, "get_shared_redis_client", lambda *a, **k: redis)
    version = await data_version.current(SHOP, redis) or ""
    no_session: Any = object()
    assert await precompute.warm_shop(no_session, SHOP) == 3
    keys = [k for k in redis.store if k.startswith(read_cache.KEY_PREFIX)]
    assert len(keys) == 3 and all(k.endswith(":" + version) for k in keys)
    assert set(redis.ttls.values()) == {read_cache.PRECOMPUTED_TTL_SECONDS}


async def test_a_part_without_data_is_skipped_not_fatal(redis, monkeypatch):
    from juli_backend.services.shopee_recommendations import month_plan, service

    class _S:
        async def rollback(self) -> None:
            return None

    async def boom(*a: Any, **k: Any) -> dict[str, Any]:
        raise ValueError("no data")

    async def ok(*a: Any, **k: Any) -> dict[str, Any]:
        return {"cards": 1}

    monkeypatch.setattr(month_plan, "_plan_with_month", boom)
    monkeypatch.setattr(service, "_list_cards", ok)
    monkeypatch.setattr(precompute, "matrix_body", boom)
    monkeypatch.setattr(precompute, "get_shared_redis_client", lambda *a, **k: redis)
    session: Any = _S()
    assert await precompute.warm_shop(session, SHOP) == 1


# ----------------------------------------------------------- A8 + A10 over the real routes


async def test_the_second_channel_split_call_does_not_recompute(redis, seller, seeded, monkeypatch):
    calls = {"n": 0}
    real = channel_split.channel_split

    async def spy(*a: Any, **k: Any) -> Any:
        calls["n"] += 1
        return await real(*a, **k)

    monkeypatch.setattr(channel_split, "channel_split", spy)
    await data_version.flush_pending()  # the seeding commit's own bump has landed
    first = await seller.get(f"{DEMO}/channel-split", params=PARAMS)
    second = await seller.get(f"{DEMO}/channel-split", params=PARAMS)
    assert first.status_code == second.status_code == 200
    assert second.json() == first.json()
    assert calls["n"] == 1
    await data_version.bump([seeded.shop_id])
    third = await seller.get(f"{DEMO}/channel-split", params=PARAMS)
    assert third.json() == first.json() and calls["n"] == 2


async def test_the_merged_endpoint_equals_the_two_old_responses(redis, seller, seeded):
    await data_version.flush_pending()
    old_split = (await seller.get(f"{DEMO}/channel-split", params=PARAMS)).json()
    old_products = (await seller.get(f"{DEMO}/channel-split/products", params=PARAMS)).json()
    merged = await seller.get(f"{DEMO}/channel-split/combined", params=PARAMS)
    assert merged.status_code == 200
    assert merged.json() == {"channel_split": old_split, "products": old_products}


async def test_the_merged_endpoint_equals_the_old_ones_without_a_cache(seller, seeded, monkeypatch):
    monkeypatch.setattr(read_cache, "get_shared_redis_client", lambda *a, **k: None)
    old_split = (await seller.get(f"{DEMO}/channel-split", params=PARAMS)).json()
    old_products = (await seller.get(f"{DEMO}/channel-split/products", params=PARAMS)).json()
    merged = (await seller.get(f"{DEMO}/channel-split/combined", params=PARAMS)).json()
    assert merged == {"channel_split": old_split, "products": old_products}


async def test_the_matrix_is_served_once_for_both_screens(redis, seller, seeded, monkeypatch):
    calls = {"n": 0}
    real = precompute.matrix_body

    async def spy(*a: Any, **k: Any) -> Any:
        calls["n"] += 1
        return await real(*a, **k)

    monkeypatch.setattr(precompute, "matrix_body", spy)
    await data_version.flush_pending()
    for _ in range(2):  # Đề xuất, then Dữ liệu shop
        assert (await seller.get(f"{DEMO}/matrix", params=PARAMS)).status_code == 200
    assert calls["n"] == 1


async def test_the_plan_window_reads_the_products_for_the_splits_own_dates(
    redis,
    seller,
    seeded,
    monkeypatch,
):
    seen: dict[str, Any] = {}
    keys: list[dict[str, Any]] = []
    real_cached = read_cache.cached_read

    async def split(*_a: Any, **_k: Any) -> Any:
        return {"from": "2026-11-01", "to": "2026-11-30"}

    async def products(*_a: Any, **k: Any) -> Any:
        seen.update(k)
        return {"rows": []}

    async def spy(shop_id: Any, route: str, params: Any, compute: Any, **k: Any) -> Any:
        keys.append({"route": route, **params})
        return await real_cached(shop_id, route, params, compute, **k)

    monkeypatch.setattr(channel_split, "channel_split", split)
    monkeypatch.setattr(channel_split, "channel_split_products", products)
    monkeypatch.setattr(read_cache, "cached_read", spy)
    await data_version.flush_pending()
    response = await seller.get(
        f"{DEMO}/channel-split/combined",
        params={"period": "plan", "month": "2026-01", "as_of": "2026-01-15"},
    )
    assert response.status_code == 200, response.text
    assert response.json()["channel_split"]["from"] == "2026-11-01"
    assert seen["period"] == "custom"
    assert seen["start"].isoformat() == "2026-11-01"
    assert seen["end"].isoformat() == "2026-11-30"
    for route in ("demo.channel_split", "demo.channel_split_products"):
        key = next(k for k in keys if k["route"] == route)
        assert key["month"] is None and key["as_of"] is None


@pytest.mark.parametrize(
    ("error", "status_code"),
    [
        (windows.InvalidWindow("no plan window"), 422),
        (queries.ProductNotFound("gone"), 404),
        (queries.NoShopeeData("shop"), 409),
    ],
)
async def test_a_refused_plan_split_gives_the_products_the_same_status(
    redis, seller, seeded, monkeypatch, error, status_code
):
    async def refuse(*_a: Any, **_k: Any) -> Any:
        raise error

    monkeypatch.setattr(channel_split, "channel_split", refuse)
    await data_version.flush_pending()
    response = await seller.get(f"{DEMO}/channel-split/combined", params={"period": "plan"})
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["channel_split"]["status_code"] == status_code
    assert body["products"] == {
        "status_code": status_code,
        "detail": body["channel_split"]["detail"],
    }


async def test_one_refused_part_does_not_fail_the_other(redis, seller, seeded, monkeypatch):
    async def refuse(*_a: Any, **_k: Any) -> Any:
        raise ValueError("bad window")

    monkeypatch.setattr(channel_split, "channel_split_products", refuse)
    await data_version.flush_pending()
    old_split = (await seller.get(f"{DEMO}/channel-split", params=PARAMS)).json()
    merged = await seller.get(f"{DEMO}/channel-split/combined", params=PARAMS)
    assert merged.status_code == 200
    body = merged.json()
    assert body["channel_split"] == old_split
    assert body["products"] == {
        "status_code": 422,
        "detail": {"code": "invalid_request", "message": "bad window"},
    }


async def test_a_released_quota_attempt_marks_a_bump(session, seeded):
    from juli_backend.services.reviewer import draft_quota

    await draft_quota.release(
        session, seeded.shop_id, draft_quota.CONTENT_DRAFT, "ref-1", 1, user_id=seeded.user.id
    )
    assert data_version.has_pending(session) is True


# ------------------------------------------------------------------ round 3: H-A, H-B, L-1, L-6


class _AsyncSession:
    """An async session over a real sync one: commit really fires the commit listeners."""

    def __init__(self, execute: Any = None) -> None:
        self.sync_session = _session()
        self.sync_session.connection()
        self._execute = execute

    async def __aenter__(self) -> _AsyncSession:
        return self

    async def __aexit__(self, *exc: Any) -> None:
        return None

    async def commit(self) -> None:
        self.sync_session.commit()

    async def rollback(self) -> None:
        self.sync_session.rollback()

    async def execute(self, *args: Any, **kwargs: Any) -> Any:
        return self._execute


class _Result:
    def __init__(self, rowcount: int = 1, rows: list[Any] | None = None) -> None:
        self.rowcount = rowcount
        self._rows = rows or []

    def all(self) -> list[Any]:
        return self._rows


async def test_bump_seeds_an_evicted_counter_so_it_never_restarts_at_one(redis):
    first = await _count(redis)
    redis.store.pop(data_version.key(SHOP))  # evicted
    assert await data_version.bump([SHOP], redis) is True
    value = int(redis.store[data_version.key(SHOP)])
    assert value > 1000  # a fresh random seed plus one, never 1
    assert value != first + 1
    assert await data_version.bump([SHOP], redis) is True
    assert int(redis.store[data_version.key(SHOP)]) == value + 1  # a live counter just counts


def test_a_job_that_ends_right_after_its_commit_still_bumps(redis, monkeypatch):
    """The Celery wrappers end with ``asyncio.run``: a bump task spawned by the last commit is
    cancelled with the loop unless the job awaits ``flush_pending`` (measure_all does)."""
    import asyncio

    from juli_backend.services.shop_proposals import measurement

    shop = types_shop(SHOP)

    async def listing(_session: Any) -> list[Any]:
        return [shop]

    async def measured(session: Any, shop_id: uuid.UUID, **_kw: Any) -> Any:
        data_version.bump_after_commit(session, shop_id)
        return measurement.MeasureCounts()

    monkeypatch.setattr(measurement, "list_shops", listing)
    monkeypatch.setattr(measurement, "measure_shop_proposals", measured)

    async def job() -> None:
        await measurement.measure_all(lambda: _AsyncSession())

    before = asyncio.run(_count(redis))
    asyncio.run(job())
    assert asyncio.run(_count(redis)) == before + 1


def types_shop(shop_id: uuid.UUID) -> Any:
    import types

    return types.SimpleNamespace(shop_id=shop_id, platform="shopee")


async def test_card_events_insert_marks_a_bump_only_when_a_row_was_written(redis):
    from datetime import UTC, datetime

    from juli_backend.services.card_events import writer

    spec = writer.EventSpec(
        shop_id=SHOP,
        card_id=None,
        event_type="proposed",
        actor="juli",
        occurred_at=datetime(2026, 11, 9, tzinfo=UTC),
        workflow_key="w",
        subject_type="card",
        subject_id="s",
        dedup_key="k1",
    )
    written: Any = _AsyncSession(_Result(rowcount=1))
    assert await writer.insert_event(written, spec) is True
    assert data_version.has_pending(written) is True
    duplicate: Any = _AsyncSession(_Result(rowcount=0))
    assert await writer.insert_event(duplicate, spec) is False
    assert data_version.has_pending(duplicate) is False


async def test_fill_queue_claim_and_release_mark_a_bump(redis):
    from juli_backend.services.shopee_recommendations import fill_queue

    token = uuid.uuid4()
    claimed: Any = _AsyncSession(_Result(rows=[(uuid.uuid4(),)]))
    ids = await fill_queue._claim(claimed, SHOP, token, _naive_now(), 5)
    assert len(ids) == 1
    assert data_version.has_pending(claimed) is True
    nothing: Any = _AsyncSession(_Result(rows=[]))
    assert await fill_queue._claim(nothing, SHOP, token, _naive_now(), 5) == []
    assert data_version.has_pending(nothing) is False
    released: Any = _AsyncSession(_Result(rowcount=2))
    count = await fill_queue.release_token_leases(
        released,
        shop_id=SHOP,
        token_ids={token},
    )
    assert count == 2
    assert data_version.has_pending(released) is True


def _naive_now() -> Any:
    from datetime import datetime

    return datetime(2026, 11, 9, 4, 0)


async def test_the_warm_lock_lets_one_warm_run_at_a_time(redis):
    import asyncio

    running = peak = 0

    async def one() -> None:
        nonlocal running, peak
        async with precompute._warm_gate():
            running += 1
            peak = max(peak, running)
            await asyncio.sleep(0.01)
            running -= 1

    await asyncio.gather(*(one() for _ in range(4)))
    assert peak == precompute.WARM_CONCURRENCY == 1


async def test_a_shop_has_at_most_one_queued_or_running_warm(redis, monkeypatch):
    import asyncio

    monkeypatch.setattr(precompute, "WARM_DELAY_SECONDS", 0.05)
    started: list[uuid.UUID] = []
    release = asyncio.Event()

    async def fake_warm(_factory: Any, shop_id: uuid.UUID) -> int:
        started.append(shop_id)
        await release.wait()
        return 1

    monkeypatch.setattr(precompute, "warm_one", fake_warm)
    factory = object  # never called: warm_one is replaced

    # a burst while the warm sleeps coalesces into the one that is queued
    for _ in range(5):
        precompute._schedule(factory, {SHOP})
    assert len(precompute._TASKS) == 1
    await asyncio.sleep(0.1)  # the warm woke and is running
    assert started == [SHOP]
    # a bump during the run is not queued behind it as a second task; it re-warms once at the end
    precompute._schedule(factory, {SHOP})
    precompute._schedule(factory, {SHOP})
    assert len(precompute._TASKS) == 1
    release.set()
    await asyncio.sleep(0.25)
    assert started == [SHOP, SHOP]
    await data_version.flush_pending()
    for task in list(precompute._TASKS):
        await task
    assert precompute._scheduled == set()
    assert precompute._warming == set()
    assert precompute._dirty == set()


# ------------------------------------------------------------ batch 9 t3: the cache leftovers


async def test_a_closed_session_drops_its_pending_bump_and_a_reused_one_bumps_once(redis):
    session = _session()
    session.connection()
    before = await _count(redis)
    data_version.bump_after_commit(session, SHOP)
    session.close()  # neither committed nor rolled back
    assert data_version.has_pending(session) is False
    session.connection()
    session.commit()  # the reused session commits an unrelated change
    await data_version.flush_pending()
    assert await _count(redis) == before  # the dropped write never bumps
    data_version.bump_after_commit(session, SHOP)
    session.commit()
    await data_version.flush_pending()
    assert await _count(redis) == before + 1  # once, not twice
    compute = Counter()
    await read_cache.cached_read(SHOP, "r", {}, compute, session=session)
    await read_cache.cached_read(SHOP, "r", {}, compute, session=session)
    assert compute.calls == 1  # not bypassing the cache either


def test_the_matrix_key_holds_the_hour_and_changes_at_the_hour_boundary():
    args = {"period": "auto", "month": None}
    before = datetime(2026, 12, 10, 8, 59, 59, tzinfo=UTC)
    after = datetime(2026, 12, 10, 9, 0, 0, tzinfo=UTC)
    first = precompute.matrix_params(args, "gmv", None, now=before)
    assert first["hour"] == "2026-12-10T08"
    assert first == precompute.matrix_params(args, "gmv", None, now=before)
    assert precompute.matrix_params(args, "gmv", None, now=after) != first
    assert read_cache.params_digest(first) != read_cache.params_digest(
        precompute.matrix_params(args, "gmv", None, now=after)
    )


async def test_a_read_right_after_a_write_in_this_process_sees_the_new_body(redis):
    state = {"v": 1}

    async def compute() -> dict[str, Any]:
        return {"v": state["v"]}

    assert (await read_cache.cached_read(SHOP, "r", {}, compute))["v"] == 1
    session = _session()
    session.connection()
    data_version.bump_after_commit(session, SHOP)
    state["v"] = 2  # the write
    session.commit()  # schedules the bump; no flush_pending: the read comes straight after
    assert (await read_cache.cached_read(SHOP, "r", {}, compute))["v"] == 2


async def test_a_read_does_not_wait_for_a_bump_of_another_shop(redis):
    session = _session()
    session.connection()
    data_version.bump_after_commit(session, OTHER)
    session.commit()
    compute = Counter()
    await read_cache.cached_read(SHOP, "r", {}, compute)
    await read_cache.cached_read(SHOP, "r", {}, compute)
    assert compute.calls == 1
    await data_version.flush_pending()


async def test_a_reader_that_times_out_does_not_cancel_the_writers_bump(redis, monkeypatch):
    state = {"v": 1}

    async def compute() -> dict[str, Any]:
        return {"v": state["v"]}

    assert (await read_cache.cached_read(SHOP, "r", {}, compute))["v"] == 1
    real_bump = data_version.bump
    finished = {"done": False}

    async def slow_bump(*a: Any, **k: Any) -> bool:
        await asyncio.sleep(0.2)
        ok = await real_bump(*a, **k)
        finished["done"] = True
        return ok

    monkeypatch.setattr(data_version, "bump", slow_bump)
    session = _session()
    session.connection()
    data_version.bump_after_commit(session, SHOP)
    state["v"] = 2
    session.commit()  # the bump is slower than the reader's patience
    budget_class = read_cache.RedisBudget
    monkeypatch.setattr(read_cache, "RedisBudget", lambda: budget_class(0.05))
    timed_out = await read_cache.cached_read(SHOP, "r", {}, compute)
    assert timed_out["v"] == 2  # budget spent: computed without the cache
    await data_version.flush_pending()
    assert finished["done"] is True  # the writer's bump was not cancelled
    monkeypatch.setattr(read_cache, "RedisBudget", budget_class)
    monkeypatch.setattr(data_version, "bump", real_bump)
    assert (await read_cache.cached_read(SHOP, "r", {}, compute))["v"] == 2


async def test_a_cancelled_reader_does_not_cancel_the_writers_bump(redis, monkeypatch):
    real_bump = data_version.bump
    finished = {"done": False}

    async def slow_bump(*a: Any, **k: Any) -> bool:
        await asyncio.sleep(0.1)
        ok = await real_bump(*a, **k)
        finished["done"] = True
        return ok

    monkeypatch.setattr(data_version, "bump", slow_bump)
    session = _session()
    session.connection()
    data_version.bump_after_commit(session, SHOP)
    session.commit()
    reader = asyncio.ensure_future(data_version.wait_inflight(SHOP))
    await asyncio.sleep(0.01)
    reader.cancel()  # a client disconnect
    await asyncio.gather(reader, return_exceptions=True)
    await data_version.flush_pending()
    assert finished["done"] is True


async def test_a_nested_rollback_keeps_the_outer_pending_bump_and_the_commit_bumps_once(redis):
    session = _session()
    session.connection()
    before = await _count(redis)
    data_version.bump_after_commit(session, SHOP)
    outer = session.begin_nested()
    data_version.bump_after_commit(session, OTHER)
    outer.rollback()  # the root transaction goes on: the listeners must not clear anything
    assert data_version.has_pending(session) is True
    inner = session.begin_nested()
    inner.commit()
    assert data_version.has_pending(session) is True
    await data_version.flush_pending()
    assert await _count(redis) == before  # nothing bumped before the real commit
    session.commit()
    await data_version.flush_pending()
    assert await _count(redis) == before + 1  # once
    assert data_version.has_pending(session) is False
