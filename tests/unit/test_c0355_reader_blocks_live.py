"""Connector 0.3.55 (GAP-connector-run-invisible-until-done): a per-page wall event
(``POST /v1/ingest/connector-events``) joins the computer's reader blocks while the run that met it
is still going, the audit-log row stays, and a page that timed out before its wall still counts as
blocked. SQLite, synthetic shop and token."""

from __future__ import annotations

import pytest
from sqlalchemy import select

from juli_backend.models.ingest import IngestToken
from juli_backend.models.ops import OpsAuditLog
from juli_backend.models.shopee_connector import ShopeeConnectorState, ShopeeConnectorTokenState
from juli_backend.services.ingest.rate_limit import InMemoryRateGate, set_ingest_rate_gate
from juli_backend.services.shopee_recommendations import connector_state as cs
from tests.support.api import client_for
from tests.unit.test_ingest_connector_ticks import _token_headers
from tests.unit.test_ingest_gateway import _paired_client, _shopee_tenant


@pytest.fixture(autouse=True)
def no_minimum_version(monkeypatch):
    monkeypatch.setenv("CONNECTOR_MIN_VERSION", "0.0.0")


@pytest.fixture(autouse=True)
def generous_gate():
    set_ingest_rate_gate(InMemoryRateGate())
    yield
    set_ingest_rate_gate(None)


def _event(reader="shop_totals", status="password_recheck", code="reader_only:password_modal"):
    return {
        "platform": "shopee",
        "reader": reader,
        "page": "/datacenter/dashboard",
        "status": status,
        "code": code,
        "occurred_at": "2026-12-27T00:55:00Z",
        "source_version": "0.3.55",
    }


def test_the_event_stands_for_a_blocked_page_only_when_it_is_a_page_wall():
    assert cs.block_outcomes_of_event("shop_totals", "password_recheck", "reader_only:x") == {
        "shop_totals": "blocked:password_recheck"
    }
    assert cs.block_outcomes_of_event("orders", "no_permission", "reader_only") == {
        "orders": "blocked:no_permission"
    }
    # a rate limit halts every reader and is not a per-page block; a stop without the page code too
    assert cs.block_outcomes_of_event("orders", "rate_limit", "reader_only") == {}
    assert cs.block_outcomes_of_event("orders", "captcha", "http_429") == {}
    assert cs.block_outcomes_of_event("orders", "captcha", None) == {}


def test_a_page_that_timed_out_then_met_the_wall_is_still_a_blocked_page():
    # the 2026-12-27 report: "timeout|blocked:password_recheck" was not read as a block
    assert cs.reader_blocks_of({"shop_totals": "timeout|blocked:password_recheck"}) == [
        {"section": "phan_tich_ban_hang", "reason": "password_recheck", "readers": ["shop_totals"]}
    ]
    assert cs.reader_blocks_of({"shop_totals": "timeout"}) == []
    assert cs.reader_blocks_of({"shop_totals": "blocked:login_x"}) == []


async def test_a_wall_event_joins_the_computers_reader_blocks_and_keeps_the_audit_row(session):
    user, shop = await _shopee_tenant(session)
    app, code = await _paired_client(session, shop, user)
    async with client_for(app) as ext:
        auth = await _token_headers(ext, code)
        sent = await ext.post("/v1/ingest/connector-events", json=_event(), headers=auth)
        # a rate limit stop is audit-only
        halted = await ext.post(
            "/v1/ingest/connector-events",
            json=_event("orders", "rate_limit", "http_429"),
            headers=auth,
        )
    assert sent.status_code == 202, sent.text
    assert halted.status_code == 202, halted.text
    audit = (
        (
            await session.execute(
                select(OpsAuditLog).where(
                    OpsAuditLog.shop_id == shop.id, OpsAuditLog.action == "system_connector_stop"
                )
            )
        )
        .scalars()
        .all()
    )
    assert sorted(row.after["status"] for row in audit) == ["password_recheck", "rate_limit"]
    want = [
        {"section": "phan_tich_ban_hang", "reason": "password_recheck", "readers": ["shop_totals"]}
    ]
    token_id = (
        await session.execute(select(IngestToken.id).where(IngestToken.shop_id == shop.id))
    ).scalar_one()
    mine = await session.get(ShopeeConnectorTokenState, token_id)
    assert mine is not None and mine.reader_blocks == want
    state = await session.get(ShopeeConnectorState, shop.id)
    assert state is not None and state.reader_blocks == want


async def test_a_later_wall_event_merges_with_the_blocks_already_there(session):
    user, shop = await _shopee_tenant(session)
    app, code = await _paired_client(session, shop, user)
    async with client_for(app) as ext:
        auth = await _token_headers(ext, code)
        for event in (_event(), _event("traffic", "password_recheck"), _event("orders", "login")):
            assert (
                await ext.post("/v1/ingest/connector-events", json=event, headers=auth)
            ).status_code == 202
    state = await session.get(ShopeeConnectorState, shop.id)
    assert state is not None
    assert state.reader_blocks == [
        {
            "section": "phan_tich_ban_hang",
            "reason": "password_recheck",
            "readers": ["shop_totals", "traffic"],
        },
        {"section": "seller_centre", "reason": "login", "readers": ["orders"]},
    ]
