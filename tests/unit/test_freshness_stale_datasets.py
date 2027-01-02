"""GAP-freshness-alert-blind-to-unplanned-readers: the Ops freshness alert judges every dataset
the Connector posts by its own ``ingest_dataset_status`` row, not only the readers a run report
names. Synthetic values only.

The ``session`` fixture is SQLite, not Postgres: the queries here are plain selects (no
Postgres-only functions), so what is proved is the judgment, not the row-level security.
"""

from __future__ import annotations

import re
from datetime import UTC, datetime, timedelta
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


async def _run(session, shop_id, *, age: timedelta, kind="run", readers=None):
    """A tick row; ``readers``: reader -> status word ("ok", "empty", "blocked", ...), or
    "empty:<reason>" for an empty status with its reason."""
    after = {"kind": kind, "outcomes": {}}
    if readers is not None:
        after["readers"] = {
            reader: {"status": word.split(":")[0], "reason": (word.split(":") + [None])[1]}
            for reader, word in readers.items()
        }
    await audit.record(
        session,
        audit.SYSTEM_ACTOR,
        freshness.TICK_ACTION,
        shop_id=shop_id,
        after=after,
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
    _subject, body = freshness.alert_body([(_id(), after)])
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


def _ts_set(source: str, name: str) -> set[str]:
    match = re.search(rf"{name}[^=]*=\s*new Set(?:<[^>]*>)?\(\[(.*?)\]\)", source, re.S)
    assert match, f"{name} not found in config.ts"
    body = re.sub(r"//[^\n]*", "", match.group(1))
    return set(re.findall(r'"([a-z0-9_]+)"', body))


def _ts_reader_datasets(source: str) -> dict[str, str]:
    match = re.search(r"READER_DATASETS[^=]*=\s*\{(.*?)\n\};", source, re.S)
    assert match, "READER_DATASETS not found in config.ts"
    out: dict[str, str] = {}
    for reader, names in re.findall(r"(\w+):\s*\[([^\]]*)\]", match.group(1)):
        for dataset in re.findall(r'"([a-z0-9_]+)"', names):
            out[dataset] = reader
    return out


def test_post_empty_is_pinned_to_the_connector_source():
    source = CONFIG_TS.read_text(encoding="utf-8")
    assert _ts_set(source, "POST_EMPTY_DATASETS") == freshness.CONNECTOR_POST_EMPTY


def test_dataset_readers_are_pinned_to_the_connector_source():
    source = CONFIG_TS.read_text(encoding="utf-8")
    declared = {
        d: r for d, r in _ts_reader_datasets(source).items() if d not in NOT_POSTED_AS_OWN_DATASET
    }
    assert declared == freshness.CONNECTOR_DATASET_READER


async def test_a_dataset_posted_only_with_rows_is_not_stale_while_its_reader_answers_empty(
    session,
):
    """MED-1 (0.3.58 verify): a shop with no returns posts no order_returns row; its reader still
    answers "empty", so the old row is not a quiet dataset."""
    shop = await _shop(session)
    await _status(session, shop.id, "order_returns", age=timedelta(days=4))
    await _run(session, shop.id, age=timedelta(hours=2), readers={"returns": "empty"})
    assert await freshness.stale_datasets(session, shop.id, now=NOW) == {}


async def test_a_dataset_posted_only_with_rows_is_stale_when_its_reader_did_not_answer(session):
    shop = await _shop(session)
    await _status(session, shop.id, "order_returns", age=timedelta(days=4))
    await _run(session, shop.id, age=timedelta(hours=2), readers={"returns": "blocked"})
    assert "order_returns" in await freshness.stale_datasets(session, shop.id, now=NOW)


async def test_a_dataset_posted_even_when_empty_is_stale_whatever_its_reader_said(session):
    shop = await _shop(session)
    await _status(session, shop.id, "item_traffic_sources", age=timedelta(days=3))
    await _run(session, shop.id, age=timedelta(hours=2), readers={"item_traffic": "ok"})
    assert "item_traffic_sources" in await freshness.stale_datasets(session, shop.id, now=NOW)


async def test_on_request_and_readerless_datasets_are_never_judged_by_age(session):
    shop = await _shop(session)
    await _status(session, shop.id, "market_search", age=timedelta(days=8))
    await _status(session, shop.id, "combo_settings", age=timedelta(days=8))
    await _status(session, shop.id, "promotions", age=timedelta(days=8))  # no reader of its own
    await _run(session, shop.id, age=timedelta(hours=2))
    assert await freshness.stale_datasets(session, shop.id, now=NOW) == {}


async def test_never_posted_is_not_listed_while_its_reader_answers_empty(session):
    """A shop with no affiliate orders: the reader answers "empty", nothing is posted."""
    shop = await _shop(session)
    await _version(session, shop.id, "0.3.58")
    await _run(session, shop.id, age=timedelta(days=5))
    await _run(session, shop.id, age=timedelta(hours=2), readers={"affiliate": "empty"})
    found = await freshness.stale_datasets(session, shop.id, now=NOW)
    assert "affiliate_order_lines" not in found


async def test_a_post_empty_dataset_whose_reader_found_nothing_to_read_is_not_quiet(session):
    """MED-2 (round 2): a shop with no group ads campaign: ads_products skips its page
    (no_group_campaigns) and posts no ads_campaign_period, not even an empty one."""
    shop = await _shop(session)
    await _version(session, shop.id, "0.3.58")
    await _status(session, shop.id, "item_traffic_sources", age=timedelta(days=3))
    await _run(session, shop.id, age=timedelta(days=5))
    await _run(
        session,
        shop.id,
        age=timedelta(hours=2),
        readers={"ads_products": "empty:no_group_campaigns", "item_traffic": "empty:no_items"},
    )
    found = await freshness.stale_datasets(session, shop.id, now=NOW)
    assert "ads_campaign_period" not in found  # never posted, but nothing to read
    assert "item_traffic_sources" not in found  # stale row, but nothing to read


async def test_a_post_empty_dataset_read_empty_on_its_page_is_still_judged_by_its_post(session):
    """The page opened and answered zero rows ("done:...=empty"): a POST_EMPTY dataset posts
    that answer, so no post is still quiet."""
    shop = await _shop(session)
    await _status(session, shop.id, "ads_campaign_period", age=timedelta(days=3))
    await _run(session, shop.id, age=timedelta(hours=2), readers={"ads_products": "empty:empty"})
    assert "ads_campaign_period" in await freshness.stale_datasets(session, shop.id, now=NOW)
