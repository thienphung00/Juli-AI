"""One-shot re-read days: register, hand out (>= 0.3.53), clear (GAP-g2-nov-unconfirmed)."""

from __future__ import annotations

import uuid
from datetime import date, datetime

import pytest

from juli_backend.models.ingest import IngestRawPayload
from juli_backend.services.ingest import oneshot_days, read_days
from tests.unit.test_connector_read_days import TODAY
from tests.unit.test_ingest_gateway import _shopee_tenant

SHOP = uuid.UUID(int=7)
OLD_A, OLD_B = date(2026, 9, 20), date(2026, 9, 25)


class FakeRedis:
    def __init__(self) -> None:
        self.hashes: dict[str, dict[str, str]] = {}
        self.ttl: dict[str, int] = {}
        self.calls = 0

    def hset(self, key, mapping):
        self.hashes.setdefault(key, {}).update(mapping)

    def hgetall(self, key):
        self.calls += 1
        return {k.encode(): v.encode() for k, v in self.hashes.get(key, {}).items()}

    def hdel(self, key, *fields):
        for f in fields:
            self.hashes.get(key, {}).pop(f, None)

    def hlen(self, key):
        return len(self.hashes.get(key, {}))

    def delete(self, key):
        self.hashes.pop(key, None)

    def expire(self, key, seconds):
        self.ttl[key] = seconds


@pytest.fixture
def redis(monkeypatch):
    fake = FakeRedis()
    monkeypatch.setattr(oneshot_days, "_client", lambda: fake)
    return fake


KEY = oneshot_days.key(SHOP, "shopee")


def test_a1_register_stores_sorted_days_sets_the_ttl_and_returns_the_set(redis):
    stored = oneshot_days.register(SHOP, "shopee", [OLD_B, OLD_A, OLD_A], today=TODAY)
    assert stored == [OLD_A, OLD_B]
    assert set(redis.hashes[KEY]) == {"2026-09-20", "2026-09-25"}
    assert redis.ttl[KEY] == 45 * 24 * 3600
    assert oneshot_days.register(SHOP, "shopee", [date(2026, 9, 1)], today=TODAY) == [
        date(2026, 9, 1),
        OLD_A,
        OLD_B,
    ]


@pytest.mark.parametrize(
    ("bad", "why"),
    [
        (date(2026, 11, 20), "future"),
        (TODAY, "window"),
        (date(2026, 10, 20), "window"),  # 30 days back: still inside the normal window
        (date(2026, 8, 10), "90"),
    ],
)
def test_a1_register_refuses_future_in_window_and_old_days_and_stores_nothing(redis, bad, why):
    with pytest.raises(ValueError, match=why):
        oneshot_days.register(SHOP, "shopee", [OLD_A, bad], today=TODAY)
    assert redis.hashes == {}


def test_a1_the_edges_of_the_allowed_range_are_accepted(redis):
    edges = [date(2026, 10, 19), date(2026, 8, 21)]  # 31 and 90 days back
    assert oneshot_days.register(SHOP, "shopee", edges, today=TODAY) == sorted(edges)


def test_a1_register_without_redis_says_so(monkeypatch):
    monkeypatch.setattr(oneshot_days, "_client", lambda: None)
    with pytest.raises(RuntimeError, match="REDIS_URL") as excinfo:
        oneshot_days.register(SHOP, "shopee", [OLD_A], today=TODAY)
    assert "REDIS_URL" in str(excinfo.value)


def test_a1_the_owner_script_prints_the_stored_days_and_refuses_bad_ones(
    redis, capsys, monkeypatch
):
    import importlib.util
    import pathlib

    path = pathlib.Path(__file__).parents[2] / "scripts" / "register_oneshot_days.py"
    spec = importlib.util.spec_from_file_location("register_oneshot_days", path)
    assert spec and spec.loader
    script = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(script)
    monkeypatch.setattr(script, "vietnam_today", lambda: TODAY)
    assert script.main(["--shop", str(SHOP), "--days", "2026-09-25,2026-09-20"]) == 0
    assert capsys.readouterr().out.strip() == f"{SHOP}: oneshot_days=['2026-09-20', '2026-09-25']"
    assert script.main(["--shop", str(SHOP), "--days", "2026-11-18"]) == 1
    assert "refused" in capsys.readouterr().out
    assert script.main(["--shop", str(SHOP), "--show"]) == 0
    assert "2026-09-20" in capsys.readouterr().out


REG_AT = datetime(2026, 11, 19, 2, 0)


def _payload(shop_id, version, start, end, received):
    return IngestRawPayload(
        id=uuid.uuid4(),
        shop_id=shop_id,
        platform="shopee",
        dataset="order_lines",
        source="extension",
        source_version=version,
        captured_at=received,
        received_at=received,
        period_start=start,
        period_end=end,
        granularity="day",
        order_type="none",
        content_hash=uuid.uuid4().hex,
        row_count=0,
        payload={},
    )


async def _answer(session, shop_id, version):
    return await read_days.read_days(session, shop_id, "shopee", connector_version=version)


async def _setup(session, redis, monkeypatch, days=(OLD_A, OLD_B)):
    monkeypatch.setattr(read_days, "vietnam_today", lambda now=None: TODAY)
    _, shop = await _shopee_tenant(session)
    oneshot_days.register(shop.id, "shopee", list(days), today=TODAY, now=REG_AT)
    return shop


def _missing(answer):
    entry = answer["datasets"].get("order_lines_oneshot")
    return entry["missing"] if entry else None


async def test_a2_read_days_adds_the_dataset_for_0_3_53_and_leaves_0_3_47_unchanged(
    session, redis, monkeypatch
):
    monkeypatch.setattr(read_days, "vietnam_today", lambda now=None: TODAY)
    _, shop = await _shopee_tenant(session)
    before = await _answer(session, shop.id, "0.3.47")
    oneshot_days.register(shop.id, "shopee", [OLD_A, OLD_B], today=TODAY, now=REG_AT)
    assert await _answer(session, shop.id, "0.3.47") == before
    assert _missing(await _answer(session, shop.id, "0.3.53")) == ["2026-09-20", "2026-09-25"]


async def test_a2_below_0_3_53_no_redis_and_no_sql_call(session, redis, monkeypatch):
    shop = await _setup(session, redis, monkeypatch)
    redis.calls = 0
    statements: list[str] = []
    from sqlalchemy import event

    engine = session.get_bind()
    sync = getattr(engine, "sync_engine", engine)
    event.listen(sync, "before_cursor_execute", lambda *a: statements.append(a[2]))
    assert await oneshot_days.days_for(session, shop.id, "shopee", "0.3.47") == []
    # D654: 0.3.51 (the ShopeeAnalytics keyword-page release) has no one-shot reader
    assert await oneshot_days.days_for(session, shop.id, "shopee", "0.3.51") == []
    # ETL-B9's 0.3.52 shipped first and has no one-shot reader either
    assert await oneshot_days.days_for(session, shop.id, "shopee", "0.3.52") == []
    assert await oneshot_days.days_for(session, shop.id, "shopee", None) == []
    assert redis.calls == 0
    assert statements == []


async def test_a3_a_covering_post_from_0_3_53_drops_the_day_on_the_next_read(
    session, redis, monkeypatch
):
    shop = await _setup(session, redis, monkeypatch)
    got = datetime(2026, 11, 19, 3, 0)  # after the registration
    session.add(_payload(shop.id, "0.3.53", date(2026, 9, 18), date(2026, 9, 22), got))
    await session.flush()
    assert _missing(await _answer(session, shop.id, "0.3.53")) == ["2026-09-25"]
    assert list(redis.hashes[oneshot_days.key(shop.id, "shopee")]) == [
        "2026-09-25"
    ]  # dropped from Redis too
    session.add(_payload(shop.id, "0.3.51", OLD_B, OLD_B, got))  # D654: below the gate
    await session.flush()
    assert _missing(await _answer(session, shop.id, "0.3.53")) == ["2026-09-25"]
    session.add(_payload(shop.id, "0.3.53", OLD_B, OLD_B, got))
    await session.flush()
    assert _missing(await _answer(session, shop.id, "0.3.53")) is None
    assert oneshot_days.key(shop.id, "shopee") not in redis.hashes  # empty hash: key deleted


async def test_a3_a_0_3_47_post_does_not_drop_the_day(session, redis, monkeypatch):
    shop = await _setup(session, redis, monkeypatch)
    got = datetime(2026, 11, 19, 3, 0)
    session.add(_payload(shop.id, "0.3.47", date(2026, 9, 1), date(2026, 9, 30), got))
    session.add(_payload(shop.id, "0.3.9", date(2026, 9, 1), date(2026, 9, 30), got))
    await session.flush()
    assert _missing(await _answer(session, shop.id, "0.3.53")) == ["2026-09-20", "2026-09-25"]
    assert len(redis.hashes[oneshot_days.key(shop.id, "shopee")]) == 2


async def test_a3_a_post_received_before_the_registration_does_not_drop_the_day(
    session, redis, monkeypatch
):
    shop = await _setup(session, redis, monkeypatch)
    early = datetime(2026, 11, 19, 1, 0)  # before REG_AT
    session.add(_payload(shop.id, "0.3.53", date(2026, 9, 1), date(2026, 9, 30), early))
    await session.flush()
    assert _missing(await _answer(session, shop.id, "0.3.53")) == ["2026-09-20", "2026-09-25"]


async def test_a3_other_datasets_and_other_shops_do_not_drop_the_day(session, redis, monkeypatch):
    shop = await _setup(session, redis, monkeypatch)
    got = datetime(2026, 11, 19, 3, 0)
    wrong = _payload(shop.id, "0.3.53", date(2026, 9, 1), date(2026, 9, 30), got)
    wrong.dataset = "order_income"
    session.add(wrong)
    session.add(_payload(uuid.uuid4(), "0.3.53", date(2026, 9, 1), date(2026, 9, 30), got))
    await session.flush()
    assert _missing(await _answer(session, shop.id, "0.3.53")) == ["2026-09-20", "2026-09-25"]


def test_redis_errors_never_break_the_answer(monkeypatch):
    from redis.exceptions import RedisError

    class Broken:
        def hgetall(self, key):
            raise RedisError("down")

        def hdel(self, key, *fields):
            raise RedisError("down")

    assert oneshot_days.registered(SHOP, "shopee", client=Broken()) == {}
    oneshot_days.drop(SHOP, "shopee", [OLD_A], client=Broken())  # no raise
