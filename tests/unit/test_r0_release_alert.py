"""R0.B11 (D473 Q1, owner 2026-12-15): the existing Connector freshness Ops alert names a shop on a
Connector older than the R0 release (0.3.43) and the version it runs; nothing is refused and the
hard minimum does not move. The alert row also carries the per-dataset freshness record
(R0.B8, ``dataset_freshness``): a day never read reads as no data (``last_day`` None, a gap),
never as 0 (R0.B9). Synthetic values only (SQLite)."""

from __future__ import annotations

from datetime import timedelta

import pytest

from juli_backend.services.ingest import freshness, read_days
from juli_backend.services.ingest.rate_limit import InMemoryRateGate, set_ingest_rate_gate
from tests.unit.test_b7_a_outdated_connector import NOW, TODAY, _shop
from tests.unit.test_connector_read_days import _post
from tests.unit.test_ingest_gateway import _shopee_tenant

BELOW = "0.3.42"  # supported (>= MIN_SUPPORTED) but older than the R0 release
RELEASE = "0.3.43"


@pytest.fixture(autouse=True)
def stores(monkeypatch):
    monkeypatch.setenv("CONNECTOR_MIN_VERSION", "0.0.0")
    monkeypatch.setattr(read_days, "vietnam_today", lambda now=None: TODAY)
    # one 30-day dataset only: every window day read leaves nothing else to report
    monkeypatch.setattr(freshness, "DAILY_DATASETS", ("item_performance",))
    set_ingest_rate_gate(InMemoryRateGate())
    yield
    set_ingest_rate_gate(None)


async def test_a_shop_below_the_r0_release_alone_raises_the_alert_naming_its_version(session):
    shop = await _shop(session, BELOW, posted=((BELOW, 1, "extension"),))
    after = await freshness.alert_shop(session, shop.id, now=NOW)
    assert after is not None
    assert after["below_release"] == BELOW and after["release"] == RELEASE
    assert after["outdated_versions"] == [] and after["expiring_days"] == 0
    _subject, body = freshness.alert_body([(shop.id, after)])
    assert f"Connector {BELOW} chưa có bản {RELEASE}, cần cập nhật" in body
    assert "Connector cũ (" not in body  # not the hard-minimum wording


async def test_a_shop_on_the_r0_release_with_nothing_else_has_no_alert(session):
    shop = await _shop(session, RELEASE, posted=((RELEASE, 1, "extension"),))
    assert await freshness.alert_content(session, shop.id, now=NOW) is None


async def test_the_alert_row_carries_the_per_dataset_freshness_record(session):
    shop = await _shop(session, BELOW, posted=((BELOW, 1, "extension"),))
    after = await freshness.alert_content(session, shop.id, now=NOW)
    assert after is not None
    yesterday = (TODAY - timedelta(days=1)).isoformat()
    assert after["datasets"] == {
        "item_performance": {"last_day": yesterday, "complete": True, "gaps": 0}
    }


async def test_a_dataset_never_read_reads_as_no_data_not_zero(session):
    """B9 at a real consumer: the alert row of a shop that never read the dataset."""
    _user, shop = await _shopee_tenant(session)
    day = TODAY - timedelta(days=3)
    # a post of ANOTHER dataset sets the version; item_performance has no day at all
    row = _post(shop.id, "shop_overview", day, day)
    row.source_version = BELOW
    row.received_at = NOW.replace(tzinfo=None) - timedelta(days=1)
    session.add(row)
    await session.flush()
    after = await freshness.alert_content(session, shop.id, now=NOW)
    assert after is not None
    got = after["datasets"]["item_performance"]
    assert got["last_day"] is None  # no data: no day, no figure
    assert got["complete"] is False and got["gaps"] == read_days.WINDOW_DAYS
