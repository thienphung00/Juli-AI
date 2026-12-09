"""batch 8 (t2-connector A5): the primary hands off to a live computer. Synthetic ids only (SQLite).

The live shape (four unrevoked tokens of one shop, 2026-12-08/09, shapes only): the primary last
beat in the evening with Seller Centre closed and went to sleep; another computer kept beating with
Seller Centre open. Before batch 8 the live computer stayed a standby until 09:30 VN (the 48 h
silent rule was the only handoff), so the 06:35 main pass read nothing and the shop had no ingest
for ~14 h.

- H1: the 4-token shape at 06:35 VN: the SC-open computer is now primary (it was a standby)
- H2: a primary beaten < 3 h ago keeps its role; a caller with Seller Centre closed never takes over
- H3: a caller whose own heartbeat is older than the primary's never takes over
- H4: assign_role reads the caller's own token row and writes it as the new primary
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta

from juli_backend.models.shopee_connector import ShopeeConnectorTokenState
from juli_backend.services.ingest import read_day_claims
from tests.unit.test_ingest_gateway import _shopee_tenant

# 06:35 VN on day D+1 = 23:35 UTC on day D (the main pass)
MAIN_PASS = datetime(2026, 12, 8, 23, 35, tzinfo=UTC)
PRIMARY, LIVE, OLD, OTHER = (str(uuid.UUID(int=n)) for n in (1, 2, 3, 4))


def _naive(moment: datetime) -> datetime:
    return moment.astimezone(UTC).replace(tzinfo=None)


def _decide(*, primary_beat, caller_beat, caller_sc_open, now=MAIN_PASS):
    return read_day_claims.decide_role(
        caller=LIVE,
        primary=PRIMARY,
        primary_heartbeat=_naive(primary_beat),
        primary_version="0.3.38",
        primary_reports=[],
        primary_blocked=frozenset(),
        now=now,
        caller_heartbeat=None if caller_beat is None else _naive(caller_beat),
        caller_seller_centre_open=caller_sc_open,
    )


def test_h1_the_live_computer_takes_over_from_a_primary_asleep_since_the_evening():
    # primary: last beat 18:15 UTC (01:15 VN), SC closed; live: beat 2 min ago, SC open
    got = _decide(
        primary_beat=datetime(2026, 12, 8, 18, 15, tzinfo=UTC),
        caller_beat=MAIN_PASS - timedelta(minutes=2),
        caller_sc_open=True,
    )
    assert got.role == "primary" and got.set_primary
    # the pre-batch-8 call (no caller facts) still waits as a standby: the cause of the 14 h gap
    before = read_day_claims.decide_role(
        caller=LIVE,
        primary=PRIMARY,
        primary_heartbeat=_naive(datetime(2026, 12, 8, 18, 15, tzinfo=UTC)),
        primary_version="0.3.38",
        primary_reports=[],
        primary_blocked=frozenset(),
        now=MAIN_PASS,
    )
    assert before.role == "standby" and not before.set_primary


def test_h2_a_recent_primary_or_a_closed_seller_centre_keeps_the_roles():
    recent = _decide(
        primary_beat=MAIN_PASS - timedelta(hours=2, minutes=59),
        caller_beat=MAIN_PASS,
        caller_sc_open=True,
    )
    assert recent.role == "standby" and not recent.set_primary
    closed = _decide(
        primary_beat=MAIN_PASS - timedelta(hours=6),
        caller_beat=MAIN_PASS,
        caller_sc_open=False,
    )
    assert closed.role == "standby" and not closed.set_primary
    unknown = _decide(
        primary_beat=MAIN_PASS - timedelta(hours=6), caller_beat=MAIN_PASS, caller_sc_open=None
    )
    assert unknown.role == "standby"
    assert read_day_claims.PRIMARY_HANDOFF == timedelta(hours=3)


def test_h3_a_caller_staler_than_the_primary_never_takes_over():
    got = _decide(
        primary_beat=MAIN_PASS - timedelta(hours=5),
        caller_beat=MAIN_PASS - timedelta(hours=6),
        caller_sc_open=True,
    )
    assert got.role == "standby"
    assert (
        _decide(
            primary_beat=MAIN_PASS - timedelta(hours=5), caller_beat=None, caller_sc_open=True
        ).role
        == "standby"
    )


async def test_h4_assign_role_reads_the_callers_row_and_writes_the_handoff(session):
    store = read_day_claims.InMemoryPrimaryStore()
    read_day_claims.set_primary_store(store)
    try:
        _user, shop = await _shopee_tenant(session)
        beats = {
            PRIMARY: (datetime(2026, 12, 8, 18, 15, tzinfo=UTC), "0.3.38", False),
            LIVE: (MAIN_PASS - timedelta(minutes=2), "0.3.38", True),
            OLD: (datetime(2026, 12, 8, 15, 28, tzinfo=UTC), "0.3.36", True),
            OTHER: (datetime(2026, 12, 8, 14, 7, tzinfo=UTC), "0.3.38", False),
        }
        for token, (beat, version, sc_open) in beats.items():
            session.add(
                ShopeeConnectorTokenState(
                    token_id=uuid.UUID(token),
                    shop_id=shop.id,
                    heartbeat_at=_naive(beat),
                    connector_version=version,
                    seller_centre_open=sc_open,
                    reader_blocks=[],
                )
            )
        await session.flush()
        key = f"juli:ingest:primary:{shop.id}"
        since = datetime(2026, 12, 7, 0, 0, tzinfo=UTC).timestamp()
        await store.set(key, f"{PRIMARY}|{since}", 3600, only_if_absent=False)
        comps = read_day_claims.Computers()
        other = await read_day_claims.assign_role(
            session, shop_id=shop.id, token_id=uuid.UUID(OTHER), comps=comps, now=MAIN_PASS
        )
        assert other.role == "standby"  # SC closed: no handoff
        live = await read_day_claims.assign_role(
            session, shop_id=shop.id, token_id=uuid.UUID(LIVE), comps=comps, now=MAIN_PASS
        )
        assert live.role == "primary" and live.set_primary
        assert (await store.get(key))[1].startswith(f"{LIVE}|")
        # the old primary wakes later: it is now the standby
        woke = await read_day_claims.assign_role(
            session,
            shop_id=shop.id,
            token_id=uuid.UUID(PRIMARY),
            comps=comps,
            now=MAIN_PASS + timedelta(minutes=30),
        )
        assert woke.role == "standby"
    finally:
        read_day_claims.set_primary_store(None)


# -- G7: the scheduler's stall report reaches Ops' reader problems -------------------------------


def _stall_tick(outcome: str, trigger: str, at: str) -> dict[str, object]:
    return {
        "platform": "shopee",
        "kind": "run",
        "trigger": trigger,
        "result": "blocked:stalled" if outcome.startswith("blocked") else "finished",
        "day": "2026-12-09",
        "occurred_at": at,
        "outcomes": {"scheduler": outcome},
        "source_version": "0.3.40",
    }


async def test_g7_a_stall_tick_is_an_ops_reader_problem_until_the_run_recovers(
    session, monkeypatch
):
    from juli_backend.services.ingest.rate_limit import InMemoryRateGate, set_ingest_rate_gate
    from juli_backend.services.shopee_recommendations import reader_problems
    from tests.support.api import client_for
    from tests.unit.test_ingest_gateway import _paired_client

    monkeypatch.setenv("CONNECTOR_MIN_VERSION", "0.0.0")
    set_ingest_rate_gate(InMemoryRateGate())
    stalled = "blocked:stalled|since=2026-12-08T01:00:00.000Z"
    try:
        user, shop = await _shopee_tenant(session)
        app, code = await _paired_client(session, shop, user)
        async with client_for(app) as ext:
            paired = await ext.post("/v1/ingest/pair", json={"code": code, "platform": "shopee"})
            auth = {"Authorization": f"Bearer {paired.json()['token']}"}
            sent = await ext.post(
                "/v1/ingest/connector-ticks",
                json=_stall_tick(stalled, "stall", "2026-12-09T03:00:00Z"),
                headers=auth,
            )
            assert sent.status_code == 202, sent.text
            now = datetime.now(UTC).replace(tzinfo=None)
            problems = await reader_problems.reader_problems(session, shop.id, now=now)
            assert [(p["reader"], p["outcome"], p["reason"]) for p in problems] == [
                ("scheduler", stalled, "stalled")
            ]
            back = await ext.post(
                "/v1/ingest/connector-ticks",
                json=_stall_tick("done:recovered", "daily", "2026-12-09T04:00:00Z"),
                headers=auth,
            )
            assert back.status_code == 202, back.text
        now = datetime.now(UTC).replace(tzinfo=None)
        assert await reader_problems.reader_problems(session, shop.id, now=now) == []
    finally:
        set_ingest_rate_gate(None)
