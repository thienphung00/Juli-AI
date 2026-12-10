"""batch 9 round 2, R2-4 (D417): ONE reader computer per shop per GMT+7 day (``read_lease``).

SQLite here; the same scenarios run on Postgres as ``juli_app`` in
``tests/integration/test_b9_t2_read_lease_db.py``. Synthetic values only.

- the first 0.3.42 token that asks takes the day; another gets ``skip_reads`` and the standby role
- the next VN day is a new lease; a revoked / superseded / 3 h silent holder hands it on
- ``others_used``: the requests the shop's other computers reported today, for the holder's budget
- the route: the holder's answer keeps its days, the other's has none, a v1 answer is untouched
"""

from __future__ import annotations

import uuid
from datetime import UTC, date, datetime

import pytest

from juli_backend.services.ingest import read_day_claims, read_days, read_lease, unpaid_retry
from juli_backend.services.ingest.rate_limit import InMemoryRateGate, set_ingest_rate_gate
from tests.support import read_lease_scenarios as sc
from tests.support.api import client_for
from tests.unit.test_ingest_gateway import _paired_client, _shopee_tenant

DAY = date(2026, 12, 12)


@pytest.fixture(autouse=True)
def stores(monkeypatch):
    monkeypatch.setenv("CONNECTOR_MIN_VERSION", "0.0.0")
    set_ingest_rate_gate(InMemoryRateGate())
    read_day_claims.set_read_day_claim_store(read_day_claims.InMemoryReadDayClaims())
    read_day_claims.set_primary_store(read_day_claims.InMemoryPrimaryStore())
    unpaid_retry.set_unpaid_retry_store(unpaid_retry.InMemoryUnpaidRetries())
    yield
    unpaid_retry.set_unpaid_retry_store(None)
    read_day_claims.set_primary_store(None)
    read_day_claims.set_read_day_claim_store(None)
    set_ingest_rate_gate(None)


# -- the lease (shared scenarios) -----------------------------------------------------------------


async def test_r24_two_tokens_same_shop_same_day_one_lease(session):
    _user, shop = await _shopee_tenant(session)
    assert await sc.two_tokens_one_lease(session, shop.id) == [
        "a:reads",
        "a:skip",
        "a:reads",
        "a:skip",
        "a:skip",
    ]


async def test_r24_the_next_vn_day_is_a_new_lease(session):
    _user, shop = await _shopee_tenant(session)
    assert await sc.next_vn_day_is_a_new_lease(session, shop.id) == ["b:reads", "b:skip"]


@pytest.mark.parametrize("how", ["revoked", "superseded"])
async def test_r24_a_revoked_or_superseded_holder_moves_the_lease(session, how):
    _user, shop = await _shopee_tenant(session)
    trace = await sc.gone_holder_moves_the_lease(session, shop.id, how)
    assert trace == ["a:skip", f"b:reads:{how}", "b:skip"]


async def test_r24_a_holder_silent_for_3_hours_moves_the_lease(session):
    _user, shop = await _shopee_tenant(session)
    assert await sc.silent_holder_moves_after_three_hours(session, shop.id) == [
        "a:skip",
        "b:reads:silent",
    ]


async def test_r24_an_older_connector_on_a_free_day_is_answered_as_before(session):
    _user, shop = await _shopee_tenant(session)
    assert await sc.old_connector_on_a_free_day_is_untouched(session, shop.id) == ["none", "none"]


# -- pure -----------------------------------------------------------------------------------------


def _report(day: str, used: object) -> tuple[datetime, dict]:
    return datetime(2026, 12, 12, 1), {"kind": "run", "day": day, "budget": {"used": used}}


def test_r24_others_used_is_the_other_computers_largest_count_of_the_day():
    reports = {
        "me": [_report("2026-12-12", 500)],
        "b": [_report("2026-12-12", 120), _report("2026-12-12", 310), _report("2026-12-11", 790)],
        "c": [_report("2026-12-12", 40), _report("2026-12-12", True), _report("2026-12-12", "9")],
    }
    assert read_lease.others_used(reports, "me", DAY) == 350
    assert read_lease.others_used(reports, "b", DAY) == 540
    assert read_lease.others_used({"b": [_report("2026-12-12", 5000)]}, "me", DAY) == 800
    assert read_lease.others_used({}, "me", DAY) == 0


def test_r24_the_vn_day_turns_at_17_utc():
    assert read_lease.vn_day(datetime(2026, 12, 12, 16, 59, tzinfo=UTC)) == DAY
    assert read_lease.vn_day(datetime(2026, 12, 12, 17, 0, tzinfo=UTC)) == date(2026, 12, 13)


def test_r24_only_0_3_42_and_later_take_the_lease():
    assert [read_lease.takes_lease(v) for v in ("0.3.41", "0.3.42", "0.4.0", None)] == [
        False,
        True,
        True,
        False,
    ]


def test_r24_apply_empties_a_skipping_answer_and_tells_the_holder_the_others_count():
    holder = uuid.uuid4()
    answer = {
        "datasets": {"shop_overview": {"missing": ["2026-12-10"]}},
        "unsettled_orders": {"2026-12-09": ["ab" * 8]},
        "skip_readers": ["ads"],
        "role": "primary",
    }
    moves = datetime(2026, 12, 12, 6, tzinfo=UTC)
    skip = read_lease.apply(answer, read_lease.ReadLease(False, holder, moves_at=moves))
    assert skip["skip_reads"] is True and skip["role"] == "standby"
    assert skip["datasets"] == {} and "unsettled_orders" not in skip and "skip_readers" not in skip
    assert skip["takeover_at"] == "2026-12-12T06:00:00+00:00"
    reads = read_lease.apply(answer, read_lease.ReadLease(True, holder, others_used=130))
    assert reads["skip_reads"] is False and reads["others_used"] == 130
    assert reads["datasets"] == answer["datasets"] and reads["role"] == "primary"


# -- the route ------------------------------------------------------------------------------------


async def _tokens(session, ext, user, shop, n: int) -> list[dict[str, str]]:
    out = []
    for _ in range(n):
        _app, code = await _paired_client(session, shop, user)
        paired = await ext.post("/v1/ingest/pair", json={"code": code, "platform": "shopee"})
        assert paired.status_code == 200, paired.text
        out.append({"Authorization": f"Bearer {paired.json()['token']}"})
    return out


async def test_r24_route_one_computer_reads_the_other_skips_and_the_holder_sees_its_spend(
    session, monkeypatch
):
    now = datetime.now(UTC)
    today = read_lease.vn_day(now)
    monkeypatch.setattr(read_days, "vietnam_today", lambda now=None: today)
    user, shop = await _shopee_tenant(session)
    app, _ = await _paired_client(session, shop, user)
    new = {"X-Connector-Version": "0.3.42"}
    async with client_for(app) as ext:
        tok_a, tok_b = await _tokens(session, ext, user, shop, 2)
        first = await ext.get("/v1/connector/shopee/read-days", headers={**tok_a, **new})
        other = await ext.get("/v1/connector/shopee/read-days", headers={**tok_b, **new})
        older = await ext.get(
            "/v1/connector/shopee/read-days", headers={**tok_b, "X-Connector-Version": "0.3.41"}
        )
        tick = {
            "platform": "shopee",
            "kind": "run",
            "trigger": "manual",
            "result": "finished",
            "day": today.isoformat(),
            "outcomes": {"products": "done"},
            "source_version": "0.3.41",
            "pass": "manual",
            "budget": {"used": 140, "left": 600, "lanes": {"fresh": 140}},
        }
        posted = await ext.post("/v1/ingest/connector-ticks", json=tick, headers={**tok_b, **new})
        assert posted.status_code == 202, posted.text
        again = await ext.get("/v1/connector/shopee/read-days", headers={**tok_a, **new})
    assert first.status_code == other.status_code == older.status_code == 200
    a, b, old = first.json(), other.json(), older.json()
    assert a["skip_reads"] is False and a["role"] == "primary" and a["others_used"] == 0
    assert a["datasets"]  # a new shop: the holder is handed its hole days
    assert b["skip_reads"] is True and b["role"] == "standby" and b["datasets"] == {}
    assert b["takeover_at"] is not None
    # a 0.3.41 Connector (no skip_reads of its own) stands by through the role it obeys
    assert old["role"] == "standby" and old["datasets"] == {}
    assert again.json()["others_used"] == 140


# -- migration 151 --------------------------------------------------------------------------------


def test_r24_migration_151_chains_on_150_and_adds_the_three_model_columns():
    import importlib.util
    from pathlib import Path

    from juli_backend.models.shopee_connector import ShopeeConnectorState

    path = (
        Path(__file__).resolve().parents[2]
        / "backend/src/juli_backend/database/migrations/versions/151_b9_connector_read_lease.py"
    )
    spec = importlib.util.spec_from_file_location("m151", path)
    assert spec is not None and spec.loader is not None
    mig = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mig)
    assert mig.revision == "151_b9_connector_read_lease" and len(mig.revision) <= 32
    assert mig.down_revision == "150_b8_sample_shop_reload_fn"
    source = path.read_text("utf-8")
    columns = {"read_lease_token_id", "read_lease_day", "read_lease_seen_at"}
    assert columns <= set(ShopeeConnectorState.__table__.columns.keys())
    for column in columns:
        assert source.count(f'"{column}"') == 2, column  # added in upgrade, dropped in downgrade


def test_r22_a_0_3_42_evening_pass_tick_is_accepted_and_audited_as_evening():
    from juli_backend.api.routes.ingest_connector_ticks import _PASSES, ConnectorTick, _v2_fields

    tick = ConnectorTick(
        platform="shopee",
        kind="run",
        trigger="evening_pass",
        result="finished",
        day="2026-12-12",
        outcomes={"catchup": "done"},
        source_version="0.3.42",
        **{"pass": "evening"},
        budget={"used": 120, "left": 500, "lanes": {"catchup": 80, "history": 40}},
    )
    assert "evening" in _PASSES
    assert _v2_fields(tick) == {
        "pass": "evening",
        "budget": {"used": 120, "left": 500, "lanes": {"catchup": 80, "history": 40}},
    }
