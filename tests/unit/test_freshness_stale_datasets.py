"""GAP-freshness-alert-blind-to-unplanned-readers: the Ops freshness alert judges every dataset
the Connector posts by its own ``ingest_dataset_status`` row, not only the readers a run report
names. Synthetic values only.

The ``session`` fixture is SQLite, not Postgres: the queries here are plain selects (no
Postgres-only functions), so what is proved is the judgment, not the row-level security.
"""

from __future__ import annotations

import re
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

import pytest

from juli_backend.models.ingest import IngestDatasetStatus
from juli_backend.models.shopee_connector import ShopeeConnectorState
from juli_backend.services.ingest import freshness
from juli_backend.services.ops import audit
from tests.support.builders import make_tenant

NOW = datetime(2027, 1, 2, 4, 0, tzinfo=UTC)
NAIVE_NOW = NOW.replace(tzinfo=None)
CONFIG_TS = Path(__file__).resolve().parents[2] / "apps/connector/src/platforms/shopee/config.ts"


@pytest.fixture(autouse=True)
def no_planned_days(monkeypatch):
    """No per-day dataset: the alert can only come from the dataset rows."""
    monkeypatch.setattr(freshness, "DAILY_DATASETS", ())


async def _shop(session):
    _user, shop = await make_tenant(session, platform="shopee", tiktok_shop_id=None)
    return shop


async def _status(
    session,
    shop_id,
    dataset,
    *,
    age: timedelta,
    source="extension",
    version="0.3.38",
    drift="ok",
):
    at = NAIVE_NOW - age
    session.add(
        IngestDatasetStatus(
            shop_id=shop_id,
            platform="shopee",
            dataset=dataset,
            last_ingest_at=at,
            last_period_end=at.date(),
            last_source=source,
            last_source_version=version,
            drift_state=drift,
            updated_at=at,
        )
    )
    await session.flush()


async def _run(session, shop_id, *, age: timedelta, kind="run"):
    await audit.record(
        session,
        audit.SYSTEM_ACTOR,
        freshness.TICK_ACTION,
        shop_id=shop_id,
        after={"kind": kind, "outcomes": {}},
        at=NAIVE_NOW - age,
    )


async def _version(session, shop_id, version):
    session.add(
        ShopeeConnectorState(
            shop_id=shop_id, connector_version=version, updated_at=NAIVE_NOW - timedelta(hours=1)
        )
    )
    await session.flush()


async def test_a_stale_row_of_a_live_connector_is_listed(session):
    shop = await _shop(session)
    await _status(session, shop.id, "affiliate_order_lines", age=timedelta(days=3))
    await _run(session, shop.id, age=timedelta(hours=2))
    found = await freshness.stale_datasets(session, shop.id, now=NOW)
    entry = found["affiliate_order_lines"]
    assert entry["last_version"] == "0.3.38"
    assert entry["drift"] is False and entry["source"] == "extension"
    assert entry["last_ingest"] == (NAIVE_NOW - timedelta(days=3)).isoformat()
    assert entry["period_end"] == (NAIVE_NOW - timedelta(days=3)).date().isoformat()


async def test_a_fresh_row_is_not_listed(session):
    shop = await _shop(session)
    await _status(session, shop.id, "order_lines", age=timedelta(hours=47))
    await _run(session, shop.id, age=timedelta(hours=2))
    assert await freshness.stale_datasets(session, shop.id, now=NOW) == {}


async def test_a_stale_row_with_no_run_report_in_24_hours_is_not_listed(session):
    shop = await _shop(session)
    await _status(session, shop.id, "order_lines", age=timedelta(days=5))
    await _run(session, shop.id, age=timedelta(hours=30))
    await _run(session, shop.id, age=timedelta(hours=1), kind="heartbeat")  # not a run
    assert await freshness.stale_datasets(session, shop.id, now=NOW) == {}


async def test_optional_and_retired_datasets_are_not_listed(session, monkeypatch):
    monkeypatch.setattr(freshness, "RETIRED_DATASETS", frozenset({"voucher_settings"}))
    shop = await _shop(session)
    await _status(session, shop.id, "ads_hourly", age=timedelta(days=5))
    await _status(session, shop.id, "voucher_settings", age=timedelta(days=5))
    await _run(session, shop.id, age=timedelta(hours=2))
    assert await freshness.stale_datasets(session, shop.id, now=NOW) == {}


async def test_sample_and_file_rows_are_not_listed(session):
    shop = await _shop(session)
    await _status(session, shop.id, "order_lines", age=timedelta(days=5), source="sample")
    await _status(session, shop.id, "order_income", age=timedelta(days=5), source="file")
    await _run(session, shop.id, age=timedelta(hours=2))
    assert await freshness.stale_datasets(session, shop.id, now=NOW) == {}


async def test_a_drifted_row_is_listed_with_drift(session):
    shop = await _shop(session)
    await _status(session, shop.id, "order_income", age=timedelta(days=4), drift="drift")
    await _run(session, shop.id, age=timedelta(hours=2))
    found = await freshness.stale_datasets(session, shop.id, now=NOW)
    assert found["order_income"]["drift"] is True


async def test_a_dataset_never_posted_is_listed_after_the_grace_only(session):
    shop = await _shop(session)
    await _version(session, shop.id, "0.3.57")
    await _status(session, shop.id, "order_lines", age=timedelta(hours=1))
    await _run(session, shop.id, age=timedelta(hours=1))
    await _run(session, shop.id, age=timedelta(hours=47))  # first run report: inside the grace
    assert await freshness.stale_datasets(session, shop.id, now=NOW) == {}
    await _run(session, shop.id, age=timedelta(hours=49))  # now the first one is older than 48 h
    found = await freshness.stale_datasets(session, shop.id, now=NOW)
    assert found["affiliate_order_lines"] == {
        "never_posted": True,
        "since": "0.3.6",
        "source": "extension",
    }
    assert "order_lines" not in found  # posted
    assert "ads_hourly" not in found  # optional
    assert "market_search" not in found  # read on request, may never post


async def test_never_posted_respects_the_version_the_dataset_first_shipped_in(session):
    shop = await _shop(session)
    await _version(session, shop.id, "0.3.38")
    await _run(session, shop.id, age=timedelta(hours=1))
    await _run(session, shop.id, age=timedelta(days=5))
    found = await freshness.stale_datasets(session, shop.id, now=NOW)
    assert "affiliate_order_lines" in found
    assert "sku_performance" not in found  # first posted by 0.3.43
    assert "voucher_daily" not in found  # first posted by 0.3.40


async def test_the_affiliate_case_raises_the_alert_and_the_mail_names_it(session):
    """Last ingest 18 days ago, the Connector ran daily throughout: one alert row's worth."""
    shop = await _shop(session)
    await _status(session, shop.id, "affiliate_order_lines", age=timedelta(days=18))
    for n in range(0, 18):
        await _run(session, shop.id, age=timedelta(days=n, hours=2))
    after = await freshness.alert_content(session, shop.id, now=NOW)
    assert after is not None
    assert list(after["stale_datasets"]) == ["affiliate_order_lines"]
    _subject, body = freshness.alert_body([(shop.id, after)])
    assert "affiliate_order_lines: không nhận dữ liệu từ 15/12 (0.3.38)" in body
    written = await freshness.alert_shop(session, shop.id, now=NOW)
    assert written is not None
    assert await freshness.alert_shop(session, shop.id, now=NOW) is None  # one row per VN day


async def test_the_mail_names_a_never_posted_dataset_in_its_own_words():
    after = {
        "stale_datasets": {
            "voucher_daily": {"never_posted": True, "since": "0.3.40", "source": "extension"}
        }
    }
    _subject, body = freshness.alert_body([(date(2027, 1, 2).toordinal() and _id(), after)])
    assert "voucher_daily: chưa từng nhận dữ liệu" in body


def _id():
    import uuid

    return uuid.UUID(int=1)


def _strip_comments(text: str) -> str:
    return re.sub(r"//[^\n]*", "", re.sub(r"/\*.*?\*/", "", text, flags=re.S))


def _union_names(source: str, name: str) -> set[str]:
    # comments first: they carry ";" and quotes of their own
    match = re.search(rf"export type {name} =(.*?);", _strip_comments(source), flags=re.S)
    assert match, f"{name} not found in config.ts"
    return set(re.findall(r'"([a-z0-9_]+)"', match.group(1)))


#: Names in the Connector's dataset unions that are NOT a dataset of their own:
#: ``flash_sale`` is read from the Flash Sale page but posted as ``promotion_daily`` rows
#: (promo_type "Flash Sale"), so it never has a status row.
NOT_POSTED_AS_OWN_DATASET = {"flash_sale"}


def test_the_dataset_constant_is_pinned_to_the_connector_source_both_ways():
    source = CONFIG_TS.read_text(encoding="utf-8")
    declared = (
        _union_names(source, "MydataDataset") | _union_names(source, "ReaderDataset")
    ) - NOT_POSTED_AS_OWN_DATASET
    assert len(declared) > 30, "the parser found too few datasets"
    held = set(freshness.CONNECTOR_DATASETS_SINCE)
    assert declared - held == set(), "a Connector dataset has no first version here"
    assert held - declared == set(), "a dataset here is not declared by the Connector"
    assert freshness.NEVER_POSTED_EXEMPT <= held
