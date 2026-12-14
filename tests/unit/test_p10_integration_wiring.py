"""P10 integration: the Quyết định UI wired to the merged P10-A / P10-B backend.

Two halves:

- **Routes** -- "Không thực hiện" at the photo / Seller Center wait ends the run
  (the RunPhoto / RunManual artboards offer it before any consent exists), and
  runs carry ``decision_id`` so the UI joins a run to its card by id.
- **Python <-> TypeScript** -- the demo app's P10 wire types and the runs list mirror name
  exactly the fields and codes the FastAPI models send; the demo's vitest checks that against
  the parity JSON this backend emits.
"""

from __future__ import annotations

from datetime import UTC, datetime

import pytest
from sqlalchemy import select

from juli_backend.api.routes.demo_execution import DecisionRejectResponse
from juli_backend.api.routes.demo_run_changes import RunDeclineResponse
from juli_backend.models.decision_reasons import (
    DecisionReason,
)
from juli_backend.models.models import ActionCard, WorkflowRunEvent
from juli_backend.models.models import WorkflowRun as WorkflowRunRow
from juli_backend.services import lever_flows
from tests.support.lever_flows import api_client, seed_run, seed_shop

# --- "Không thực hiện" while Juli waits for the seller ------------------------------------


async def _waiting(session, label: str, *, lever: str, kind: str, awaiting: str):
    shop, product = await seed_shop(session, label)
    run = await seed_run(
        session,
        shop,
        product,
        lever=lever,
        flow_kind=kind,
        status="waiting_external",
        external_wait_reason=awaiting,
        waiting_since=datetime(2026, 10, 9, 3, 0, tzinfo=UTC),
    )
    await session.commit()
    return shop, product, run


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("lever", "kind", "awaiting", "reason_code"),
    [
        ("product_discount", "promotion", "seller_action", "changed_mind"),
        ("cover_image", "photo", "photo", "other"),
    ],
)
async def test_decline_at_the_seller_wait_ends_the_run_and_cools_the_lever(
    engine, session, lever, kind, awaiting, reason_code
):
    shop, product, run = await _waiting(session, "a", lever=lever, kind=kind, awaiting=awaiting)
    async with api_client(engine, shop) as client:
        resp = await client.post(
            f"/v1/demo/runs/{run.id}/decline", json={"reason_code": reason_code}
        )
        again = await client.post(
            f"/v1/demo/runs/{run.id}/decline", json={"reason_code": reason_code}
        )

    assert resp.status_code == 200, resp.text
    assert resp.json()["status"] == "declined" and resp.json()["cooldown_until"]
    row = await session.get(WorkflowRunRow, run.id, populate_existing=True)
    assert (row.status, row.stop_reason) == ("cancelled", "cancelled_by_seller")
    assert row.completed_at is not None
    assert lever_flows.awaiting_of(row) is None
    events = (
        (
            await session.execute(
                select(WorkflowRunEvent).where(WorkflowRunEvent.workflow_run_id == run.id)
            )
        )
        .scalars()
        .all()
    )
    assert [(e.event_type, e.payload) for e in events] == [
        ("workflow.failed", {"status": "cancelled", "stop_reason": "cancelled_by_seller"})
    ]
    (reason,) = (await session.execute(select(DecisionReason))).scalars().all()
    assert (reason.action, reason.reason_code, reason.lever_code) == (
        "decline",
        reason_code,
        lever,
    )
    assert (reason.workflow_run_id, reason.product_id) == (run.id, product.id)
    card = await session.get(ActionCard, row.action_card_id, populate_existing=True)
    assert card.status == "dismissed"
    # Nothing waits any more: the second "Không thực hiện" is refused, not re-recorded.
    assert again.status_code in (404, 409)
    assert len((await session.execute(select(DecisionReason))).scalars().all()) == 1


@pytest.mark.asyncio
async def test_decline_at_the_seller_wait_is_tenant_scoped(engine, session):
    _shop_a, _product, run_a = await _waiting(
        session, "a", lever="flash_sale", kind="promotion", awaiting="seller_action"
    )
    shop_b, _ = await seed_shop(session, "b")
    await session.commit()
    async with api_client(engine, shop_b) as client:
        resp = await client.post(
            f"/v1/demo/runs/{run_a.id}/decline", json={"reason_code": "changed_mind"}
        )
    assert resp.status_code == 404
    fresh = await session.get(WorkflowRunRow, run_a.id, populate_existing=True)
    assert fresh.status == "waiting_external"
    assert (await session.execute(select(DecisionReason))).scalars().all() == []


@pytest.mark.asyncio
async def test_end_wait_refuses_a_run_that_already_resumed(session):
    shop, product = await seed_shop(session)
    run = await seed_run(
        session,
        shop,
        product,
        lever="cover_image",
        flow_kind="photo",
        status="running",
        external_wait_reason="photo",
    )
    with pytest.raises(lever_flows.NotAwaitingSeller):
        await lever_flows.end_wait_by_seller(session, run)
    assert run.status == "running"


# --- runs carry their card -----------------------------------------------------------------


@pytest.mark.asyncio
async def test_runs_list_and_detail_carry_the_decision_id(engine, session):
    shop, _product, run = await _waiting(
        session, "a", lever="cover_image", kind="photo", awaiting="photo"
    )
    async with api_client(engine, shop) as client:
        listed = await client.get("/v1/demo/runs")
        detail = await client.get(f"/v1/demo/runs/{run.id}")

    (item,) = listed.json()["data"]
    assert item["decision_id"] == str(run.action_card_id)
    assert item["awaiting"] == "photo"
    data = detail.json()["data"]
    assert data["decision_id"] == str(run.action_card_id)
    assert data["lever"] == {"code": "cover_image", "kind": "photo"}


# --- Python <-> TypeScript ------------------------------------------------------------------
#
# The wire-type parity moved to the demo's vitest (`p10-wire-parity.test.ts`), which reads the
# field and code sets the producer `scripts/contracts/producers/parity_p10_wire.py` emits.


def test_reason_responses_carry_status_and_cooldown():
    expected = {"status", "cooldown_until"}
    assert set(DecisionRejectResponse.model_fields) == expected
    assert set(RunDeclineResponse.model_fields) == expected
