"""Batch 7 A2 (verifier fix): the Ops freshness alert says "Connector outdated" and judges the shop
on the windows of the NEWEST Connector version that posted lately (owner 2026-12-08: a 0.3.38+
computer can re-read the 60-day band, so its days must keep alerting).

- ``outdated_versions``: the known versions below ``min_version.MIN_SUPPORTED`` (D378, raised by
  hand, not the release in ``apps/connector/package.json``) among the last
  reporter (``shopee_connector_state``) and the extension posts of the last 7 days; shown in the
  alert row and the e-mail text. A post older than 7 days or not from the extension is ignored.
- Two computers on different versions: the 60-day windows, no ``no_replay_path`` silencing, and
  no flip with whichever reported last.
Synthetic values only (SQLite).
"""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta

import pytest

from juli_backend.models.shopee_connector import ShopeeConnectorState
from juli_backend.services.ingest import freshness, min_version, read_days
from juli_backend.services.ingest.rate_limit import InMemoryRateGate, set_ingest_rate_gate
from tests.unit.test_connector_read_days import _post
from tests.unit.test_ingest_gateway import _shopee_tenant

TODAY = date(2026, 12, 12)
NOW = datetime(2026, 12, 12, 3, 0, tzinfo=UTC)
_MAJOR, _MINOR, _PATCH = min_version.MIN_SUPPORTED
CURRENT = f"{_MAJOR}.{_MINOR}.{_PATCH}"  # the oldest supported version: never outdated
OLD = f"{_MAJOR}.{_MINOR}.{_PATCH - 1}"  # one patch below it
NEXT_RELEASE = f"{_MAJOR}.{_MINOR}.{_PATCH + 1}"  # a newer release (e.g. package.json bumped)


@pytest.fixture(autouse=True)
def stores(monkeypatch):
    monkeypatch.setenv("CONNECTOR_MIN_VERSION", "0.0.0")
    monkeypatch.setattr(read_days, "vietnam_today", lambda now=None: TODAY)
    # only datasets a plain day post covers: the long-window ones and a 30-day one
    names = tuple(sorted(read_days.LONG_WINDOW_DATASETS)) + ("item_performance",)
    monkeypatch.setattr(freshness, "DAILY_DATASETS", names)
    set_ingest_rate_gate(InMemoryRateGate())
    yield
    set_ingest_rate_gate(None)


async def _shop(session, last: str | None, posted: tuple[tuple[str, int, str], ...] = ()):
    """Every day of the 30-day window read (old posts); the 31..60 band is a hole. ``posted``:
    ``(version, days_ago, source)`` of one more recent post each."""
    _user, shop = await _shopee_tenant(session)
    for dataset in freshness.DAILY_DATASETS:
        for n in range(1, read_days.WINDOW_DAYS + 1):
            day = TODAY - timedelta(days=n)
            session.add(_post(shop.id, dataset, day, day))
    for version, days_ago, source in posted:
        row = _post(shop.id, "item_performance", TODAY, TODAY, source=source)
        row.source_version = version
        row.received_at = NOW.replace(tzinfo=None) - timedelta(days=days_ago)
        session.add(row)
    if last is not None:
        session.add(
            ShopeeConnectorState(
                shop_id=shop.id, connector_version=last, updated_at=datetime(2026, 12, 11)
            )
        )
    await session.flush()
    return shop


async def test_a_release_bump_does_not_warn_shops_on_the_supported_version(session):
    """D378: package.json at the next release (a computer already posting it) while the shop's
    other computer posts the supported version: NO outdated warning."""
    shop = await _shop(
        session, NEXT_RELEASE, posted=((CURRENT, 1, "extension"), (NEXT_RELEASE, 1, "extension"))
    )
    after = await freshness.alert_content(session, shop.id, now=NOW)
    assert after is not None  # the 60-day band is a hole
    assert after["outdated_versions"] == []
    _subject, body = freshness.alert_body([(shop.id, after)])
    assert "Connector cũ (" not in body


async def test_an_outdated_last_reporter_is_in_the_alert_row_and_the_mail(session):
    shop = await _shop(session, OLD)
    after = await freshness.alert_shop(session, shop.id, now=NOW)
    assert after is not None
    assert after["outdated_versions"] == [OLD]
    assert after["min_supported"] == CURRENT
    assert after["expiring"] == {}  # judged on its own 30-day windows: no band day
    _subject, body = freshness.alert_body([(shop.id, after)])
    assert f"Connector cũ ({OLD}; cần tối thiểu {CURRENT}), cần cập nhật" in body


async def test_a_current_shop_is_not_outdated(session):
    shop = await _shop(session, CURRENT, posted=((CURRENT, 1, "extension"),))
    after = await freshness.alert_content(session, shop.id, now=NOW)
    assert after is not None  # the 60-day band is a hole for a current Connector
    assert after["outdated_versions"] == []
    _subject, body = freshness.alert_body([(shop.id, after)])
    assert "Connector cũ (" not in body


def _band_alerts(after) -> bool:
    """Every 60-day dataset lists its oldest band day, the affiliate ones (no re-read path below
    0.3.38) included: the 60-day windows, nothing silenced as ``no_replay_path``."""
    oldest = (TODAY - timedelta(days=read_days.LONG_WINDOW_DAYS)).isoformat()
    return all(oldest in after["expiring"].get(d, []) for d in read_days.LONG_WINDOW_DATASETS)


async def test_a_recent_old_post_names_the_old_computer_but_the_newest_decides_the_window(session):
    shop = await _shop(session, CURRENT, posted=((OLD, 2, "extension"), (CURRENT, 1, "extension")))
    after = await freshness.alert_content(session, shop.id, now=NOW)
    assert after is not None
    assert after["outdated_versions"] == [OLD]
    assert _band_alerts(after)


async def test_the_last_reporter_counts_and_only_all_old_versions_give_30_day_windows(session):
    shop = await _shop(session, CURRENT, posted=((OLD, 2, "extension"),))
    after = await freshness.alert_content(session, shop.id, now=NOW)
    assert after is not None
    # the last reporter counts too: it is current, so the band still alerts
    assert _band_alerts(after)
    shop = await _shop(session, OLD, posted=((OLD, 2, "extension"),))
    after = await freshness.alert_content(session, shop.id, now=NOW)
    assert after is not None
    assert after["expiring"] == {} and after["outdated_versions"] == [OLD]


@pytest.mark.parametrize("days_ago,source", [(8, "extension"), (1, "file")])
async def test_an_old_post_outside_the_lookback_or_not_from_the_connector_is_ignored(
    session, days_ago, source
):
    shop = await _shop(session, CURRENT, posted=((OLD, days_ago, source),))
    after = await freshness.alert_content(session, shop.id, now=NOW)
    assert after is not None
    assert after["outdated_versions"] == []
    assert _band_alerts(after)  # the current version's 60-day band


async def test_two_computers_on_different_versions_do_not_flip_the_window(session):
    """Owner 2026-12-08: posts from 0.3.36 and the current release in one week give the 60-day
    windows and no silencing, whichever computer reported last; the old one is named."""
    old = "0.3.36"
    posted = ((old, 3, "extension"), (CURRENT, 1, "extension"))
    got = []
    for last in (CURRENT, old):
        shop = await _shop(session, last, posted=posted)
        after = await freshness.alert_content(session, shop.id, now=NOW)
        assert after is not None
        assert _band_alerts(after)
        got.append((after["expiring"], after["outdated_versions"]))
    assert got[0] == got[1]
    assert got[0][1] == [old]
