"""Connector 0.3.55 (verifier F1): a primary computer whose daily run ends ``lane_cap`` or
``session_dead`` cannot read the shop's pages, exactly like ``budget_spent``: the standby takes over
(role ``acting``) and is handed the hole days, and the primary is handed none.

Real rows end to end: two paired computers, the primary's run report posted through the real tick
route (an audit row), its token state, the primary store, then ``computers`` -> ``assign_role`` ->
``claim_holes``. Synthetic values only (SQLite).
"""

from __future__ import annotations

import uuid
from datetime import timedelta
from typing import Any

import pytest
from sqlalchemy import select

from juli_backend.models.ingest import IngestToken
from juli_backend.models.shopee_connector import ShopeeConnectorTokenState
from juli_backend.services.ingest import read_day_claims as claims
from juli_backend.services.ingest.rate_limit import InMemoryRateGate, set_ingest_rate_gate
from tests.support.api import client_for
from tests.unit.test_connector_read_days import NOW_UTC, TODAY
from tests.unit.test_ingest_gateway import _paired_client, _shopee_tenant

V55 = {"X-Connector-Version": "0.3.55"}
#: after the 09:30 VN takeover of TODAY (02:30 UTC)
AFTER_TAKEOVER = NOW_UTC


@pytest.fixture(autouse=True)
def stores(monkeypatch):
    monkeypatch.setenv("CONNECTOR_MIN_VERSION", "0.0.0")
    set_ingest_rate_gate(InMemoryRateGate())
    claims.set_read_day_claim_store(claims.InMemoryReadDayClaims())
    claims.set_primary_store(claims.InMemoryPrimaryStore())
    yield
    claims.set_primary_store(None)
    claims.set_read_day_claim_store(None)
    set_ingest_rate_gate(None)


def _holes() -> dict[str, Any]:
    return {
        "as_of": TODAY.isoformat(),
        "window_days": 30,
        "datasets": {
            "shop_overview": {"missing": ["2026-11-17", "2026-11-18"]},
            "item_traffic_sources": {"missing": ["2026-11-10", "2026-11-11"]},
        },
    }


def _run(result: str, **over: Any) -> dict[str, Any]:
    body: dict[str, Any] = {
        "platform": "shopee",
        "kind": "run",
        "trigger": "daily",
        "result": result,
        "day": TODAY.isoformat(),
        "outcomes": {"ads": "waiting_budget"},
        "source_version": "0.3.55",
    }
    body.update(over)
    return body


async def _pair(session, ext, user, shop) -> tuple[dict[str, str], uuid.UUID]:
    before = set(
        (
            await session.execute(select(IngestToken.id).where(IngestToken.shop_id == shop.id))
        ).scalars()
    )
    _app, code = await _paired_client(session, shop, user)
    paired = await ext.post("/v1/ingest/pair", json={"code": code, "platform": "shopee"})
    assert paired.status_code == 200, paired.text
    after = set(
        (
            await session.execute(select(IngestToken.id).where(IngestToken.shop_id == shop.id))
        ).scalars()
    )
    (new,) = after - before
    return {"Authorization": f"Bearer {paired.json()['token']}"}, new


async def _day_of_two_computers(
    session, result: str
) -> tuple[Any, uuid.UUID, uuid.UUID, claims.Computers]:
    """A is the primary and posts today's daily run ending ``result``; B is the standby."""
    user, shop = await _shopee_tenant(session)
    app, _ = await _paired_client(session, shop, user)
    async with client_for(app) as ext:
        (a, a_id) = await _pair(session, ext, user, shop)
        (_b, b_id) = await _pair(session, ext, user, shop)
        res = await ext.post("/v1/ingest/connector-ticks", json=_run(result), headers={**a, **V55})
        assert res.status_code == 202, res.text
    moment = AFTER_TAKEOVER.replace(tzinfo=None) - timedelta(hours=1)
    for token in (a_id, b_id):
        row = await session.get(ShopeeConnectorTokenState, token)
        if row is None:
            row = ShopeeConnectorTokenState(token_id=token, shop_id=shop.id, reader_blocks=[])
            session.add(row)
        row.heartbeat_at = moment
        row.connector_version = "0.3.55"
        row.seller_centre_open = False
    await session.flush()
    key = f"juli:ingest:primary:{shop.id}"
    since = (AFTER_TAKEOVER - timedelta(days=1)).timestamp()
    await claims.get_primary_store().set(key, f"{a_id}|{since}", 3600, only_if_absent=False)
    comps = await claims.computers(session, shop.id, now=AFTER_TAKEOVER, today=TODAY)
    return shop, a_id, b_id, comps


@pytest.mark.parametrize("result", ["lane_cap", "session_dead", "budget_spent"])
async def test_f1_a_primary_that_cannot_read_hands_the_day_to_the_standby(session, result):
    shop, a_id, b_id, comps = await _day_of_two_computers(session, result)
    assert comps.unavailable.get(str(a_id)) == claims.EVERYTHING  # today's report names A, not B
    assert str(b_id) not in comps.unavailable

    standby = await claims.assign_role(
        session, shop_id=shop.id, token_id=b_id, comps=comps, now=AFTER_TAKEOVER
    )
    assert standby.role == claims.ROLE_ACTING

    taken = await claims.claim_holes(
        claims.restrict(_holes(), standby),
        shop_id=shop.id,
        token_id=b_id,
        now=AFTER_TAKEOVER,
        released=comps.released,
        unavailable=comps.unavailable.get(str(b_id), frozenset()),
    )
    assert taken["datasets"], "the standby is handed the hole days"

    primary = await claims.claim_holes(
        _holes(),
        shop_id=shop.id,
        token_id=a_id,
        now=AFTER_TAKEOVER,
        released=comps.released,
        unavailable=comps.unavailable.get(str(a_id), frozenset()),
    )
    assert primary["datasets"] == {}, "the primary that cannot read is handed none"


async def test_f1_a_primary_whose_run_finished_keeps_the_day(session):
    shop, a_id, b_id, comps = await _day_of_two_computers(session, "finished")
    assert str(a_id) not in comps.unavailable
    standby = await claims.assign_role(
        session, shop_id=shop.id, token_id=b_id, comps=comps, now=AFTER_TAKEOVER
    )
    assert standby.role == claims.ROLE_STANDBY
