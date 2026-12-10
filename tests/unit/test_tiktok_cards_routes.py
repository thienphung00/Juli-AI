"""TikTok card lifecycle over HTTP (batch 9, D418 L6): the Duyệt payload with its plan and
state fields, the stored lifecycle list, the run detail fields and the 409 shape for a move a
closed card may not make. SQLite + the real app; synthetic data only, no TikTok call."""

from __future__ import annotations

import json
import uuid
from datetime import UTC, date, datetime, timedelta
from unittest.mock import MagicMock, patch

import pytest

from juli_backend.models.models import ActionCard
from juli_backend.services.shop_proposals import lifecycle
from juli_backend.services.tiktok_cards import store
from tests.support.lever_flows import api_client, card_payload, seed_run, seed_shop

STATE_FIELDS = {"state", "state_label", "state_since", "closed_at", "closed_reason", "can_replan"}


@pytest.fixture
def enqueue():
    task = MagicMock()
    task.delay.return_value = MagicMock(id="task-1")
    with patch("juli_backend.workers.tasks.agent_workflow.run_agent_workflow", task):
        yield task


@pytest.fixture
def resume(monkeypatch):
    from juli_backend.api.routes import demo_run_flows

    calls: list[uuid.UUID] = []
    monkeypatch.setattr(demo_run_flows, "_enqueue_resume_lever_flow", lambda rid: calls.append(rid))
    return calls


async def _active_card(session, shop, product, lever="description") -> ActionCard:
    card = ActionCard(
        id=uuid.uuid4(),
        shop_id=shop.id,
        workflow_key="optimize_product_2",
        subject_type="product",
        subject_id=str(product.id),
        priority=1,
        severity="high",
        title="Synthetic card",
        recommendation_payload=card_payload(lever=lever),
        status="active",
        computed_at=datetime.now(UTC).replace(tzinfo=None),
    )
    session.add(card)
    await session.commit()
    return card


def _vn_today() -> date:
    return lifecycle.vn_day(datetime.now(UTC).replace(tzinfo=None))


async def test_approve_today_returns_the_plan_and_state_and_enqueues(engine, session, enqueue):
    shop, product = await seed_shop(session, "a")
    card = await _active_card(session, shop, product)
    async with api_client(engine, shop) as client:
        resp = await client.post(f"/v1/demo/decisions/{card.id}/approve")
    assert resp.status_code == 202, resp.text
    data = resp.json()["data"]
    assert STATE_FIELDS <= set(data)
    today = _vn_today()
    assert data["planned_start"] == today.isoformat()
    assert data["planned_end"] == (today + timedelta(days=7)).isoformat()
    assert (data["write_method"], data["state"], data["can_replan"]) == ("api", "executing", False)
    assert data["celery_task_id"] == "task-1"
    enqueue.delay.assert_called_once()


async def test_approve_a_later_start_is_scheduled_and_not_enqueued(engine, session, enqueue):
    shop, product = await seed_shop(session, "b")
    card = await _active_card(session, shop, product)
    start = _vn_today() + timedelta(days=3)
    async with api_client(engine, shop) as client:
        resp = await client.post(
            f"/v1/demo/decisions/{card.id}/approve", json={"planned_start": start.isoformat()}
        )
        listed = await client.get("/v1/demo/decisions/lifecycle")
    assert resp.status_code == 202, resp.text
    data = resp.json()["data"]
    assert (data["state"], data["planned_start"], data["celery_task_id"]) == (
        "scheduled",
        start.isoformat(),
        "",
    )
    enqueue.delay.assert_not_called()
    assert listed.status_code == 200, listed.text
    items = listed.json()["data"]
    assert [i["action_card_id"] for i in items] == [str(card.id)]
    assert items[0]["state"] == "scheduled" and items[0]["run_ids"]


async def test_approve_a_past_start_is_refused_with_code_and_message(engine, session, enqueue):
    shop, product = await seed_shop(session, "c")
    card = await _active_card(session, shop, product)
    past = _vn_today() - timedelta(days=1)
    async with api_client(engine, shop) as client:
        resp = await client.post(
            f"/v1/demo/decisions/{card.id}/approve", json={"planned_start": past.isoformat()}
        )
    assert resp.status_code == 422
    assert resp.json()["detail"]["code"] == "planned_start_in_past"
    enqueue.delay.assert_not_called()


async def test_applied_on_a_closed_card_is_409_lifecycle_illegal_transition(
    engine, session, resume
):
    shop, product = await seed_shop(session, "d")
    run = await seed_run(
        session,
        shop,
        product,
        lever="flash_sale",
        flow_kind="promotion",
        status="waiting_external",
        external_wait_reason="seller_action",
        waiting_since=datetime(2026, 12, 1, 3, 0),
    )
    card = await session.get(ActionCard, run.action_card_id)
    now = datetime.now(UTC).replace(tzinfo=None)
    store.set_meta(card, lifecycle.mark_closed(store.meta_of(card), "khong_ket_luan", now))
    await session.commit()
    async with api_client(engine, shop) as client:
        detail = await client.get(f"/v1/demo/runs/{run.id}")
        applied = await client.post(f"/v1/demo/runs/{run.id}/applied")
    assert applied.status_code == 409, applied.text
    body = applied.json()["detail"]
    assert body["code"] == "lifecycle_illegal_transition" and body["message"]
    assert resume == []
    assert detail.status_code == 200
    assert STATE_FIELDS <= set(detail.json()["data"])


async def test_the_lifecycle_list_is_per_shop(engine, session, enqueue):
    shop_a, product_a = await seed_shop(session, "e")
    shop_b, product_b = await seed_shop(session, "f")
    card = await _active_card(session, shop_a, product_a)
    async with api_client(engine, shop_a) as client:
        await client.post(f"/v1/demo/decisions/{card.id}/approve")
    async with api_client(engine, shop_b) as client:
        other = await client.get("/v1/demo/decisions/lifecycle")
    assert other.status_code == 200
    assert other.json()["data"] == []
    await session.refresh(card)
    assert json.loads(card.metadata_json)["lifecycle"]["fields"]["state"] == "executing"


async def test_f7_a_legacy_card_with_no_stored_fields_is_listed_with_no_state(
    engine, session, enqueue
):
    """D420 F7: an approved card from before batch 9 (a run, no lifecycle block) is listed."""
    from juli_backend.services.shop_proposals.lifecycle_sweep import NO_STATE

    shop, product = await seed_shop(session, "g")
    run = await seed_run(session, shop, product, lever="title")
    await session.commit()
    async with api_client(engine, shop) as client:
        listed = await client.get("/v1/demo/decisions/lifecycle")
    assert listed.status_code == 200, listed.text
    (item,) = listed.json()["data"]
    assert item["action_card_id"] == str(run.action_card_id)
    assert item["run_ids"] == [str(run.id)]
    assert {k: item[k] for k in NO_STATE} == NO_STATE
    assert item["outside_changes"] == []


async def test_f1_the_outside_change_is_in_the_lifecycle_and_run_payloads(engine, session, enqueue):
    shop, product = await seed_shop(session, "h")
    run = await seed_run(session, shop, product, lever="title")
    card = await session.get(ActionCard, run.action_card_id)
    outside = {
        "title": {"value": "Tiêu đề người bán", "at": "2026-12-11T02:00:00", "planned": None}
    }
    store.set_meta(card, {"lifecycle": {"outside_changes": outside}})
    await session.commit()
    from juli_backend.services import tiktok_cards

    await tiktok_cards.refresh_fields(session, shop.id, now=datetime.now(UTC).replace(tzinfo=None))
    await session.commit()
    row = {"field": "title", **outside["title"]}
    async with api_client(engine, shop) as client:
        listed = await client.get("/v1/demo/decisions/lifecycle")
        detail = await client.get(f"/v1/demo/runs/{run.id}")
    assert listed.json()["data"][0]["outside_changes"] == [row]
    assert detail.json()["data"]["outside_changes"] == [row]


# --------------------------------------------- G-SPEED: 0 per-row computation, counted (D420)


async def _seed_listed_cards(session, shop, product, n: int) -> None:
    """``n`` approved cards with runs: two in three carry stored fields and an outside change,
    the rest are legacy cards with no stored fields (both shapes the list returns)."""
    from tests.support.lever_flows import seed_run

    for i in range(n):
        run = await seed_run(session, shop, product, lever="title", subject_ref=f"ref-{i}")
        if i % 3:
            card = await session.get(ActionCard, run.action_card_id)
            fields = {"state": "scheduled", "state_label": "Đã lên lịch", "can_replan": True}
            outside = [{"field": "title", "value": "x", "at": "2026-12-10T03:00:00"}]
            store.set_meta(card, {"lifecycle": {"fields": fields, "outside_changes": outside}})
    await session.commit()


def _no_lifecycle_computation(monkeypatch) -> None:
    from juli_backend.services import tiktok_cards
    from juli_backend.services.tiktok_cards import facts, jobs

    def _boom(*_a, **_k):
        raise AssertionError("the lifecycle list computed a card's fields")

    for module, name in (
        (facts, "api_fields"),
        (facts, "state"),
        (store, "inputs_for"),
        (jobs, "fields_by_card"),
        (tiktok_cards, "fields_by_card"),
    ):
        monkeypatch.setattr(module, name, _boom)


async def _count_list_statements(engine, shop) -> tuple[int, int]:
    from sqlalchemy import event

    statements: list[str] = []

    def _count(conn, cursor, statement, *_rest):
        statements.append(statement)

    async with api_client(engine, shop) as client:
        event.listen(engine.sync_engine, "before_cursor_execute", _count)
        try:
            resp = await client.get("/v1/demo/decisions/lifecycle")
        finally:
            event.remove(engine.sync_engine, "before_cursor_execute", _count)
    assert resp.status_code == 200, resp.text
    return len(statements), len(resp.json()["data"])


async def test_the_lifecycle_list_runs_the_same_queries_for_3_and_30_cards(
    engine, session, monkeypatch
):
    shop_3, product_3 = await seed_shop(session, "q3")
    shop_30, product_30 = await seed_shop(session, "q30")
    await _seed_listed_cards(session, shop_3, product_3, 3)
    await _seed_listed_cards(session, shop_30, product_30, 30)
    _no_lifecycle_computation(monkeypatch)

    queries_3, rows_3 = await _count_list_statements(engine, shop_3)
    queries_30, rows_30 = await _count_list_statements(engine, shop_30)

    assert (rows_3, rows_30) == (3, 30)
    assert queries_3 == queries_30 > 0
