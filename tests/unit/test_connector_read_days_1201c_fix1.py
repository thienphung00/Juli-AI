"""batch-1201-c fix1: the verifier's findings F1-F9 on the deploy-1 server changes.

- F1: handing out an unpaid order's ref never pauses it by itself; a try counts only on evidence
  that a computer read that order (its run report says the payment page ran and found an order
  not final, and its own order-list post of that run covers the order's day), at most the
  Connector's 40 a run; a blocked, spent or old computer never delays another one
- F2: the 300 cap applies after the pause filter, the least-tried refs first
- F3: "spent" is judged by the run's own day and a later report does not clear it; a computer
  with blocked pages still gets their holes (never leased), so a cleared block gives them back
- F4: a payment day with nothing read is not held (unknown stays unknown)
- F5: the screen's "held" counts multi-day posts again; a dataset the installed Connector has no
  re-read path for never shows "reading" for ever
- F6: a failed refusal audit write never changes the answer
- F7: read paths never write keyword roles
- F8: an older capture never replaces the newer period fields; ``complete=false`` marks no day read
- F9: the Redis lease takeover is atomic

Synthetic values only (SQLite).
"""

from __future__ import annotations

import uuid
from datetime import UTC, date, datetime, timedelta
from typing import Any

import pytest
from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError

from juli_backend.models.ingest import IngestRawPayload, IngestToken
from juli_backend.models.shop_keywords import ShopKeywordSeed
from juli_backend.services import ingest as svc
from juli_backend.services.ingest import market, read_days, unpaid_retry
from juli_backend.services.ingest import read_day_claims as claims
from juli_backend.services.ingest.rate_limit import InMemoryRateGate, set_ingest_rate_gate
from juli_backend.services.ops.access import OpsRoleMissing
from tests.support.api import client_for
from tests.unit.test_connector_read_days import (
    NOW_UTC,
    TODAY,
    _order_line,
    _post,
    _seed_unsettled,
)
from tests.unit.test_ingest_gateway import _paired_client, _shopee_tenant
from tests.unit.test_ingest_gateway_1201c import (
    _ads_day,
    _connector_body,
    _connector_programme,
    _status,
)
from tests.unit.test_shopee_file_datasets import _ingest, _shop

URL = "/v1/connector/shopee/read-days"
V37 = {"X-Connector-Version": "0.3.37"}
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


async def _tokens(session, ext, user, shop, n: int) -> list[tuple[dict[str, str], uuid.UUID]]:
    """``n`` paired computers of the shop: (auth header, token id)."""
    out: list[tuple[dict[str, str], uuid.UUID]] = []
    seen: set[uuid.UUID] = set()
    for _ in range(n):
        _app, code = await _paired_client(session, shop, user)
        paired = await ext.post("/v1/ingest/pair", json={"code": code, "platform": "shopee"})
        assert paired.status_code == 200, paired.text
        ids = set(
            (await session.execute(select(IngestToken.id).where(IngestToken.shop_id == shop.id)))
            .scalars()
            .all()
        )
        (new,) = ids - seen
        seen |= ids
        out.append(({"Authorization": f"Bearer {paired.json()['token']}"}, new))
    return out


def _tick(result: str, outcomes: dict[str, str], **over: Any) -> dict[str, Any]:
    body = {
        "platform": "shopee",
        "kind": "run",
        "trigger": "daily",
        "result": result,
        "day": TODAY.isoformat(),
        "outcomes": outcomes,
        "source_version": "0.3.37",
    }
    body.update(over)
    return body


def _refs(body: dict) -> list[str]:
    return sorted(r[0] for refs in (body.get("unsettled_orders") or {}).values() for r in refs)


def _order_post(shop_id, token_id, start: date, end: date) -> IngestRawPayload:
    """The computer's own order-list post, received now (between the hand-out and its report)."""
    now = datetime.now(UTC).replace(tzinfo=None)
    return IngestRawPayload(
        id=uuid.uuid4(),
        shop_id=shop_id,
        platform="shopee",
        dataset="order_lines",
        source="extension",
        source_version="0.3.37",
        captured_at=now,
        received_at=now,
        period_start=start,
        period_end=end,
        granularity="day",
        order_type="none",
        content_hash=uuid.uuid4().hex,
        row_count=1,
        token_id=token_id,
        payload={},
    )


#: fix2 (V1): this was ``"done:order_income=posted|income_not_final"``, a string 0.3.37 never sends
#: for an unpaid order (its error head leads, ``mergeOutcome``). Replaced with the real page-path
#: outcome of an unpaid and a paid order in one run, produced by the Connector's own reader,
#: ``postReader``, ``jobOutcome`` and ``mergeOutcome`` (see test_connector_read_days_1201c_fix2).
READ_AND_NOT_FINAL = {
    "orders": "done:order_lines=posted",
    "order_income": (
        "error:order_income:0_rows:income_final_not_shown:3:gia san pham/phi co dinh/phi dich vu"
        "|done:order_income=posted"
    ),
}


# -- F1 -------------------------------------------------------------------------------------------


async def test_f1_the_same_computer_asking_again_still_gets_its_refs(session, monkeypatch):
    monkeypatch.setattr(read_days, "vietnam_today", lambda now=None: TODAY)
    user, shop = await _shopee_tenant(session)
    await _seed_unsettled(session, shop.id)
    app, _ = await _paired_client(session, shop, user)
    async with client_for(app) as ext:
        ((a, _a_id),) = await _tokens(session, ext, user, shop, 1)
        first = (await ext.get(URL, headers={**a, **V37})).json()
        again = (await ext.get(URL, headers={**a, **V37})).json()
    # the route judges "due" on the real clock: a and d always, c and e too by now
    assert _refs(first) == _refs(again) and {"a", "d"} <= set(_refs(first))


@pytest.mark.parametrize(
    ("label", "version", "result", "outcomes"),
    [
        (
            "blocked",
            "0.3.37",
            "finished",
            {"orders": "blocked:login", "order_income": "blocked:login"},
        ),
        ("spent", "0.3.37", "budget_spent", {"orders": "waiting_budget"}),
        ("no_refs_code", "0.3.36", "finished", READ_AND_NOT_FINAL),
        (
            "not_read",
            "0.3.37",
            "finished",
            {"orders": "done:order_lines=posted", "order_income": "done"},
        ),
    ],
)
async def test_f1_a_computer_that_could_not_read_the_orders_never_delays_another(
    session, monkeypatch, label, version, result, outcomes
):
    monkeypatch.setattr(read_days, "vietnam_today", lambda now=None: TODAY)
    user, shop = await _shopee_tenant(session)
    await _seed_unsettled(session, shop.id)
    app, _ = await _paired_client(session, shop, user)
    async with client_for(app) as ext:
        (a, a_id), (b, _b_id) = await _tokens(session, ext, user, shop, 2)
        ver = {"X-Connector-Version": version}
        first = (await ext.get(URL, headers={**a, **ver})).json()
        if version == "0.3.36":
            assert (
                "unsettled_orders" not in first
            )  # it has no code for them: not handed, not leased
        session.add(_order_post(shop.id, a_id, date(2026, 11, 1), date(2026, 11, 18)))
        await session.commit()
        tick = _tick(result, outcomes, source_version=version)
        assert (
            await ext.post("/v1/ingest/connector-ticks", json=tick, headers={**a, **ver})
        ).status_code == 202
        healthy = (await ext.get(URL, headers={**b, **V37})).json()
    assert {"a", "d"} <= set(_refs(healthy)), label


async def test_f1_a_try_counts_only_for_an_order_the_run_really_read(session, monkeypatch):
    """A's run read the order list of 10/11 (order a) but not 9/11 (order d), and its payment page
    found an order not final: only a is paused (1 day); d is handed out again at once."""
    monkeypatch.setattr(read_days, "vietnam_today", lambda now=None: TODAY)
    user, shop = await _shopee_tenant(session)
    await _seed_unsettled(session, shop.id)
    app, _ = await _paired_client(session, shop, user)
    async with client_for(app) as ext:
        (a, a_id), (b, _b_id) = await _tokens(session, ext, user, shop, 2)
        assert {"a", "d"} <= set(_refs((await ext.get(URL, headers={**a, **V37})).json()))
        session.add(_order_post(shop.id, a_id, date(2026, 11, 10), date(2026, 11, 18)))
        await session.commit()
        tick = _tick("finished", READ_AND_NOT_FINAL)
        assert (
            await ext.post("/v1/ingest/connector-ticks", json=tick, headers={**a, **V37})
        ).status_code == 202
        after = (await ext.get(URL, headers={**b, **V37})).json()
    assert "a" not in _refs(after) and "d" in _refs(after)
    stored = await unpaid_retry.get_unpaid_retry_store().load(
        [unpaid_retry._key(shop.id, "a" * 64)]
    )
    assert stored == {unpaid_retry._key(shop.id, "a" * 64): f"1|{TODAY + timedelta(days=1)}"}


async def test_f1_at_most_the_connectors_40_a_run_count_as_tried(session, monkeypatch):
    monkeypatch.setattr(read_days, "vietnam_today", lambda now=None: TODAY)
    user, shop = await _shopee_tenant(session)
    d = datetime
    session.add_all(
        [
            _order_line(shop.id, f"{i:064x}", d(2026, 11, 5, 9), completed=d(2026, 11, 7, 9))
            for i in range(45)
        ]
    )
    await session.commit()
    app, _ = await _paired_client(session, shop, user)
    async with client_for(app) as ext:
        ((a, a_id),) = await _tokens(session, ext, user, shop, 1)
        assert len(_refs((await ext.get(URL, headers={**a, **V37})).json())) == 45
        session.add(_order_post(shop.id, a_id, date(2026, 11, 5), date(2026, 11, 18)))
        await session.commit()
        tick = _tick("finished", READ_AND_NOT_FINAL)
        assert (
            await ext.post("/v1/ingest/connector-ticks", json=tick, headers={**a, **V37})
        ).status_code == 202
        after = (await ext.get(URL, headers={**a, **V37})).json()
    assert len(_refs(after)) == 5  # 40 tried and paused, 5 never queued by the Connector


async def test_f1_r2_the_gaps_stay_1_2_4_7_when_every_try_is_proven():
    start = date(2026, 11, 1)
    handed: list[int] = []
    refs = [("r1", date(2026, 10, 30))]
    for offset in range(30):
        today = start + timedelta(days=offset)
        if await unpaid_retry.due_refs(refs, shop_id=SHOP, today=today):
            handed.append(offset)
            await unpaid_retry.note_tries(["r1"], shop_id=SHOP, day=today)
    assert handed == [0, 1, 3, 7, 14, 21, 28]


# -- F2 -------------------------------------------------------------------------------------------


async def test_f2_the_cap_comes_after_the_pause_and_the_least_tried_come_first(
    session, monkeypatch
):
    monkeypatch.setattr(read_days, "vietnam_today", lambda now=None: TODAY)
    monkeypatch.setattr(read_days, "UNSETTLED_REFS_MAX", 3)
    _u, shop = await _shopee_tenant(session)
    d = datetime
    old = [f"{i:064x}" for i in range(4)]
    newer = "f" * 64
    session.add_all(
        [_order_line(shop.id, r, d(2026, 11, 5, 9), completed=d(2026, 11, 6, 9)) for r in old]
        + [_order_line(shop.id, newer, d(2026, 11, 10, 9), completed=d(2026, 11, 11, 9))]
    )
    await session.commit()
    store = unpaid_retry.get_unpaid_retry_store()
    # old[0] is paused; old[1..3] were tried once and are due again today
    await store.save({unpaid_retry._key(shop.id, old[0]): f"1|{TODAY + timedelta(days=1)}"}, 60)
    await store.save({unpaid_retry._key(shop.id, r): f"1|{TODAY}" for r in old[1:]}, 60)

    async def pick(refs):
        return await unpaid_retry.due_refs(refs, shop_id=shop.id, today=TODAY)

    answer = await read_days.read_days(
        session, shop.id, "shopee", now=NOW_UTC, connector_version="0.3.38", pick_refs=pick
    )
    got = [r for refs in answer["unsettled_orders"].values() for r in refs]
    assert newer in got and old[0] not in got and len(got) == 3
    assert answer["datasets"][read_days.ORDER_INCOME_UNSETTLED]["missing"] == sorted(
        answer["unsettled_orders"]
    )


# -- F3 -------------------------------------------------------------------------------------------


async def test_f3_a_run_of_yesterday_that_spent_its_budget_after_midnight_holds_nothing_today(
    session, monkeypatch
):
    monkeypatch.setattr(read_days, "vietnam_today", lambda now=None: TODAY)
    user, shop = await _shopee_tenant(session)
    app, _ = await _paired_client(session, shop, user)
    async with client_for(app) as ext:
        ((a, _a_id),) = await _tokens(session, ext, user, shop, 1)
        before = (await ext.get(URL, headers={**a, **V37})).json()
        tick = _tick(
            "budget_spent", {"ads": "waiting_budget"}, day=(TODAY - timedelta(days=1)).isoformat()
        )
        assert (
            await ext.post("/v1/ingest/connector-ticks", json=tick, headers={**a, **V37})
        ).status_code == 202
        after = (await ext.get(URL, headers={**a, **V37})).json()
    assert before["datasets"] and after["datasets"] == before["datasets"]


async def test_f3_a_later_report_does_not_clear_todays_spent_budget(session, monkeypatch):
    monkeypatch.setattr(read_days, "vietnam_today", lambda now=None: TODAY)
    user, shop = await _shopee_tenant(session)
    app, _ = await _paired_client(session, shop, user)
    async with client_for(app) as ext:
        ((a, _a_id),) = await _tokens(session, ext, user, shop, 1)
        spent = _tick("budget_spent", {"ads": "waiting_budget"})
        assert (
            await ext.post("/v1/ingest/connector-ticks", json=spent, headers={**a, **V37})
        ).status_code == 202
        stock = _tick("finished", {"products": "done:item_snapshot=posted"}, trigger="stock")
        assert (
            await ext.post("/v1/ingest/connector-ticks", json=stock, headers={**a, **V37})
        ).status_code == 202
        after = (await ext.get(URL, headers={**a, **V37})).json()
    assert after["datasets"] == {} and "unsettled_orders" not in after


def _holes() -> dict:
    return {
        "as_of": "2026-11-19",
        "window_days": 30,
        "datasets": {
            "shop_overview": {"missing": ["2026-11-17", "2026-11-18"]},
            "item_traffic_sources": {"missing": ["2026-11-10", "2026-11-11"]},
        },
        "unsettled_orders": {"2026-11-05": ["r1"]},
    }


T0 = datetime(2026, 11, 19, 1, 0, tzinfo=UTC)


async def test_f3_a_blocked_computer_still_gets_its_blocked_holes_but_never_leases_them():
    blocked = frozenset({"item_traffic_sources", claims.UNSETTLED})
    first = await claims.claim_holes(
        _holes(), shop_id=SHOP, token_id=A, now=T0, unavailable=blocked
    )
    # the block may have cleared (a re-read): the holes come back, unleased
    assert first["datasets"] == _holes()["datasets"]
    assert first["unsettled_orders"] == {"2026-11-05": ["r1"]}
    healthy = await claims.claim_holes(_holes(), shop_id=SHOP, token_id=B, now=T0)
    assert healthy["datasets"] == {
        "item_traffic_sources": {"missing": ["2026-11-10", "2026-11-11"]}
    }  # A leased only shop_overview
    assert healthy["unsettled_orders"] == {"2026-11-05": ["r1"]}
    # B holds them now: blocked A is not handed B's days
    again = await claims.claim_holes(
        _holes(), shop_id=SHOP, token_id=A, now=T0, unavailable=blocked
    )
    assert again["datasets"] == {"shop_overview": {"missing": ["2026-11-17", "2026-11-18"]}}
    assert "unsettled_orders" not in again


# -- F4 / F5 --------------------------------------------------------------------------------------


async def test_f4_a_shop_with_nothing_read_holds_no_payment_day(session, monkeypatch):
    monkeypatch.setattr(read_days, "vietnam_today", lambda now=None: TODAY)
    _u, shop = await _shopee_tenant(session)
    empty = await read_days.progress(session, shop.id, "shopee", now=NOW_UTC)
    assert empty["order_income"]["held_through"] is None
    await _seed_unsettled(session, shop.id)  # unpaid orders on 9/11 and 10/11
    session.add(_post(shop.id, "order_lines", date(2026, 11, 1), date(2026, 11, 10)))
    await session.commit()
    p = await read_days.progress(session, shop.id, "shopee", now=NOW_UTC)
    assert p["order_income"]["held_through"] == "2026-11-08"  # read, all paid up to 8/11
    covered = await read_days.covered_days(session, shop.id, "shopee", TODAY, now=NOW_UTC)
    assert date(2026, 11, 8) in covered["order_income"]
    assert date(2026, 11, 12) not in covered["order_income"]  # nothing read: not held


async def test_f5_multi_day_posts_count_as_held_and_no_row_reads_for_ever(session, monkeypatch):
    monkeypatch.setattr(read_days, "vietnam_today", lambda now=None: TODAY)
    _u, shop = await _shopee_tenant(session)
    session.add_all(
        [
            _post(shop.id, "affiliate_shop_period", date(2026, 10, 20), date(2026, 11, 18)),
            _post(
                shop.id,
                "ads_campaign_period",
                date(2026, 11, 10),
                date(2026, 11, 18),
                source="file",
            ),
        ]
    )
    await session.commit()
    p = await read_days.progress(session, shop.id, "shopee", now=NOW_UTC)
    assert p["affiliate_shop_period"]["held_through"] == "2026-11-18"
    assert p["ads_campaign_period"]["held_through"] == "2026-11-18"
    # the installed Connector has no re-read path for affiliate periods: never "reading" for ever
    for dataset in read_days.NO_REREAD_PATH:
        assert p[dataset]["reading_through"] is None
    # ads per product has one (1-day reads): its holes are read
    assert p["ads_campaign_period"]["reading_through"] is not None
    # R6 still holds for the holes list
    missing = read_days.missing_by_dataset(
        await read_days.covered_days(session, shop.id, "shopee", TODAY), TODAY
    )
    assert len(missing["affiliate_shop_period"]["missing"]) == 30


# -- F6 -------------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "exc", [SQLAlchemyError("x"), OpsRoleMissing("juli_app"), OSError("conn"), TimeoutError()]
)
async def test_f6_a_failed_refusal_write_never_changes_the_answer(session, monkeypatch, exc):
    user, shop = await _shopee_tenant(session)
    app, code = await _paired_client(session, shop, user)

    async def boom(*_a, **_k):
        raise exc

    monkeypatch.setattr(svc, "record_refusal", boom)
    body = _connector_body("2026-10-28", [_connector_programme("2026-10-28", sales=1000)])
    async with client_for(app) as ext:
        paired = await ext.post("/v1/ingest/pair", json={"code": code, "platform": "shopee"})
        auth = {"Authorization": f"Bearer {paired.json()['token']}"}
        res = await ext.post("/v1/ingest/shopee/promotions", json=body, headers=auth)
    assert res.status_code == 422, res.text
    assert res.json()["detail"]["code"] == "order_type_required"


# -- F7 -------------------------------------------------------------------------------------------


def _kw_seed(shop_id, keyword: str, pattern: str, items: list[str]) -> ShopKeywordSeed:
    now = datetime(2026, 12, 1, 3, 0)
    return ShopKeywordSeed(
        id=uuid.uuid4(),
        shop_id=shop_id,
        platform="shopee",
        keyword=keyword,
        pattern=pattern,
        item_ids=items,
        enabled=True,
        role=None,
        created_at=now,
        updated_at=now,
    )


async def test_f7_serving_keywords_writes_nothing_and_an_accepted_market_post_stores_roles(
    session, monkeypatch
):
    monkeypatch.delenv(market.ENV_FLAG, raising=False)
    monkeypatch.delenv(market.ENV_SHOPS, raising=False)
    shop = await _shop(session)
    seed = _kw_seed(shop.id, "găng tay cao su", "type_material", ["1001"])
    session.add(seed)
    await session.commit()
    await session.refresh(seed)
    served = await market.shop_keywords(session, shop.id)
    assert served == {"1001": ["găng tay cao su"]}
    assert seed.role is None and not session.dirty  # a read path writes nothing
    assert market.fold("găng tay cao su") in await market.allowed_keywords(session, shop.id)
    assert seed.role is None and not session.dirty
    body = {
        "source": "extension",
        # batch-1201-c M1: was "0.3.37"; a market post from below 0.3.38 is now refused
        "source_version": "0.3.38",
        "captured_at": "2026-10-30T09:30:00+07:00",
        "period": {"start": "2026-10-30", "end": "2026-10-30", "granularity": "period"},
        "rows": [
            {
                "keyword": "găng tay cao su",
                "sort": "relevancy",
                "page": 1,
                "pos": 1,
                "item_id": "9001",
                "shop_id": "501",
                "shop_title": "Shop 1",
                "title": "Găng tay",
                "price": 100000,
                "sold_monthly": 100,
            }
        ],
    }
    await _ingest(session, shop, "market_search", body)
    await session.commit()
    (stored,) = (
        await session.execute(
            select(ShopKeywordSeed)
            .where(ShopKeywordSeed.shop_id == shop.id)
            .execution_options(populate_existing=True)
        )
    ).scalars()
    assert stored.role == "chinh"  # stored on the path that commits


# -- F8 -------------------------------------------------------------------------------------------


async def test_f8_an_older_capture_never_replaces_the_newer_period_fields(session):
    shop = await _shop(session)
    week = _ads_day("2026-10-28", "2026-10-29T03:00:00Z")
    week["period"]["start"] = "2026-10-22"
    await _ingest(
        session, shop, "ads_campaign_daily", _ads_day("2026-10-28", "2026-10-29T05:00:00Z")
    )
    await _ingest(session, shop, "ads_campaign_daily", week)  # older capture, same newest day
    row = await _status(session, shop, "ads_campaign_daily")
    assert (row.last_period_start, row.last_period_end) == (date(2026, 10, 28), date(2026, 10, 28))


async def test_f8_a_partial_post_marks_no_day_read_and_the_complete_re_read_does(
    session, monkeypatch
):
    monkeypatch.setattr(read_days, "vietnam_today", lambda now=None: TODAY)
    shop = await _shop(session)
    partial = _ads_day("2026-10-28", "2026-10-29T01:00:00Z")
    partial["complete"] = False
    await _ingest(session, shop, "ads_campaign_daily", partial)
    await session.commit()
    covered = await read_days.covered_days(session, shop.id, "shopee", TODAY)
    assert date(2026, 10, 28) not in covered.get("ads_campaign_daily", set())
    full = _ads_day("2026-10-28", "2026-10-29T02:00:00Z")  # same rows, complete
    result = await _ingest(session, shop, "ads_campaign_daily", full)
    await session.commit()
    assert result.duplicate is False
    covered = await read_days.covered_days(session, shop.id, "shopee", TODAY)
    assert date(2026, 10, 28) in covered["ads_campaign_daily"]


# -- F9 -------------------------------------------------------------------------------------------


class _RacePipe:
    def __init__(self, redis: _RaceRedis):
        self.redis, self.ops = redis, []

    def set(self, key, value, ex, nx=False):
        self.ops.append(("set", key, value, nx))

    def get(self, key):
        self.ops.append(("get", key))

    def eval(self, script, numkeys, key, expected, value, ttl):
        self.ops.append(("cas", key, expected, value))

    async def execute(self):
        out = []
        for op in self.ops:
            if op[0] == "set":
                _, key, value, nx = op
                if nx and key in self.redis.data:
                    out.append(None)
                else:
                    self.redis.data[key] = value
                    out.append(True)
            elif op[0] == "get":
                out.append(self.redis.data.get(op[1]))
                # another computer takes the freed lease right after it was read
                if self.redis.steal is not None:
                    self.redis.data[op[1]] = self.redis.steal
            else:
                _, key, expected, value = op
                if self.redis.data.get(key) == expected:
                    self.redis.data[key] = value
                    out.append(1)
                else:
                    out.append(0)
        return out


class _RaceRedis:
    def __init__(self) -> None:
        self.data: dict[str, str] = {}
        self.steal: str | None = None

    def pipeline(self, transaction):
        return _RacePipe(self)


async def test_f9_a_freed_lease_is_taken_over_atomically():
    redis = _RaceRedis()
    store = claims.RedisReadDayClaims(redis)
    key = "k"
    await store.claim([key], str(A), 60, now=100.0)
    released = {str(A): 200.0}  # A reported after its claim
    redis.steal = f"{uuid.uuid4()}|250.000"  # C takes the key between B's read and B's takeover
    got = await store.claim([key], str(B), 60, now=300.0, released=released)
    assert got == set()
    assert redis.data[key] == redis.steal
    redis.steal = None
    redis.data[key] = f"{A}|100.000"
    got = await store.claim([key], str(B), 60, now=300.0, released=released)
    assert got == {key} and redis.data[key].startswith(str(B))


# -- tick token id (owner ask 2) ------------------------------------------------------------------


async def test_a_report_is_its_computers_even_when_two_could_have_sent_it_by_time(
    session, monkeypatch
):
    """A spends today's budget, then B reports, then A reports a stock run: by time alone A's
    spent report could be A's or B's. The tick audit names the token id (never the token), so A
    still holds nothing."""
    from juli_backend.models.ops import OpsAuditLog

    monkeypatch.setattr(read_days, "vietnam_today", lambda now=None: TODAY)
    user, shop = await _shopee_tenant(session)
    app, _ = await _paired_client(session, shop, user)
    async with client_for(app) as ext:
        (a, a_id), (b, _b_id) = await _tokens(session, ext, user, shop, 2)
        ticks = [
            (a, _tick("budget_spent", {"ads": "waiting_budget"})),
            (b, _tick("finished", {"products": "done:item_snapshot=posted"})),
            (a, _tick("finished", {"products": "done:item_snapshot=posted"}, trigger="stock")),
        ]
        for auth, body in ticks:
            res = await ext.post("/v1/ingest/connector-ticks", json=body, headers={**auth, **V37})
            assert res.status_code == 202, res.text
        after = (await ext.get(URL, headers={**a, **V37})).json()
    assert after["datasets"] == {} and "unsettled_orders" not in after
    rows = (
        await session.execute(select(OpsAuditLog.after).where(OpsAuditLog.shop_id == shop.id))
    ).scalars()
    recorded = [r for r in rows if isinstance(r, dict) and r.get("kind") == "run"]
    assert recorded and all(set(r) >= {"token_id"} for r in recorded)
    assert recorded[0]["token_id"] == str(a_id)
    bearer = a["Authorization"].removeprefix("Bearer ")
    assert all(bearer not in str(r) for r in recorded)  # the id only, never the token
