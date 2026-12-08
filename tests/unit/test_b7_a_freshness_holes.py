"""Batch 7 A2: a day that nothing will read again is not a "missing" day about to expire.

K0 contract section 7 ``no_replay_path`` (server-decided): for a KNOWN version below 0.3.38 the
five affiliate period datasets are read for the newest report day only, so their days older than
the newest day Juli read are ``not_available`` and never raise the Ops freshness alert. Days newer
than it, other datasets, a 0.3.38 Connector and an unknown version keep ``missing``.
Synthetic values only (SQLite).
"""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta

import pytest

from juli_backend.services.ingest import freshness, read_days
from juli_backend.services.ingest.rate_limit import InMemoryRateGate, set_ingest_rate_gate
from tests.unit.test_connector_read_days import _post
from tests.unit.test_ingest_gateway import _shopee_tenant

TODAY = date(2026, 12, 12)
NOW = datetime(2026, 12, 12, 3, 0, tzinfo=UTC)
AFF = "affiliate_shop_period"


@pytest.fixture(autouse=True)
def stores(monkeypatch):
    monkeypatch.setenv("CONNECTOR_MIN_VERSION", "0.0.0")
    monkeypatch.setattr(read_days, "vietnam_today", lambda now=None: TODAY)
    set_ingest_rate_gate(InMemoryRateGate())
    yield
    set_ingest_rate_gate(None)


async def _record(session, version, *, newest: int, also: tuple[int, ...] = ()):
    _user, shop = await _shopee_tenant(session)
    for dataset in (AFF, "item_traffic_sources"):
        for n in (newest, *also):
            day = TODAY - timedelta(days=n)
            session.add(_post(shop.id, dataset, day, day))
    await session.flush()
    return await freshness.freshness(session, shop.id, "shopee", today=TODAY, version=version)


@pytest.mark.parametrize("version", ["0.3.37", "0.3.31"])
async def test_known_old_connector_affiliate_days_before_the_newest_read_are_no_replay_path(
    session, version
):
    record = await _record(session, version, newest=5)
    aff = record[AFF]
    old = TODAY - timedelta(days=28)
    assert aff[old] == {
        "status": "not_available",
        "reason": "no_replay_path",
        "expires_on": old + timedelta(days=31),
    }
    assert aff[TODAY - timedelta(days=5)]["status"] in ("read", "empty")
    # newer than the newest read day: the Connector reads it next, still missing
    assert aff[TODAY - timedelta(days=2)]["status"] == "missing"
    # a dataset with a re-read path keeps its hole
    assert record["item_traffic_sources"][old]["status"] == "missing"
    soon = freshness.expiring(record, TODAY)
    assert AFF not in soon
    assert old in soon["item_traffic_sources"]


async def test_a_0_3_38_connector_replays_affiliate_days_so_they_stay_missing(session):
    record = await _record(session, "0.3.38", newest=5)
    assert record[AFF][TODAY - timedelta(days=28)]["status"] == "missing"


async def test_no_read_day_at_all_leaves_the_days_missing(session):
    _user, shop = await _shopee_tenant(session)
    record = await freshness.freshness(session, shop.id, "shopee", today=TODAY, version="0.3.37")
    assert record[AFF][TODAY - timedelta(days=28)]["status"] == "missing"


@pytest.mark.parametrize("version", ["", "garbage"])
async def test_an_unknown_version_keeps_the_affiliate_days_missing(session, version):
    record = await _record(session, version, newest=5)
    old = TODAY - timedelta(days=28)
    assert record[AFF][old] == {
        "status": "missing",
        "reason": None,
        "expires_on": old + timedelta(days=31),
    }
    assert old in freshness.expiring(record, TODAY)[AFF]
