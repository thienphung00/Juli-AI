"""batch-1202 A2 (server ingest): completeness, status and refusals, synthetic values only.

- A2-1 the optional ``complete`` field: absent = complete; an incomplete post never marks its day
- A2-2 a successful empty answer (0 rows) is stored and marks the day read; an incomplete one not
- A2-3 the dataset status keeps the newest period (an old day posted later never moves it back)
- A2-4 a refused post writes an audit event: dataset, version, reason, never a row
- A2-5 the run report's ``outcomes`` may carry requests per reader, stopped datasets and the
  market result: stored apart from the reader outcomes, ignored when absent
"""

from __future__ import annotations

from datetime import date, datetime
from typing import Any

import pytest
from sqlalchemy import select

from juli_backend.models.ingest import IngestDatasetStatus
from juli_backend.models.ops import OpsAuditLog
from juli_backend.models.shopee_connector import ShopeeConnectorState
from juli_backend.services.ingest import read_days
from juli_backend.services.ingest import status as ingest_status
from juli_backend.services.ingest.rate_limit import InMemoryRateGate, set_ingest_rate_gate
from juli_backend.services.shopee_recommendations import connector_state, reader_problems
from tests.support.api import client_for
from tests.unit.test_ingest_gateway import _paired_client, _shopee_tenant
from tests.unit.test_shopee_file_datasets import _body, _ingest, _shop

TODAY = date(2026, 10, 30)
NOW = datetime(2026, 10, 30, 3, 0)


def _day_post(day: str, captured: str, *, rows: list | None = None, **over: Any) -> dict[str, Any]:
    return _body(
        rows or [],
        source="extension",
        source_version="0.3.38",
        captured_at=captured,
        period={"start": day, "end": day, "granularity": "day"},
        order_type="placed",
        **over,
    )


def _period_post(dataset: str, day: str, **over: Any) -> dict[str, Any]:
    """A 1-day, 0-row post as the Connector sends an empty answer for ``dataset``."""
    granularity = "period" if dataset == "ads_campaign_period" else "day"
    return _body(
        [],
        source="extension",
        source_version="0.3.38",
        captured_at="2026-10-29T09:30:00+07:00",
        period={"start": day, "end": day, "granularity": granularity},
        order_type="placed",
        **over,
    )


async def _status(session, shop, dataset: str) -> IngestDatasetStatus:
    stmt = (
        select(IngestDatasetStatus)
        .where(IngestDatasetStatus.shop_id == shop.id, IngestDatasetStatus.dataset == dataset)
        .execution_options(populate_existing=True)
    )
    return (await session.execute(stmt)).scalar_one()


# -- A2-1 / A2-2 ------------------------------------------------------------------------


@pytest.mark.parametrize("complete", [None, True])
async def test_a2_1_a_post_without_the_field_or_complete_marks_its_day_read(session, complete):
    shop = await _shop(session)
    extra = {} if complete is None else {"complete": complete}
    await _ingest(
        session,
        shop,
        "ads_campaign_daily",
        _day_post("2026-10-28", "2026-10-29T01:00:00Z", **extra),
    )
    covered = await read_days.covered_days(session, shop.id, "shopee", TODAY)
    assert date(2026, 10, 28) in covered["ads_campaign_daily"]


async def test_a2_1_an_incomplete_post_never_marks_its_day_read(session):
    shop = await _shop(session)
    await _ingest(
        session,
        shop,
        "ads_campaign_daily",
        _day_post("2026-10-28", "2026-10-29T01:00:00Z", complete=False),
    )
    covered = await read_days.covered_days(session, shop.id, "shopee", TODAY)
    assert date(2026, 10, 28) not in covered.get("ads_campaign_daily", set())


@pytest.mark.parametrize(
    "dataset", ["item_performance", "item_traffic_sources", "item_by_source", "ads_campaign_period"]
)
async def test_a2_2_a_zero_row_post_of_a_successful_empty_answer_marks_the_day_read(
    session, dataset
):
    shop = await _shop(session)
    result = await _ingest(session, shop, dataset, _period_post(dataset, "2026-10-28"))
    assert result.rows == 0
    assert result.duplicate is False  # stored, not dropped
    covered = await read_days.covered_days(session, shop.id, "shopee", TODAY)
    assert date(2026, 10, 28) in covered[dataset]


@pytest.mark.parametrize("dataset", ["item_performance", "item_traffic_sources"])
async def test_a2_2_a_zero_row_post_flagged_incomplete_does_not_mark_the_day(session, dataset):
    shop = await _shop(session)
    await _ingest(session, shop, dataset, _period_post(dataset, "2026-10-28", complete=False))
    covered = await read_days.covered_days(session, shop.id, "shopee", TODAY)
    assert date(2026, 10, 28) not in covered.get(dataset, set())
    # the complete re-read of the same day is a different post and marks it
    await _ingest(session, shop, dataset, _period_post(dataset, "2026-10-28"))
    covered = await read_days.covered_days(session, shop.id, "shopee", TODAY)
    assert date(2026, 10, 28) in covered[dataset]


# -- A2-3 -------------------------------------------------------------------------------


async def test_a2_3_an_old_day_posted_after_a_newer_one_never_moves_the_status_back(session):
    shop = await _shop(session)
    for day, captured in (
        ("2026-10-29", "2026-10-30T01:00:00Z"),
        ("2026-10-03", "2026-10-30T02:00:00Z"),  # newer capture, much older period
    ):
        await _ingest(session, shop, "ads_campaign_daily", _day_post(day, captured))
    row = await _status(session, shop, "ads_campaign_daily")
    assert (row.last_period_start, row.last_period_end) == (date(2026, 10, 29), date(2026, 10, 29))


# -- A2-4 -------------------------------------------------------------------------------


async def test_a2_4_a_refused_post_is_audited_with_dataset_version_and_reason_only(
    session, monkeypatch
):
    monkeypatch.setenv("CONNECTOR_MIN_VERSION", "0.0.0")
    set_ingest_rate_gate(InMemoryRateGate())
    try:
        user, shop = await _shopee_tenant(session)
        shop_id = shop.id
        app, code = await _paired_client(session, shop, user)
        secret_row = {"date": "2026-10-28", "sales": 987654, "note": "SECRET-BUYER-NAME"}
        body = _day_post("2026-10-28", "2026-10-29T01:00:00Z", rows=[secret_row])
        body["order_type"] = "confirmed"  # ads datasets refuse a confirmed label
        async with client_for(app) as ext:
            paired = await ext.post("/v1/ingest/pair", json={"code": code, "platform": "shopee"})
            auth = {"Authorization": f"Bearer {paired.json()['token']}"}
            refused = await ext.post(
                "/v1/ingest/shopee/ads_campaign_daily", json=body, headers=auth
            )
    finally:
        set_ingest_rate_gate(None)
    assert refused.status_code == 422
    (event,) = (
        (
            await session.execute(
                select(OpsAuditLog).where(
                    OpsAuditLog.shop_id == shop_id,
                    OpsAuditLog.action == ingest_status.ACTION_INGEST_REFUSED,
                )
            )
        )
        .scalars()
        .all()
    )
    assert event.after["dataset"] == "ads_campaign_daily"
    assert event.after["source_version"] == "0.3.38"
    assert event.after["code"] == "ads_order_type_confirmed"
    assert "SECRET-BUYER-NAME" not in str(event.after) and "987654" not in str(event.after)


# -- A2-5 -------------------------------------------------------------------------------

REPORT = {
    "platform": "shopee",
    "kind": "run",
    "trigger": "daily",
    "result": "finished",
    "day": "2026-11-14",
    "occurred_at": "2026-11-14T03:00:00Z",
    "outcomes": {
        "orders": "done:order_lines=posted",
        "traffic": "blocked:login",
        "req_orders": "14",
        "req_traffic": "3",
        "stopped_item_traffic": "budget",
        "market_result": "ok:5_keywords",
    },
    "source_version": "0.3.38",
}


async def _tick_rows(session, shop_id) -> list[OpsAuditLog]:
    return list(
        (
            await session.execute(
                select(OpsAuditLog).where(
                    OpsAuditLog.shop_id == shop_id, OpsAuditLog.action == "system_connector_tick"
                )
            )
        ).scalars()
    )


async def test_a2_5_requests_stops_and_market_result_are_stored_apart_from_readers(
    session, monkeypatch
):
    monkeypatch.setenv("CONNECTOR_MIN_VERSION", "0.0.0")
    set_ingest_rate_gate(InMemoryRateGate())
    try:
        user, shop = await _shopee_tenant(session)
        app, code = await _paired_client(session, shop, user)
        async with client_for(app) as ext:
            paired = await ext.post("/v1/ingest/pair", json={"code": code, "platform": "shopee"})
            auth = {"Authorization": f"Bearer {paired.json()['token']}"}
            sent = await ext.post("/v1/ingest/connector-ticks", json=REPORT, headers=auth)
        assert sent.status_code == 202, sent.text
    finally:
        set_ingest_rate_gate(None)
    (row,) = await _tick_rows(session, shop.id)
    assert row.after["outcomes"] == {
        "orders": "done:order_lines=posted",
        "traffic": "blocked:login",
    }
    assert row.after["readers"] == {
        "orders": {"status": "ok", "reason": None},
        "traffic": {"status": "blocked", "reason": "login"},
    }
    assert row.after["requests"] == {"orders": 14, "traffic": 3}
    assert row.after["stopped"] == {"item_traffic": "budget"}
    assert row.after["market"] == "ok:5_keywords"
    state = await session.get(ShopeeConnectorState, shop.id)
    assert state is not None
    assert [b["readers"] for b in state.reader_blocks] == [["traffic"]]


async def test_a2_5_a_report_without_them_stores_none_of_the_new_fields(session, monkeypatch):
    monkeypatch.setenv("CONNECTOR_MIN_VERSION", "0.0.0")
    set_ingest_rate_gate(InMemoryRateGate())
    try:
        user, shop = await _shopee_tenant(session)
        app, code = await _paired_client(session, shop, user)
        plain = {**REPORT, "outcomes": {"orders": "done:order_lines=posted"}}
        async with client_for(app) as ext:
            paired = await ext.post("/v1/ingest/pair", json={"code": code, "platform": "shopee"})
            auth = {"Authorization": f"Bearer {paired.json()['token']}"}
            await ext.post("/v1/ingest/connector-ticks", json=plain, headers=auth)
    finally:
        set_ingest_rate_gate(None)
    (row,) = await _tick_rows(session, shop.id)
    assert not {"requests", "stopped", "market"} & set(row.after)


def test_a2_5_the_split_ignores_bad_values_and_keeps_every_reader():
    readers, extras = connector_state.split_run_report(
        {
            "orders": "done",
            "req_orders": "many",  # not a count: dropped
            "req_ads": "7",
            "stopped_traffic": "x" * 500,
            "market_result": "",
        }
    )
    assert readers == {"orders": "done"}
    assert extras["requests"] == {"ads": 7}
    assert len(extras["stopped"]["traffic"]) <= 160
    assert "market" not in extras


def test_a2_5_problems_skip_the_report_extras_in_older_stored_rows():
    row = OpsAuditLog(
        action="system_connector_tick",
        after={
            "kind": "run",
            "occurred_at": "2026-11-14T03:00:00Z",
            "outcomes": {"orders": "error:x", "req_orders": "9", "market_result": "ok"},
        },
    )
    assert [p["reader"] for p in reader_problems.problems_of([row])] == ["orders"]
