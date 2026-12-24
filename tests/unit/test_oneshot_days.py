"""One-shot re-read days: register, hand out (>= 0.3.50), clear (GAP-g2-nov-unconfirmed)."""

from __future__ import annotations

import uuid
from datetime import UTC, date, datetime

import pytest

from juli_backend.services.ingest import gateway, oneshot_days, read_days
from juli_backend.services.ingest.mapping import dataset_spec
from juli_backend.services.ingest.schemas import IngestBody
from tests.unit.test_connector_read_days import TODAY
from tests.unit.test_ingest_gateway import _shopee_tenant

SHOP = uuid.UUID(int=7)
OLD_A, OLD_B = date(2026, 9, 20), date(2026, 9, 25)


class FakeRedis:
    def __init__(self) -> None:
        self.sets: dict[str, set[str]] = {}
        self.ttl: dict[str, int] = {}
        self.smembers_calls = 0

    def sadd(self, key, *values):
        self.sets.setdefault(key, set()).update(values)

    def srem(self, key, *values):
        self.sets.get(key, set()).difference_update(values)

    def smembers(self, key):
        self.smembers_calls += 1
        return {v.encode() for v in self.sets.get(key, set())}

    def scard(self, key):
        return len(self.sets.get(key, set()))

    def delete(self, key):
        self.sets.pop(key, None)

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
    assert redis.sets[KEY] == {"2026-09-20", "2026-09-25"}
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
    assert redis.sets == {}


def test_a1_the_edges_of_the_allowed_range_are_accepted(redis):
    edges = [date(2026, 10, 19), date(2026, 8, 21)]  # 31 and 90 days back
    assert oneshot_days.register(SHOP, "shopee", edges, today=TODAY) == sorted(edges)


def test_a1_register_without_redis_says_so(monkeypatch):
    monkeypatch.setattr(oneshot_days, "_client", lambda: None)
    with pytest.raises(RuntimeError, match="REDIS_URL"):
        oneshot_days.register(SHOP, "shopee", [OLD_A], today=TODAY)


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


async def test_a2_days_for_hands_out_from_0_3_50_only_and_never_asks_redis_below(redis):
    oneshot_days.register(SHOP, "shopee", [OLD_A], today=TODAY)
    redis.smembers_calls = 0
    for old in ("0.3.47", "0.3.49", None, "garbage"):
        assert await oneshot_days.days_for(SHOP, "shopee", old) == []
    assert redis.smembers_calls == 0
    assert await oneshot_days.days_for(SHOP, "shopee", "0.3.50") == [OLD_A]
    assert redis.smembers_calls == 1


async def test_a2_read_days_adds_the_dataset_for_0_3_50_and_leaves_0_3_47_unchanged(
    session, redis, monkeypatch
):
    monkeypatch.setattr(read_days, "vietnam_today", lambda now=None: TODAY)
    _, shop = await _shopee_tenant(session)
    before = await read_days.read_days(session, shop.id, "shopee", connector_version="0.3.47")
    oneshot_days.register(shop.id, "shopee", [OLD_A, OLD_B], today=TODAY)
    after = await read_days.read_days(session, shop.id, "shopee", connector_version="0.3.47")
    assert after == before
    assert "order_lines_oneshot" not in after["datasets"]  # type: ignore[operator]
    new = await read_days.read_days(session, shop.id, "shopee", connector_version="0.3.50")
    assert new["datasets"]["order_lines_oneshot"] == {  # type: ignore[index]
        "missing": ["2026-09-20", "2026-09-25"]
    }


def test_a3_clear_covered_removes_only_covered_days_and_deletes_an_empty_key(redis):
    oneshot_days.register(SHOP, "shopee", [OLD_A, OLD_B], today=TODAY)
    assert oneshot_days.clear_covered(SHOP, "shopee", date(2026, 9, 1), OLD_A) == [OLD_A]
    assert redis.sets[KEY] == {"2026-09-25"}
    assert oneshot_days.clear_covered(SHOP, "shopee", date(2026, 9, 26), date(2026, 9, 30)) == []
    assert oneshot_days.clear_covered(SHOP, "shopee", OLD_B, OLD_B) == [OLD_B]  # edge inclusive
    assert KEY not in redis.sets


async def test_a3_clear_after_post_clears_from_0_3_50_and_not_from_0_3_47(redis):
    oneshot_days.register(SHOP, "shopee", [OLD_A], today=TODAY)
    assert await oneshot_days.clear_after_post(SHOP, "shopee", "0.3.47", OLD_A, OLD_A) == []
    assert redis.sets[KEY] == {"2026-09-20"}
    assert await oneshot_days.clear_after_post(SHOP, "shopee", "0.3.50", OLD_A, OLD_A) == [OLD_A]
    assert KEY not in redis.sets


async def test_a3_an_order_lines_post_through_the_gateway_clears_the_covered_day(session, redis):
    _, shop = await _shopee_tenant(session)
    oneshot_days.register(shop.id, "shopee", [OLD_A, OLD_B], today=TODAY)
    spec = dataset_spec("shopee", "order_lines")
    assert spec is not None

    def body(version: str) -> IngestBody:
        return IngestBody.model_validate(
            {
                "source": "extension",
                "source_version": version,
                "captured_at": datetime(2026, 11, 19, 3, 0, tzinfo=UTC).isoformat(),
                "period": {"start": "2026-09-18", "end": "2026-09-22", "granularity": "day"},
                "order_type": "placed",
                "rows": [],
            }
        )

    prov = {"shop_id": shop.id, "platform": "shopee"}
    key = oneshot_days.key(shop.id, "shopee")
    await gateway._write(session, spec, [], body("0.3.47"), "none", prov)
    assert redis.sets[key] == {"2026-09-20", "2026-09-25"}
    await gateway._write(session, spec, [], body("0.3.50"), "none", prov)
    assert redis.sets[key] == {"2026-09-25"}


def test_redis_errors_never_break_the_answer_or_the_post(monkeypatch):
    from redis.exceptions import RedisError

    class Broken:
        def smembers(self, key):
            raise RedisError("down")

    assert oneshot_days.registered(SHOP, "shopee", client=Broken()) == []
    assert oneshot_days.clear_covered(SHOP, "shopee", OLD_A, OLD_B, client=Broken()) == []
