"""R0-sync-outcome-visible (ETL-R0 close): a manual "Đồng bộ" that read nothing reaches Ops.

The Connector (next version after 0.3.44) sends a ``skip`` tick for every such press, with the
outcome as ``result`` (``run_running``, ``backfill_busy``, ``skip_reads``, ``budget_spent_today`` …)
and ``outcomes.manual`` = ``queued`` | ``not_run``. The route already takes that body; this pins it:
each press lands in the Ops audit log (``system_connector_tick``), so Ops sees why without the
seller's computer. Synthetic values only.
"""

from __future__ import annotations

import pytest
from sqlalchemy import select

from juli_backend.models.ops import OpsAuditLog
from juli_backend.services.ingest.rate_limit import InMemoryRateGate, set_ingest_rate_gate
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


def _press(result: str, manual: str, trigger: str = "manual") -> dict:
    return {
        "platform": "shopee",
        "kind": "skip",
        "trigger": trigger,
        "result": result,
        "day": "2026-12-16",
        "occurred_at": "2026-12-16T14:00:00Z",
        "outcomes": {"manual": manual},
        "source_version": "0.3.45",
    }


async def test_every_manual_press_that_read_nothing_is_kept_for_ops(session):
    user, shop = await _shopee_tenant(session)
    app, code = await _paired_client(session, shop, user)
    presses = [
        _press("run_running", "queued"),
        _press("backfill_busy", "queued"),
        _press("skip_reads", "not_run"),
        _press("budget_spent_today", "not_run", trigger="retry"),
    ]
    async with client_for(app) as ext:
        auth = await _token_headers(ext, code)
        for body in presses:
            answer = await ext.post("/v1/ingest/connector-ticks", json=body, headers=auth)
            assert answer.status_code == 202, answer.text
    rows = (
        (
            await session.execute(
                select(OpsAuditLog).where(
                    OpsAuditLog.shop_id == shop.id,
                    OpsAuditLog.action == "system_connector_tick",
                )
            )
        )
        .scalars()
        .all()
    )
    kept = sorted((r.after["result"], r.after["outcomes"]["manual"]) for r in rows)
    assert kept == [
        ("backfill_busy", "queued"),
        ("budget_spent_today", "not_run"),
        ("run_running", "queued"),
        ("skip_reads", "not_run"),
    ]
