"""batch-1201-c A1 (deploy 1, server only): the read-days answer for Connector 0.3.36 / 0.3.37.

- R1: Connector < 0.3.38 gets no ``order_income_unsettled`` day list (it re-queues every completed
  order from it); the unsettled refs stay, and a settled order is never among them
- R2: an unpaid order is handed out again 1, 2, 4, 7 days after a try, then every 7, never dropped
- R6: a multi-day post marks no day of a per-day dataset
- R13: payment coverage is judged by settlements, not by post dates
- R14: a computer that spent its budget or is blocked holds no hole day a healthy one could read

Synthetic values only (SQLite).
"""

from __future__ import annotations

import uuid
from datetime import UTC, date, datetime, timedelta

import pytest

from juli_backend.services.ingest import read_day_claims as claims
from juli_backend.services.ingest import read_days, unpaid_retry
from juli_backend.services.ingest.rate_limit import InMemoryRateGate, set_ingest_rate_gate
from tests.support.api import client_for
from tests.unit.test_connector_read_days import (
    NOW_UTC,
    TODAY,
    _order_line,
    _post,
    _seed_unsettled,
    _settled,
)
from tests.unit.test_ingest_gateway import _paired_client, _shopee_tenant

SHOP = uuid.uuid4()
A, B = uuid.uuid4(), uuid.uuid4()


@pytest.fixture(autouse=True)
def stores(monkeypatch):
    monkeypatch.setenv("CONNECTOR_MIN_VERSION", "0.0.0")
    set_ingest_rate_gate(InMemoryRateGate())
    claims.set_read_day_claim_store(claims.InMemoryReadDayClaims())
    unpaid_retry.set_unpaid_retry_store(unpaid_retry.InMemoryUnpaidRetries())
    yield
    unpaid_retry.set_unpaid_retry_store(None)
    claims.set_read_day_claim_store(None)
    set_ingest_rate_gate(None)


async def _tokens(session, ext, user, shop, n: int) -> list[dict[str, str]]:
    out = []
    for _ in range(n):
        app_code = await _paired_client(session, shop, user)
        paired = await ext.post("/v1/ingest/pair", json={"code": app_code[1], "platform": "shopee"})
        assert paired.status_code == 200, paired.text
        out.append({"Authorization": f"Bearer {paired.json()['token']}"})
    return out


# -- R1 -------------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("version", "day_list"),
    [("0.3.36", False), ("0.3.37", False), ("0.3.38", True), ("0.4.0", True), (None, False)],
)
async def test_r1_the_day_list_goes_only_to_0_3_38_and_the_refs_to_every_version(
    session, monkeypatch, version, day_list
):
    monkeypatch.setattr(read_days, "vietnam_today", lambda now=None: TODAY)
    _user, shop = await _shopee_tenant(session)
    await _seed_unsettled(session, shop.id)
    answer = await read_days.read_days(
        session, shop.id, "shopee", now=NOW_UTC, connector_version=version
    )
    assert (read_days.ORDER_INCOME_UNSETTLED in answer["datasets"]) is day_list
    refs = answer["unsettled_orders"]
    assert sorted(r[0] for day_refs in refs.values() for r in day_refs) == ["a", "d"]
    assert "b" * 64 not in [r for day_refs in refs.values() for r in day_refs]  # settled


async def test_r1_the_route_reads_the_version_header(session, monkeypatch):
    monkeypatch.setattr(read_days, "vietnam_today", lambda now=None: TODAY)
    user, shop = await _shopee_tenant(session)
    await _seed_unsettled(session, shop.id)
    app, _ = await _paired_client(session, shop, user)
    async with client_for(app) as ext:
        old, new = await _tokens(session, ext, user, shop, 2)
        got_old = await ext.get(
            "/v1/connector/shopee/read-days", headers={**old, "X-Connector-Version": "0.3.37"}
        )
        unpaid_retry.set_unpaid_retry_store(unpaid_retry.InMemoryUnpaidRetries())
        claims.set_read_day_claim_store(claims.InMemoryReadDayClaims())
        got_new = await ext.get(
            "/v1/connector/shopee/read-days", headers={**new, "X-Connector-Version": "0.3.38"}
        )
    assert got_old.status_code == 200, got_old.text
    body_old, body_new = got_old.json(), got_new.json()
    assert read_days.ORDER_INCOME_UNSETTLED not in body_old["datasets"]
    assert body_old["unsettled_orders"] == body_new["unsettled_orders"]
    assert body_new["datasets"][read_days.ORDER_INCOME_UNSETTLED]["missing"] == sorted(
        body_new["unsettled_orders"]
    )


# -- R2 -------------------------------------------------------------------------------------------
# fix1 (F1): a hand-out is no longer a try (``due_only`` / ``note_handed_out`` are gone); a try is
# counted on evidence (``note_tries``, see test_connector_read_days_1201c_fix1.py). The pause rules
# themselves are unchanged and pinned here on the new functions.


async def test_r2_an_unpaid_order_is_handed_out_after_1_2_4_7_days_then_every_7():
    start = date(2026, 11, 1)
    handed: list[int] = []
    refs = [("r1", date(2026, 10, 30))]
    for offset in range(30):
        today = start + timedelta(days=offset)
        if await unpaid_retry.due_refs(refs, shop_id=SHOP, today=today):
            handed.append(offset)
            await unpaid_retry.note_tries(["r1"], shop_id=SHOP, day=today)
    # gaps 1, 2, 4, 7, 7, 7: never stopped inside the 30 days
    assert handed == [0, 1, 3, 7, 14, 21, 28]


async def test_r2_each_order_keeps_its_own_pause_and_a_new_one_is_due_at_once():
    today = date(2026, 11, 10)
    await unpaid_retry.note_tries(["r1"], shop_id=SHOP, day=today)
    both = [("r1", date(2026, 11, 1)), ("r2", date(2026, 11, 2))]
    assert await unpaid_retry.due_refs(both, shop_id=SHOP, today=today) == [
        ("r2", date(2026, 11, 2))
    ]


class _NoStore:
    async def load(self, keys):
        return None

    async def save(self, values, ttl_seconds):
        raise AssertionError("never called without a store")  # pragma: no cover

    async def delete(self, keys):
        raise AssertionError("never called without a store")  # pragma: no cover


async def test_r2_without_redis_nothing_is_paused():
    unpaid_retry.set_unpaid_retry_store(_NoStore())
    refs = [("r1", date(2026, 11, 1))]
    assert await unpaid_retry.due_refs(refs, shop_id=SHOP, today=date(2026, 11, 10)) == refs


class _FakeRedis:
    def __init__(self, fail: bool = False):
        self.data: dict[str, str] = {}
        self.ttls: set[int] = set()
        self.fail = fail

    async def mget(self, keys):
        from redis.exceptions import ConnectionError as RedisConnectionError

        if self.fail:
            raise RedisConnectionError("down")
        return [self.data.get(k) for k in keys]

    async def delete(self, *keys):
        for key in keys:
            self.data.pop(key, None)

    def pipeline(self, transaction):
        redis = self

        class _Pipe:
            ops: list = []

            def set(self, key, value, ex):
                redis.ttls.add(ex)
                self.ops.append((key, value))

            async def execute(self):
                redis.data.update(dict(self.ops))
                return [True] * len(self.ops)

        pipe = _Pipe()
        pipe.ops = []
        return pipe


async def test_r2_redis_keeps_the_tries_past_the_window_and_degrades_on_an_error(caplog):
    redis = _FakeRedis()
    unpaid_retry.set_unpaid_retry_store(unpaid_retry.RedisUnpaidRetries(redis))
    today = date(2026, 11, 10)
    refs = [("r1", date(2026, 11, 1))]
    assert await unpaid_retry.due_refs(refs, shop_id=SHOP, today=today) == refs
    await unpaid_retry.note_tries(["r1"], shop_id=SHOP, day=today)
    assert list(redis.data.values()) == ["1|2026-11-11"]
    assert redis.ttls == {int(unpaid_retry.RECORD_TTL.total_seconds())}
    assert unpaid_retry.RECORD_TTL > timedelta(days=read_days.WINDOW_DAYS)
    assert await unpaid_retry.due_refs(refs, shop_id=SHOP, today=today) == []
    unpaid_retry.set_unpaid_retry_store(unpaid_retry.RedisUnpaidRetries(_FakeRedis(fail=True)))
    with caplog.at_level("WARNING"):
        assert await unpaid_retry.due_refs(refs, shop_id=SHOP, today=today) == refs
    assert any(r.getMessage() == "unpaid_retry_unavailable" for r in caplog.records)


# -- R6 -------------------------------------------------------------------------------------------


async def test_r6_a_multi_day_post_marks_no_day_of_a_per_day_dataset(session, monkeypatch):
    monkeypatch.setattr(read_days, "vietnam_today", lambda now=None: TODAY)
    _user, shop = await _shopee_tenant(session)
    d = date
    session.add_all(
        [
            _post(shop.id, "ads_campaign_period", d(2026, 11, 12), d(2026, 11, 12)),
            _post(shop.id, "ads_campaign_period", d(2026, 11, 12), d(2026, 11, 14)),
            _post(shop.id, "ads_campaign_period", d(2026, 11, 10), d(2026, 11, 18)),
            _post(shop.id, "item_traffic_sources", d(2026, 11, 12), d(2026, 11, 18)),
            _post(shop.id, "affiliate_shop_period", d(2026, 11, 1), d(2026, 11, 7)),
            # batch-1202-a1 R6: a 7 / 30-day shop totals post reads only the days it stored a row
            # for (none here); see test_connector_read_days.py test_b1202_r6_shop_totals_...
            _post(shop.id, "shop_overview", d(2026, 10, 20), d(2026, 11, 18)),
        ]
    )
    await session.commit()
    missing = read_days.missing_by_dataset(
        await read_days.covered_days(session, shop.id, "shopee", TODAY), TODAY
    )
    ads = missing["ads_campaign_period"]["missing"]
    assert "2026-11-12" not in ads  # its own 1-day post
    assert {"2026-11-13", "2026-11-14", "2026-11-15", "2026-11-16"} <= set(ads)
    assert len(ads) == 29
    assert len(missing["item_traffic_sources"]["missing"]) == 30
    assert len(missing["affiliate_shop_period"]["missing"]) == 30
    assert len(missing["shop_overview"]["missing"]) == 30
    assert read_days.PER_DAY_DATASETS <= set(read_days.DAILY_DATASETS)


# -- R13 ------------------------------------------------------------------------------------------


async def test_r13_payment_days_are_judged_by_settlements_not_post_dates(session, monkeypatch):
    monkeypatch.setattr(read_days, "vietnam_today", lambda now=None: TODAY)
    _user, shop = await _shopee_tenant(session)
    await _seed_unsettled(session, shop.id)  # unpaid and due: a (10/11), d (9/11)
    # payment posts are dated the day they were read, never the order day
    session.add(_post(shop.id, "order_income", date(2026, 11, 18), date(2026, 11, 18)))
    # fix1 (F4): a payment day counts only once its order list was read (here: the whole window)
    session.add(_post(shop.id, "order_lines", date(2026, 10, 20), date(2026, 11, 18)))
    await session.commit()
    covered = await read_days.covered_days(session, shop.id, "shopee", TODAY, now=NOW_UTC)
    missing = read_days.missing_by_dataset(covered, TODAY)
    assert missing["order_income"] == {"missing": ["2026-11-09", "2026-11-10"]}
    session.add_all([_settled(shop.id, "a" * 64), _settled(shop.id, "d" * 64)])
    await session.commit()
    covered = await read_days.covered_days(session, shop.id, "shopee", TODAY, now=NOW_UTC)
    assert "order_income" not in read_days.missing_by_dataset(covered, TODAY)
    held = await read_days.covered_days(
        session, shop.id, "shopee", TODAY, extension_only=False, now=NOW_UTC
    )
    assert len(held["order_income"]) == 30


async def test_r13_an_order_not_yet_due_is_no_hole(session, monkeypatch):
    monkeypatch.setattr(read_days, "vietnam_today", lambda now=None: TODAY)
    _user, shop = await _shopee_tenant(session)
    d = datetime
    session.add(_order_line(shop.id, "c" * 64, d(2026, 11, 17, 9), completed=d(2026, 11, 18, 20)))
    session.add(_post(shop.id, "order_lines", date(2026, 10, 20), date(2026, 11, 18)))  # F4
    await session.commit()
    covered = await read_days.covered_days(session, shop.id, "shopee", TODAY, now=NOW_UTC)
    assert "order_income" not in read_days.missing_by_dataset(covered, TODAY)


# -- R14 ------------------------------------------------------------------------------------------


def _holes() -> dict:
    return {
        "as_of": "2026-11-19",
        "window_days": 30,
        "datasets": {
            "shop_overview": {"missing": ["2026-11-17", "2026-11-18"]},
            "item_traffic_sources": {"missing": ["2026-11-10"]},
        },
        "unsettled_orders": {"2026-11-05": ["r1"]},
    }


T0 = datetime(2026, 11, 19, 1, 0, tzinfo=UTC)


async def test_r14_a_holder_that_reported_since_its_claim_frees_its_days():
    first = await claims.claim_holes(_holes(), shop_id=SHOP, token_id=A, now=T0)
    assert first["datasets"] == _holes()["datasets"] and first["unsettled_orders"]
    later = T0 + timedelta(hours=1)
    before = {str(A): (T0 - timedelta(minutes=5)).timestamp()}
    kept = await claims.claim_holes(_holes(), shop_id=SHOP, token_id=B, now=later, released=before)
    assert kept["datasets"] == {} and "unsettled_orders" not in kept
    after = {str(A): (T0 + timedelta(minutes=45)).timestamp()}
    taken = await claims.claim_holes(_holes(), shop_id=SHOP, token_id=B, now=later, released=after)
    assert taken["datasets"] == _holes()["datasets"]
    assert taken["unsettled_orders"] == {"2026-11-05": ["r1"]}


async def test_r14_a_spent_computer_gets_and_leases_nothing_a_blocked_one_leases_no_page():
    spent = await claims.claim_holes(
        _holes(), shop_id=SHOP, token_id=A, now=T0, unavailable=claims.EVERYTHING
    )
    assert spent["datasets"] == {} and "unsettled_orders" not in spent
    # fix1 (F3): a blocked computer still gets its blocked pages' holes (a cleared block gives
    # them back) but never leases them, so a healthy computer still gets them below
    blocked = await claims.claim_holes(
        _holes(),
        shop_id=SHOP,
        token_id=A,
        now=T0,
        unavailable=frozenset({"item_traffic_sources", claims.UNSETTLED}),
    )
    assert blocked["datasets"] == _holes()["datasets"]
    assert blocked["unsettled_orders"] == {"2026-11-05": ["r1"]}
    healthy = await claims.claim_holes(_holes(), shop_id=SHOP, token_id=B, now=T0)
    assert healthy["datasets"] == {"item_traffic_sources": {"missing": ["2026-11-10"]}}
    assert healthy["unsettled_orders"] == {"2026-11-05": ["r1"]}


async def test_r14_refs_are_leased_by_day_even_without_the_day_list():
    first = await claims.claim_holes(_holes(), shop_id=SHOP, token_id=A, now=T0)
    second = await claims.claim_holes(_holes(), shop_id=SHOP, token_id=B, now=T0)
    assert first["unsettled_orders"] == {"2026-11-05": ["r1"]}
    assert "order_income_unsettled" not in first["datasets"]
    assert "unsettled_orders" not in second


def _tick(result: str, outcomes: dict[str, str]) -> dict:
    return {
        "platform": "shopee",
        "kind": "run",
        "trigger": "reread",
        "result": result,
        "day": "2026-11-19",
        "outcomes": outcomes,
        "source_version": "0.3.37",
    }


async def _holes_of(body: dict) -> set[tuple[str, str]]:
    return {(ds, d) for ds, e in body["datasets"].items() for d in e["missing"]}


@pytest.mark.parametrize(
    ("result", "outcomes", "a_after"),
    [
        ("budget_spent", {"ads": "waiting_budget"}, "nothing"),
        ("finished", {"item_traffic": "blocked:login"}, "no_item_traffic"),
    ],
)
async def test_r14_two_tokens_a_spent_or_blocked_computer_hands_its_days_to_the_other(
    session, monkeypatch, result, outcomes, a_after
):
    monkeypatch.setattr(read_days, "vietnam_today", lambda now=None: TODAY)
    user, shop = await _shopee_tenant(session)
    app, _ = await _paired_client(session, shop, user)
    version = {"X-Connector-Version": "0.3.37"}
    async with client_for(app) as ext:
        tok_a, tok_b = await _tokens(session, ext, user, shop, 2)
        first = (
            await ext.get("/v1/connector/shopee/read-days", headers={**tok_a, **version})
        ).json()
        idle = (
            await ext.get("/v1/connector/shopee/read-days", headers={**tok_b, **version})
        ).json()
        assert await _holes_of(first) and not await _holes_of(idle)  # A holds the leases
        posted = await ext.post(
            "/v1/ingest/connector-ticks", json=_tick(result, outcomes), headers={**tok_a, **version}
        )
        assert posted.status_code == 202, posted.text
        healthy = (
            await ext.get("/v1/connector/shopee/read-days", headers={**tok_b, **version})
        ).json()
        again = (
            await ext.get("/v1/connector/shopee/read-days", headers={**tok_a, **version})
        ).json()
    taken = await _holes_of(healthy)
    assert taken  # B now gets what A could not read
    if a_after == "nothing":
        assert taken == await _holes_of(first)
        assert again["datasets"] == {}
    else:
        assert "item_traffic_sources" in healthy["datasets"]
        # B holds them now; blocked A gets no day another computer holds (fix1 F3)
        assert "item_traffic_sources" not in again["datasets"]
