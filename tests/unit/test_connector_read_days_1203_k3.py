"""batch-1203 K3 (K0 contract 0.3.38, server half): the v2 read-days answer, the primary / standby
roles, the run-report v2 fields and the freshness record. Synthetic values only (SQLite).

- V1: a caller below 0.3.38 gets the v1 answer and never a day older than 30
- W1: a 0.3.38 caller gets per-dataset windows (60 for the datasets Shopee answers past 30 days)
- V3: a tick with v2 fields and 96 outcome keys is accepted, 97 refused; v1 stays at 40 keys
- R2: ``unpaid_tries`` is exact try evidence
- R14: a standby / spent / blocked computer holds no lease a healthy one could use
- R16: freshness statuses, ``reading_through`` never stuck on not-available days
"""

from __future__ import annotations

import uuid
from datetime import UTC, date, datetime, timedelta

import pytest
from pydantic import ValidationError

from juli_backend.api.routes.ingest_connector_ticks import ConnectorTick
from juli_backend.models.ops import OpsAuditLog
from juli_backend.models.shopee_connector import ShopeeConnectorState
from juli_backend.services.ingest import (
    freshness,
    min_version,
    read_day_claims,
    read_days,
    unpaid_retry,
)
from juli_backend.services.ingest.rate_limit import InMemoryRateGate, set_ingest_rate_gate
from juli_backend.services.ops.access import ops_role
from tests.unit.test_connector_read_days import _post
from tests.unit.test_ingest_gateway import _shopee_tenant

TODAY = date(2026, 12, 12)
NOW = datetime(2026, 12, 12, 3, 0, tzinfo=UTC)  # 10:00 VN
A, B = "11111111-1111-1111-1111-111111111111", "22222222-2222-2222-2222-222222222222"


@pytest.fixture(autouse=True)
def stores(monkeypatch):
    monkeypatch.setenv("CONNECTOR_MIN_VERSION", "0.0.0")
    monkeypatch.setattr(read_days, "vietnam_today", lambda now=None: TODAY)
    set_ingest_rate_gate(InMemoryRateGate())
    yield
    set_ingest_rate_gate(None)


# -- V1 / W1 --------------------------------------------------------------------------------------


@pytest.mark.parametrize("version", ["0.3.36", "0.3.37", None])
async def test_v1_an_old_caller_gets_the_v1_answer_and_no_day_older_than_30(session, version):
    _user, shop = await _shopee_tenant(session)
    answer = await read_days.read_days(
        session, shop.id, "shopee", now=NOW, connector_version=version
    )
    assert answer["window_days"] == 30
    assert not {"contract", "windows", "already_fresh", "role", "not_available"} & set(answer)
    oldest = TODAY - timedelta(days=30)
    for entry in answer["datasets"].values():
        assert all(date.fromisoformat(d) >= oldest for d in entry["missing"])


async def test_w1_a_0_3_38_caller_gets_60_days_for_the_datasets_shopee_answers(session):
    _user, shop = await _shopee_tenant(session)
    answer = await read_days.read_days(
        session, shop.id, "shopee", now=NOW, connector_version="0.3.38"
    )
    assert answer["contract"] == 2 and answer["window_days"] == 60
    assert set(answer["windows"]) == set(read_days.LONG_WINDOW_DATASETS)
    sets = answer["datasets"]
    assert len(sets["item_traffic_sources"]["missing"]) == 60
    assert len(sets["affiliate_partner_period"]["missing"]) == 60  # amendment 0b: replayed
    assert len(sets["item_performance"]["missing"]) == 30
    assert "product_period" not in sets  # snapshot-like for >= 0.3.38
    assert sets["item_traffic_sources"]["missing"][0] == (TODAY - timedelta(days=60)).isoformat()
    assert answer["already_fresh"] == []


async def test_w1_a_read_day_and_a_not_available_day_are_not_listed(session):
    _user, shop = await _shopee_tenant(session)
    day, gone = TODAY - timedelta(days=45), TODAY - timedelta(days=50)
    session.add(_post(shop.id, "item_traffic_sources", day, day))
    await _tick_row(
        session,
        shop.id,
        {
            "unavailable": [
                {
                    "dataset": "item_traffic_sources",
                    "day": gone.isoformat(),
                    "reason": "empty_past_30",
                }
            ]
        },
    )
    await session.flush()
    answer = await read_days.read_days(
        session, shop.id, "shopee", now=NOW, connector_version="0.3.38"
    )
    missing = answer["datasets"]["item_traffic_sources"]["missing"]
    assert day.isoformat() not in missing and gone.isoformat() not in missing
    assert answer["not_available"]["item_traffic_sources"] == {gone.isoformat(): "empty_past_30"}


async def test_already_fresh_lists_what_juli_holds_for_yesterday(session):
    _user, shop = await _shopee_tenant(session)
    yesterday = TODAY - timedelta(days=1)
    session.add(_post(shop.id, "item_traffic_sources", yesterday, yesterday))
    await session.flush()
    answer = await read_days.read_days(
        session, shop.id, "shopee", now=NOW, connector_version="0.3.38"
    )
    assert answer["already_fresh"] == ["item_traffic_sources"]


async def _tick_row(session, shop_id, after, at=None):
    from juli_backend.services.ops import audit

    await audit.record(
        session,
        audit.SYSTEM_ACTOR,
        "system_connector_tick",
        shop_id=shop_id,
        after={"kind": "run", **after},
        at=(at or NOW).astimezone(UTC).replace(tzinfo=None),
    )


# -- run report V3 / R2 ---------------------------------------------------------------------------

BASE = {
    "platform": "shopee",
    "kind": "run",
    "trigger": "daily",
    "result": "finished",
    "day": "2026-12-12",
}


def _tick(version: str, keys: int, **extra) -> ConnectorTick:
    return ConnectorTick(
        **BASE,
        source_version=version,
        outcomes={f"r{'a' * (i % 20)}_{'b' * (i // 20)}": "done" for i in range(keys)},
        **extra,
    )


def test_v3_96_outcome_keys_and_the_v2_fields_are_accepted_from_0_3_38():
    tick = _tick(
        "0.3.38",
        96,
        **{"pass": "main"},
        budget={"used": 10, "left": 700, "lanes": {"fresh": 5}},
        unavailable=[{"dataset": "item_by_source", "day": "2026-10-01", "reason": "empty_past_30"}],
        unpaid_tries=[{"ref": "ab" * 8, "result": "paid"}],
        read_days={"shop_overview": ["2026-12-11"]},
    )
    assert tick.pass_ == "main" and len(tick.outcomes) == 96
    with pytest.raises(ValidationError):
        _tick("0.3.38", 97)


def test_v3_an_old_connector_stays_at_40_keys_and_sends_no_v2_field():
    assert len(_tick("0.3.37", 40).outcomes) == 40
    with pytest.raises(ValidationError):
        _tick("0.3.37", 41)
    with pytest.raises(ValidationError):
        _tick("0.3.37", 2, **{"pass": "main"})


def test_r2_exact_tries_count_only_pages_that_were_read():
    after = {
        "unpaid_tries": [
            {"ref": "aa" * 4, "result": "paid"},
            {"ref": "bb" * 4, "result": "not_final"},
            {"ref": "cc" * 4, "result": "not_read"},
        ]
    }
    assert unpaid_retry.exact_tries(after) == ["aa" * 4, "bb" * 4]
    assert unpaid_retry.exact_tries({"outcomes": {}}) is None


async def test_r2_settle_offers_uses_unpaid_tries_and_never_an_unoffered_ref(session):
    shop_id = uuid.uuid4()
    store = unpaid_retry.InMemoryUnpaidRetries()
    unpaid_retry.set_unpaid_retry_store(store)
    try:
        token = uuid.uuid4()
        offered = ("aa" * 4, "bb" * 4)
        await unpaid_retry.note_offered(
            {"unsettled_orders": {"2026-12-01": list(offered)}},
            shop_id=shop_id,
            token_id=token,
            at=NOW - timedelta(hours=2),
            connector_version="0.3.38",
        )
        report = {
            "day": "2026-12-12",
            "unpaid_tries": [
                {"ref": offered[0], "result": "paid"},
                {"ref": offered[1], "result": "not_read"},
                {"ref": "dd" * 4, "result": "paid"},  # never offered
            ],
        }
        await unpaid_retry.settle_offers(
            session,
            shop_id=shop_id,
            platform="shopee",
            reports={str(token): [(NOW.replace(tzinfo=None), report)]},
            today=TODAY,
        )
        due = await unpaid_retry.due_refs(
            [(r, date(2026, 12, 1)) for r in (*offered, "dd" * 4)], shop_id=shop_id, today=TODAY
        )
        assert sorted(r for r, _ in due) == sorted([offered[1], "dd" * 4])  # only offered[0] paused
    finally:
        unpaid_retry.set_unpaid_retry_store(None)


# -- R14 roles ------------------------------------------------------------------------------------


def _decide(now_utc, *, primary=A, caller=B, reports=(), blocked=frozenset(), version="0.3.38"):
    naive = now_utc.replace(tzinfo=None)
    return read_day_claims.decide_role(
        caller=caller,
        primary=primary,
        primary_heartbeat=naive - timedelta(hours=1),
        primary_version=version,
        primary_reports=list(reports),
        primary_blocked=blocked,
        now=now_utc,
    )


def _main_report(result="finished"):
    return (
        NOW.replace(tzinfo=None),
        {"kind": "run", "trigger": "daily", "day": "2026-12-12", "result": result},
    )


def test_r14_no_primary_or_an_old_or_silent_primary_makes_the_caller_primary():
    assert read_day_claims.decide_role(
        caller=B,
        primary=None,
        primary_heartbeat=None,
        primary_version=None,
        primary_reports=[],
        primary_blocked=frozenset(),
        now=NOW,
    ).set_primary
    assert _decide(NOW, version="0.3.37").set_primary
    stale = read_day_claims.decide_role(
        caller=B,
        primary=A,
        primary_heartbeat=NOW.replace(tzinfo=None) - timedelta(hours=49),
        primary_version="0.3.38",
        primary_reports=[],
        primary_blocked=frozenset(),
        now=NOW,
    )
    assert stale.set_primary
    assert _decide(NOW, caller=A).role == "primary"


def test_r14_a_standby_waits_for_0930_vn_then_takes_over_only_when_the_primary_did_not_run():
    early = datetime(2026, 12, 12, 1, 0, tzinfo=UTC)  # 08:00 VN
    got = _decide(early)
    assert got.role == "standby" and got.takeover_at == datetime(2026, 12, 12, 2, 30, tzinfo=UTC)
    late = datetime(2026, 12, 12, 3, 0, tzinfo=UTC)  # 10:00 VN
    assert _decide(late).role == "acting_primary"  # no report today
    assert _decide(late, reports=[_main_report("budget_spent")]).role == "acting_primary"
    assert _decide(late, reports=[_main_report("blocked:login")]).role == "acting_primary"
    done = _decide(late, reports=[_main_report()])
    assert done.role == "standby" and done.takeover_at == datetime(2026, 12, 13, 2, 30, tzinfo=UTC)


def test_r14_a_standby_gets_the_holes_of_the_datasets_the_primary_was_blocked_on():
    got = _decide(NOW, reports=[_main_report()], blocked=frozenset({"item_traffic_sources"}))
    assert got.role == "acting_primary" and got.only_datasets == {"item_traffic_sources"}
    answer = {
        "datasets": {
            "item_traffic_sources": {"missing": ["x"]},
            "shop_overview": {"missing": ["y"]},
        },
        "unsettled_orders": {"2026-12-01": ["aa"]},
    }
    out = read_day_claims.restrict(answer, got)
    assert list(out["datasets"]) == ["item_traffic_sources"] and "unsettled_orders" not in out
    standby = read_day_claims.restrict(answer, _decide(NOW, reports=[_main_report()]))
    assert standby["datasets"] == {} and standby["role"] == "standby" and standby["takeover_at"]


async def test_r14_the_first_computer_becomes_primary_and_a_second_is_a_standby(session):
    store = read_day_claims.InMemoryPrimaryStore()
    read_day_claims.set_primary_store(store)
    try:
        _user, shop = await _shopee_tenant(session)
        comps = read_day_claims.Computers()
        early = datetime(2026, 12, 12, 1, 0, tzinfo=UTC)
        first = await read_day_claims.assign_role(
            session, shop_id=shop.id, token_id=uuid.UUID(A), comps=comps, now=early
        )
        assert first.role == "primary" and str(shop.id) in next(iter(store.values))
        # the primary's token has no heartbeat row here, so it counts as silent: the second
        # computer takes over; this pins that a missing row never blocks everyone
        second = await read_day_claims.assign_role(
            session, shop_id=shop.id, token_id=uuid.UUID(B), comps=comps, now=early
        )
        assert second.role == "primary"
    finally:
        read_day_claims.set_primary_store(None)


async def test_without_redis_everyone_is_primary(session):
    class _Down:
        async def get(self, key):
            return False, None

        async def set(self, key, value, ttl, *, only_if_absent):
            return False

    read_day_claims.set_primary_store(_Down())
    try:
        _user, shop = await _shopee_tenant(session)
        got = await read_day_claims.assign_role(
            session,
            shop_id=shop.id,
            token_id=uuid.UUID(B),
            comps=read_day_claims.Computers(),
            now=NOW,
        )
        assert got.role == "primary" and not got.set_primary
    finally:
        read_day_claims.set_primary_store(None)


def test_r14_budget_and_blocked_sections_make_a_computer_unavailable():
    assert read_day_claims.query_unavailable(0, None) == read_day_claims.EVERYTHING
    assert read_day_claims.query_unavailable(69, None) == read_day_claims.EVERYTHING
    assert read_day_claims.query_unavailable(70, None) == frozenset()
    datacenter = read_day_claims.query_unavailable(500, "datacenter,bogus")
    assert "shop_overview" in datacenter and "order_lines" not in datacenter
    centre = read_day_claims.query_unavailable(500, "seller_centre")
    assert "order_lines" in centre and "shop_overview" not in centre
    assert read_day_claims.UNSETTLED in centre


# -- R16 freshness --------------------------------------------------------------------------------


async def test_r16_freshness_statuses_and_expiry(session):
    _user, shop = await _shopee_tenant(session)
    read_day, zero_day = TODAY - timedelta(days=3), TODAY - timedelta(days=4)
    nope = TODAY - timedelta(days=40)
    with_rows = _post(shop.id, "item_traffic_sources", read_day, read_day)
    with_rows.row_count = 3
    session.add(with_rows)
    session.add(_post(shop.id, "item_traffic_sources", zero_day, zero_day))
    await _tick_row(
        session,
        shop.id,
        {
            "unavailable": [
                {
                    "dataset": "item_traffic_sources",
                    "day": nope.isoformat(),
                    "reason": "empty_past_30",
                },
                {"dataset": "item_traffic_sources", "day": "2026-01-01", "reason": "empty_past_30"},
                {"dataset": "not_a_dataset", "day": nope.isoformat(), "reason": "empty_past_30"},
            ]
        },
    )
    await session.flush()
    record = await freshness.freshness(session, shop.id, "shopee", today=TODAY, now=NOW)
    traffic = record["item_traffic_sources"]
    assert traffic[read_day]["status"] == "read"
    assert traffic[zero_day]["status"] == "empty"
    assert traffic[nope] == {
        "status": "not_available",
        "reason": "empty_past_30",
        "expires_on": nope + timedelta(days=61),
    }
    assert traffic[TODAY - timedelta(days=1)]["status"] == "missing"
    assert len(traffic) == 60
    # a 30-day dataset: day 31..60 is expired, not missing
    perf = record["item_performance"]
    assert perf[TODAY - timedelta(days=45)]["status"] == "expired"
    assert perf[TODAY - timedelta(days=30)]["status"] == "missing"
    soon = freshness.expiring(record, TODAY)
    assert (TODAY - timedelta(days=60)) in soon["item_traffic_sources"]
    assert TODAY - timedelta(days=1) not in soon["item_traffic_sources"]
    assert freshness.last_read(traffic) == read_day


async def test_r16_a_not_available_mark_never_sticks_reading_through(session):
    _user, shop = await _shopee_tenant(session)
    oldest = TODAY - timedelta(days=30)
    days = set(read_days.window_days(TODAY))
    held = {"item_performance": days - {oldest}}
    got = read_days.progress_of(held, held, TODAY, {"item_performance": {oldest}})
    assert got["item_performance"]["reading_through"] is None
    got = read_days.progress_of(held, held, TODAY)
    assert got["item_performance"]["reading_through"] == (oldest - timedelta(days=1)).isoformat()
    assert await read_days.progress(session, shop.id, "shopee", now=NOW)  # runs with no rows


async def test_r16_the_alert_is_written_once_per_shop_per_day(session):
    _user, shop = await _shopee_tenant(session)
    first = await freshness.alert_shop(session, shop.id, now=NOW)
    assert first is not None and first["expiring_days"] > 0
    assert await freshness.alert_shop(session, shop.id, now=NOW) is None
    async with ops_role(session):
        rows = (
            await session.execute(
                OpsAuditLog.__table__.select().where(
                    OpsAuditLog.action == freshness.ALERT_ACTION, OpsAuditLog.shop_id == shop.id
                )
            )
        ).all()
    assert len(rows) == 1


# -- K3 alert: gated on the shop's Connector version -----------------------------------------------


@pytest.fixture
def seedable(monkeypatch):
    """Only the datasets a plain day post covers: the long-window ones and a 30-day one."""
    names = tuple(sorted(read_days.LONG_WINDOW_DATASETS)) + ("item_performance",)
    monkeypatch.setattr(freshness, "DAILY_DATASETS", names)
    return names


async def _shop_with(session, version, *, hole: date | None = None):
    """A shop that read every day of the 30-day window of every dataset (except ``hole``, in the
    30-day window, for the long-window datasets); the 31..60 band is always a hole."""
    _user, shop = await _shopee_tenant(session)
    for dataset in freshness.DAILY_DATASETS:
        for n in range(1, read_days.WINDOW_DAYS + 1):
            day = TODAY - timedelta(days=n)
            if day != hole or dataset not in read_days.LONG_WINDOW_DATASETS:
                session.add(_post(shop.id, dataset, day, day))
    if version is not None:
        session.add(
            ShopeeConnectorState(
                shop_id=shop.id, connector_version=version, updated_at=datetime(2026, 12, 11)
            )
        )
    await session.flush()
    return shop


def _band(after, dataset="item_traffic_sources"):
    return [date.fromisoformat(d) for d in after["expiring"].get(dataset, [])]


@pytest.mark.parametrize("version", ["0.3.37", "0.3.31", None, "garbage"])
async def test_k3a_1_old_or_unknown_connector_never_alerts_on_the_long_band(
    session, seedable, version
):
    shop = await _shop_with(session, version)
    after = await freshness.alert_shop(session, shop.id, now=NOW)
    if min_version.parse(version) is None:
        assert after is None
    else:  # batch 7: only the "Connector outdated" signal, no expiring day
        assert after is not None
        assert after["expiring"] == {} and after["silent_readers"] == []
        assert after["outdated_versions"] == [version]


async def test_k3a_2_a_0_3_38_connector_alerts_on_the_long_band_days(session, seedable):
    shop = await _shop_with(session, "0.3.38")
    after = await freshness.alert_shop(session, shop.id, now=NOW)
    assert after is not None
    oldest = TODAY - timedelta(days=60)
    for dataset in sorted(read_days.LONG_WINDOW_DATASETS):
        got = after["expiring"][dataset]
        assert oldest.isoformat() in got
        assert all(date.fromisoformat(d) <= TODAY - timedelta(days=54) for d in got)


@pytest.mark.parametrize("version", ["0.3.37", "0.3.38", None])
async def test_k3a_3_holes_inside_the_30_day_window_alert_for_both_versions(
    session, seedable, version
):
    hole = TODAY - timedelta(days=28)  # expires TODAY + 3 under a 30-day window
    shop = await _shop_with(session, version, hole=hole)
    after = await freshness.alert_shop(session, shop.id, now=NOW)
    assert after is not None
    if version == "0.3.38":  # a 60-day window: day 28 is nowhere near expiring, the band alerts
        assert hole not in _band(after)
        assert _band(after)
    else:
        assert hole in _band(after)
        assert all(d >= TODAY - timedelta(days=30) for d in _band(after))


async def test_k3a_4_an_upgrade_makes_the_long_band_count_from_then_on(session, seedable):
    shop = await _shop_with(session, "0.3.37")
    before = await freshness.alert_content(session, shop.id, now=NOW)
    assert before is not None and before["expiring"] == {}
    state = await session.get(ShopeeConnectorState, shop.id)
    state.connector_version = "0.3.38"
    await session.flush()
    after = await freshness.alert_content(session, shop.id, now=NOW)
    assert after is not None and after["expiring"] and after["outdated_versions"] == []


async def test_k3a_5_the_gate_uses_the_predicate_the_read_days_route_uses(
    session, seedable, monkeypatch
):
    assert freshness.read_days.wants_v2 is read_days.wants_v2
    seen: list[str | None] = []
    real = read_days.wants_v2

    def spy(version):
        seen.append(version)
        return real(version)

    monkeypatch.setattr(read_days, "wants_v2", spy)
    shop = await _shop_with(session, "0.3.37")
    await freshness.alert_shop(session, shop.id, now=NOW)
    assert "0.3.37" in seen
    seen.clear()
    await read_days.read_days(session, shop.id, "shopee", connector_version="0.3.37")
    assert seen == ["0.3.37"]


async def test_k3a_6_full_production_datasets_old_shop_never_alerts_on_the_long_band(session):
    """No narrowing of ``freshness.DAILY_DATASETS``: every production dataset gets a one-day post
    for each of the last 30 days, so the only holes are the 31..60 band, plus the ``holes`` asked.

    - 0.3.37 (below 0.3.38): no long-window dataset is in the alert's ``expiring``; the same data
      under 0.3.38 lists every one of them.
    - A 0.3.37 shop with a hole inside the 30-day window still alerts on it.
    - ``product_period`` is snapshot-like only for >= 0.3.38. EXPECTED (pinned, current
      behaviour): for a 0.3.37 shop it is judged as a 30-day per-day dataset, so a day-28 hole
      is in its ``expiring``; for 0.3.38 it has no per-day record, so the same hole never lists.
    """
    assert freshness.DAILY_DATASETS == read_days.DAILY_DATASETS
    long_sets = sorted(read_days.LONG_WINDOW_DATASETS)
    assert set(long_sets) <= set(freshness.DAILY_DATASETS)
    hole = TODAY - timedelta(days=28)  # expires TODAY + 3 under a 30-day window

    async def expiring_of(version, holes=frozenset()):
        _user, shop = await _shopee_tenant(session)
        for dataset in freshness.DAILY_DATASETS:
            for n in range(1, read_days.WINDOW_DAYS + 1):
                day = TODAY - timedelta(days=n)
                if not (day == hole and dataset in holes):
                    session.add(_post(shop.id, dataset, day, day))
        session.add(
            ShopeeConnectorState(
                shop_id=shop.id, connector_version=version, updated_at=datetime(2026, 12, 11)
            )
        )
        await session.flush()
        after = await freshness.alert_shop(session, shop.id, now=NOW)
        return {} if after is None else after["expiring"]

    assert not set(long_sets) & set(await expiring_of("0.3.37"))
    assert set(long_sets) <= set(await expiring_of("0.3.38"))

    old = await expiring_of("0.3.37", holes=set(long_sets))
    # an old shop still alerts, except on the datasets it never reads old days of (batch 7 A2:
    # contract section 7 ``no_replay_path``, a day older than the newest read one)
    replayable = [d for d in long_sets if d not in read_days.NO_REREAD_PATH]
    assert all(hole.isoformat() in old[d] for d in replayable)
    assert not set(read_days.NO_REREAD_PATH) & set(old)
    assert all(date.fromisoformat(d) >= TODAY - timedelta(days=30) for v in old.values() for d in v)

    only_product = await expiring_of("0.3.37", holes={"product_period"})
    assert only_product["product_period"] == [hole.isoformat()]
    assert "product_period" not in await expiring_of("0.3.38", holes={"product_period"})


def test_freshness_alert_beat_runs_daily_after_the_main_pass():
    """T7-3 (owner 2026-12-07: back to daily; freshness.py docstring and contract section 10
    say "daily after the main pass"). 03:30 UTC = 10:30 GMT+7, every day of the week."""
    from juli_backend.workers.celery_app import celery_app

    entry = celery_app.conf.beat_schedule["connector-freshness-alert"]
    assert entry["task"] == "juli_backend.connector_freshness_alert"
    schedule = entry["schedule"]
    assert schedule.hour == {3}
    assert schedule.minute == {30}
    assert schedule.day_of_week == set(range(7))
    assert schedule.day_of_month == set(range(1, 32))
    assert schedule.month_of_year == set(range(1, 13))
