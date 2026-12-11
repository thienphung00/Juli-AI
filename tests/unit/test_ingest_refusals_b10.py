"""Batch 10 TD-11: every refusal of an authenticated ingest post is kept in the audit log.

Before, only the gateway's own refusals (``IngestRejected``) reached ``record_refusal``; a post the
route refused before the gateway (wrong platform, unknown dataset, unreadable or invalid body,
shop mismatch) lived only in the sender's browser. Not kept: an unauthenticated post (no shop to
file it under), an unknown platform (not a Juli route) and an oversized body. Unknown dataset
names share one budget per shop, so random names cannot flood the log."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

import pytest
from sqlalchemy import select

from juli_backend.models.ops import OpsAuditLog
from juli_backend.services import ingest as svc
from juli_backend.services.ingest import status as ingest_status
from juli_backend.services.ingest.rate_limit import InMemoryRateGate, set_ingest_rate_gate
from tests.support.api import client_for
from tests.unit.test_ingest_gateway import _body, _paired_client, _shopee_tenant, _source_row


@pytest.fixture(autouse=True)
def _any_connector_version(monkeypatch):
    """The version gate answers 426 before any route check: open it, as test_c14a does."""
    monkeypatch.setenv("CONNECTOR_MIN_VERSION", "0.0.0")


async def _kept(session, shop_id) -> list[OpsAuditLog]:
    return list(
        (
            await session.execute(
                select(OpsAuditLog)
                .where(
                    OpsAuditLog.shop_id == shop_id,
                    OpsAuditLog.action == ingest_status.ACTION_INGEST_REFUSED,
                )
                .execution_options(populate_existing=True)
            )
        )
        .scalars()
        .all()
    )


def _valid_body(**over: Any) -> dict[str, Any]:
    body = _body([_source_row("psd_label_product_card", date="2026-10-01")])
    body["period"] = {"start": "2026-10-01", "end": "2026-10-01", "granularity": "day"}
    body["captured_at"] = datetime.now(UTC).isoformat()
    body.update(over)
    return body


async def _post(
    session,
    path: str,
    *,
    pair: dict[str, Any] | None = None,
    times: int = 1,
    auth: bool = True,
    **request: Any,
) -> tuple[Any, list[Any]]:
    """Pair a Shopee shop's Connector, then post ``times`` times; (shop id, answers)."""
    set_ingest_rate_gate(InMemoryRateGate())
    try:
        user, shop = await _shopee_tenant(session)
        shop_id = shop.id
        app, code = await _paired_client(session, shop, user)
        async with client_for(app) as ext:
            paired = await ext.post("/v1/ingest/pair", json={"code": code, **(pair or {})})
            headers = {"Authorization": f"Bearer {paired.json()['token']}"} if auth else {}
            answers = [await ext.post(path, headers=headers, **request) for _ in range(times)]
    finally:
        set_ingest_rate_gate(None)
    return shop_id, answers


async def test_a_wrong_platform_is_kept(session):
    shop_id, [answer] = await _post(session, "/v1/ingest/tiktok/orders", json=_valid_body())

    assert answer.json()["detail"]["code"] == "platform_not_allowed"
    [row] = await _kept(session, shop_id)
    assert row.after["code"] == "platform_not_allowed"
    assert (row.after["platform"], row.after["dataset"]) == ("tiktok", "orders")
    assert row.after["source"] is None and row.after["token_id"] is not None


async def test_an_unknown_dataset_is_kept_under_one_budget_and_cut_to_64_characters(session):
    name = "x" * 100
    shop_id, answers = await _post(
        session, f"/v1/ingest/shopee/{name}", json=_valid_body(), times=12
    )

    assert {a.json()["detail"]["code"] for a in answers} == {"unknown_dataset"}
    rows = await _kept(session, shop_id)
    assert len(rows) == 10  # the shared budget, as for one known dataset
    assert {r.after["dataset"] for r in rows} == {"x" * 64}


async def test_unknown_dataset_names_cannot_open_a_fresh_budget_each(session):
    set_ingest_rate_gate(InMemoryRateGate())
    try:
        user, shop = await _shopee_tenant(session)
        shop_id = shop.id
        app, code = await _paired_client(session, shop, user)
        async with client_for(app) as ext:
            token = (await ext.post("/v1/ingest/pair", json={"code": code})).json()["token"]
            for i in range(15):
                await ext.post(
                    f"/v1/ingest/shopee/made_up_{i}",
                    json=_valid_body(),
                    headers={"Authorization": f"Bearer {token}"},
                )
    finally:
        set_ingest_rate_gate(None)

    assert len(await _kept(session, shop_id)) == 10


async def test_an_unreadable_body_is_kept(session):
    shop_id, [answer] = await _post(
        session,
        "/v1/ingest/shopee/traffic_overview",
        content=b"{not json",
        times=1,
    )

    assert answer.json()["detail"]["code"] == "invalid_json"
    [row] = await _kept(session, shop_id)
    assert (row.after["code"], row.after["dataset"]) == ("invalid_json", "traffic_overview")


async def test_an_invalid_body_is_kept(session):
    shop_id, [answer] = await _post(
        session, "/v1/ingest/shopee/traffic_overview", json={"rows": "not a list"}
    )

    assert answer.status_code == 422
    assert answer.json()["detail"]["code"] == "invalid_body"
    [row] = await _kept(session, shop_id)
    assert row.after["code"] == "invalid_body" and row.after["source"] is None


async def test_a_shop_mismatch_is_kept_with_its_sender(session):
    shop_id, [answer] = await _post(
        session,
        "/v1/ingest/shopee/traffic_overview",
        pair={"platform_shop_id": "5550001"},
        json=_valid_body(platform_shop_id="5550002"),
    )

    assert answer.json()["detail"]["code"] == "shop_mismatch"
    [row] = await _kept(session, shop_id)
    assert row.after["code"] == "shop_mismatch"
    assert row.after["source"] == _valid_body()["source"]


async def test_an_unauthenticated_post_and_an_oversized_body_are_not_kept(session):
    shop_id, [anonymous] = await _post(
        session, "/v1/ingest/shopee/traffic_overview", json=_valid_body(), auth=False
    )
    assert anonymous.status_code == 401

    big = b"[" + b"0," * (svc.MAX_BODY_BYTES // 2) + b"0]"
    other_shop, [too_big] = await _post(session, "/v1/ingest/shopee/traffic_overview", content=big)
    assert too_big.json()["detail"]["code"] == "body_too_large"

    assert await _kept(session, shop_id) == []
    assert await _kept(session, other_shop) == []


async def test_an_unknown_platform_is_not_kept(session):
    shop_id, [answer] = await _post(session, "/v1/ingest/lazada/orders", json=_valid_body())

    assert answer.json()["detail"]["code"] == "unknown_platform"
    assert await _kept(session, shop_id) == []
