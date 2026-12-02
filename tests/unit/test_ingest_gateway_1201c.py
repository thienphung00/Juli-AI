"""batch-1201-c A2 (deploy 1, server only): the ingest gateway for Connector 0.3.37.

- R11: the promotion programme list in the 0.3.37 body (no order type, no numbers, one day) is
  accepted, file-imported numbers are not erased, and a programme posted every day stays one row
- C14a: the newest period of a dataset's status never moves backwards; a refused post can be
  kept as an audit event; the optional ``complete`` field is accepted (absent = complete)

Synthetic values only (SQLite).
"""

from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal
from typing import Any

import pytest
from pydantic import ValidationError
from sqlalchemy import select

from juli_backend.models.ingest import IngestDatasetStatus
from juli_backend.models.ops import OpsAuditLog
from juli_backend.models.platform_data import PlatformPromotion
from juli_backend.services import ingest as svc
from juli_backend.services.ingest import status as ingest_status
from juli_backend.services.ingest.rate_limit import InMemoryRateGate, set_ingest_rate_gate
from tests.support.api import client_for
from tests.unit.test_ingest_gateway import _paired_client, _shopee_tenant
from tests.unit.test_shopee_file_datasets import OCTOBER, _body, _ingest, _program, _rows, _shop

NOW = datetime(2026, 10, 30, 3, 0)  # naive UTC, as in test_shopee_file_datasets


def _connector_programme(day: str, **over: Any) -> dict[str, Any]:
    """The 0.3.37 programme snapshot row (``promotion-map.ts``): name, type, run, ordinal."""
    row: dict[str, Any] = {
        "program_name": "Giảm giá trực tiếp sản phẩm",
        "promo_type": "Chương Trình Khuyến Mãi",
        "starts_at": "2026-06-15T10:30:00",
        "ordinal": 0,
        "ends_at": "2026-12-12T09:30:00",
    }
    row.update(over)
    return row


def _connector_body(day: str, rows: list[dict[str, Any]], **over: Any) -> dict[str, Any]:
    """``ingestBody`` of ``core/ingest/client.ts`` for the promotions post of 0.3.37."""
    body = {
        "source": "extension",
        "source_version": "0.3.37",
        "captured_at": f"{day}T01:00:00+00:00",
        "period": {"start": day, "end": day, "granularity": "period"},
        "order_type": None,
        "rows": rows,
    }
    body.update(over)
    return body


async def test_r11_the_0_3_37_programme_post_is_accepted_and_stays_one_row_a_programme(session):
    shop = await _shop(session)
    # the file import's results for October (confirmed, with numbers)
    await _ingest(session, shop, "promotions", _body([_program()], period=OCTOBER))
    for day in ("2026-10-27", "2026-10-28", "2026-10-29"):
        result = await _ingest(
            session, shop, "promotions", _connector_body(day, [_connector_programme(day)])
        )
        assert result.rows == 1
    stored = await _rows(session, PlatformPromotion, shop)
    by_type = {p.order_type: p for p in stored}
    assert sorted(by_type) == ["confirmed", "none"]  # one snapshot row, not one per day
    filed = by_type["confirmed"]
    assert filed.gmv == Decimal("900000") and filed.orders == 6  # file numbers kept
    assert (filed.period_start, filed.period_end) == (date(2026, 10, 1), date(2026, 10, 28))
    snap = by_type["none"]
    assert snap.gmv is None and snap.source == "extension"
    assert (snap.period_start, snap.period_end) == (date(2026, 6, 15), date(2026, 6, 15))


async def test_r11_a_programme_post_with_numbers_still_needs_an_order_type(session):
    shop = await _shop(session)
    body = _connector_body("2026-10-28", [_connector_programme("2026-10-28", sales=1000)])
    with pytest.raises(svc.IngestRejected) as refused:
        await _ingest(session, shop, "promotions", body)
    assert refused.value.code == "order_type_required"


async def test_r11_the_snapshot_follows_the_newest_end_time(session):
    shop = await _shop(session)
    await _ingest(
        session, shop, "promotions", _connector_body("2026-10-27", [_connector_programme("x")])
    )
    later = _connector_programme("x", ends_at="2026-12-31T23:00:00")
    await _ingest(session, shop, "promotions", _connector_body("2026-10-28", [later]))
    (snap,) = await _rows(session, PlatformPromotion, shop)
    assert snap.ends_at == datetime(2026, 12, 31, 23, 0)


async def _status(session, shop, dataset: str) -> IngestDatasetStatus:
    return (
        await session.execute(
            select(IngestDatasetStatus)
            .where(IngestDatasetStatus.shop_id == shop.id, IngestDatasetStatus.dataset == dataset)
            .execution_options(populate_existing=True)
        )
    ).scalar_one()


def _ads_day(day: str, captured: str) -> dict[str, Any]:
    return {
        "source": "extension",
        "source_version": "0.3.37",
        "captured_at": captured,
        "period": {"start": day, "end": day, "granularity": "day"},
        "order_type": "placed",
        "rows": [],
    }


async def test_c14a_a_history_day_read_later_never_moves_the_newest_period_back(session):
    shop = await _shop(session)
    await _ingest(
        session, shop, "ads_campaign_daily", _ads_day("2026-10-28", "2026-10-29T01:00:00Z")
    )
    # the 90-day history reads an old day AFTER yesterday's read (newer capture, older period)
    await _ingest(
        session, shop, "ads_campaign_daily", _ads_day("2026-10-02", "2026-10-29T02:00:00Z")
    )
    row = await _status(session, shop, "ads_campaign_daily")
    assert (row.last_period_start, row.last_period_end) == (date(2026, 10, 28), date(2026, 10, 28))
    await _ingest(
        session, shop, "ads_campaign_daily", _ads_day("2026-10-29", "2026-10-30T01:00:00Z")
    )
    row = await _status(session, shop, "ads_campaign_daily")
    assert row.last_period_end == date(2026, 10, 29)  # a newer period still moves it forward


@pytest.mark.parametrize("complete", [True, False, None])
async def test_c14a_the_complete_field_is_optional_and_absent_means_complete(session, complete):
    shop = await _shop(session)
    body = _ads_day("2026-10-28", "2026-10-29T01:00:00Z")
    if complete is not None:
        body["complete"] = complete
    parsed = svc.IngestBody.model_validate(body)
    assert parsed.is_complete is (complete is not False)
    assert (await _ingest(session, shop, "ads_campaign_daily", body)).rows == 0


def test_c14a_the_complete_field_must_be_a_boolean():
    body = _ads_day("2026-10-28", "2026-10-29T01:00:00Z")
    body["complete"] = "half"
    with pytest.raises(ValidationError) as refused:
        svc.IngestBody.model_validate(body)
    assert [e["loc"] for e in refused.value.errors()] == [("complete",)]


async def test_c14a_a_refused_post_is_kept_as_an_audit_event(session):
    shop = await _shop(session)
    await ingest_status.record_refusal(
        session,
        shop_id=shop.id,
        platform="shopee",
        dataset="promotions",
        code="order_type_required",
        source="extension",
        source_version="0.3.37",
        token_id=None,
        now=NOW,
    )
    await session.commit()
    (row,) = (
        (
            await session.execute(
                select(OpsAuditLog).where(OpsAuditLog.action == ingest_status.ACTION_INGEST_REFUSED)
            )
        )
        .scalars()
        .all()
    )
    assert row.shop_id == shop.id
    assert row.after == {
        "platform": "shopee",
        "dataset": "promotions",
        "code": "order_type_required",
        "source": "extension",
        "source_version": "0.3.37",
        "token_id": None,
    }


async def test_c14a_a_refused_post_through_the_route_is_audited_a_few_times_an_hour(
    session, monkeypatch
):
    monkeypatch.setenv("CONNECTOR_MIN_VERSION", "0.0.0")
    set_ingest_rate_gate(InMemoryRateGate())
    try:
        user, shop = await _shopee_tenant(session)
        shop_id = shop.id
        app, code = await _paired_client(session, shop, user)
        body = _connector_body("2026-10-28", [_connector_programme("2026-10-28", sales=1000)])
        async with client_for(app) as ext:
            paired = await ext.post("/v1/ingest/pair", json={"code": code, "platform": "shopee"})
            auth = {"Authorization": f"Bearer {paired.json()['token']}"}
            answers = [
                await ext.post("/v1/ingest/shopee/promotions", json=body, headers=auth)
                for _ in range(12)
            ]
    finally:
        set_ingest_rate_gate(None)
    assert [a.json()["detail"]["code"] for a in answers] == ["order_type_required"] * 12
    kept = (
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
    assert len(kept) == 10
    assert kept[0].after["dataset"] == "promotions"
    assert kept[0].after["source_version"] == "0.3.37"
