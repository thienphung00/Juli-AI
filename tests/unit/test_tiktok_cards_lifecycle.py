"""TikTok card lifecycle (batch 9, D418 / D419 / Q111): ``services/tiktok_cards``.

L1 the pure facts reader per state; L2 Duyệt with and without a planned start; L3 the start-time
job, read-back, 3 tries and idempotency (fakes only, no TikTok call); L4 promotion cards; L5 the
daily step at the VN-day boundary; Q111 early execution; L10 / L11 seller changes found on TikTok;
L12 stored fields read without computation. SQLite ``session`` fixture; synthetic data only.
"""

from __future__ import annotations

import json
import time
import uuid
from datetime import date, datetime, timedelta
from decimal import Decimal

import pytest
from sqlalchemy import event, select, text

from juli_backend.models.lever_flows import RunLeverFlow, RunMeasurementFinal
from juli_backend.models.models import ActionCard, Product, Shop, ToolExecution, User
from juli_backend.models.models import WorkflowRun as WorkflowRunRow
from juli_backend.services import tiktok_cards
from juli_backend.services.agent import approval as approval_module
from juli_backend.services.shop_proposals import ProposalError, lifecycle
from juli_backend.services.tiktok_cards import jobs, store
from juli_backend.services.tiktok_cards.facts import CardInputs, api_fields, state

# 10:00 VN on 10/12/2026 (VN = UTC+7; stored timestamps are naive UTC)
APPROVED_AT = datetime(2026, 12, 10, 3, 0)
DAY = date(2026, 12, 10)


class FakeReadBack:
    """``jobs.ReadBack`` double: a fixed answer, every call recorded (no TikTok read)."""

    def __init__(self, landed: bool) -> None:
        self.answer = landed
        self.calls: list[uuid.UUID] = []

    async def landed(self, session, shop_id, execution) -> bool:
        self.calls.append(execution.id)
        return self.answer


# ------------------------------------------------------------------------------- fixtures


@pytest.fixture(autouse=True)
async def _partial_active_run_index(session):
    """Postgres holds a product only while a run is active (``postgresql_where``); SQLite builds
    the index without that predicate, so a retry run of a finished one would collide here only."""
    await session.execute(text("DROP INDEX IF EXISTS uq_workflow_runs_active_shop_product"))


@pytest.fixture
async def shop(session, user_id):
    user = User(id=user_id, phone=f"+8490{uuid.uuid4().int % 10_000_000:07d}")
    s = Shop(id=uuid.uuid4(), user_id=user_id, shop_name="Lifecycle test shop")
    session.add_all([user, s])
    await session.flush()
    return s


@pytest.fixture
async def product(session, shop):
    p = Product(
        id=uuid.uuid4(),
        shop_id=shop.id,
        tiktok_product_id="tt-life-1",
        name="Synthetic product",
        status="active",
        revenue=Decimal("10.00"),
        update_time=APPROVED_AT,
    )
    session.add(p)
    await session.flush()
    return p


async def _other_product(session, shop, n: int) -> Product:
    p = Product(
        id=uuid.uuid4(),
        shop_id=shop.id,
        tiktok_product_id=f"tt-life-bench-{n}",
        name="Synthetic product",
        status="active",
        revenue=Decimal("10.00"),
        update_time=APPROVED_AT,
    )
    session.add(p)
    await session.flush()
    return p


def _payload(lever: str | None) -> str:
    return json.dumps({"diagnosis": {"lever": {"code": lever}}} if lever else {})


async def _card(session, shop, product, *, lever: str | None = None) -> ActionCard:
    card = ActionCard(
        id=uuid.uuid4(),
        shop_id=shop.id,
        workflow_key="optimize_product_2",
        subject_type="product",
        subject_id=str(product.id),
        priority=1,
        severity="high",
        title="Synthetic card",
        description="Synthetic reason.",
        recommendation_payload=_payload(lever),
        status="active",
        computed_at=APPROVED_AT,
    )
    session.add(card)
    await session.flush()
    return card


async def _approve(session, shop, card, planned_start: date | None = None, at=APPROVED_AT):
    return await approval_module.approve_action_card(
        session,
        shop_id=shop.id,
        action_card_id=card.id,
        approved_by_user_id=shop.user_id,
        now=lambda: at,
        planned_start=planned_start,
    )


async def _approved(session, shop, product, *, lever=None, planned_start=None):
    card = await _card(session, shop, product, lever=lever)
    result = await _approve(session, shop, card, planned_start)
    return card, await session.get(WorkflowRunRow, result.run_id)


def _life(card: ActionCard) -> dict:
    return json.loads(card.metadata_json or "{}").get("lifecycle", {})


async def _write(session, shop, run, *, status: str, at: datetime, title: str = "Tiêu đề mới"):
    row = ToolExecution(
        shop_id=shop.id,
        approval_id=f"appr-{uuid.uuid4()}",
        tool_name="update_product_listing",
        payload_json=json.dumps({"product_id": "tt-life-1", "title": title}),
        status=status,
        workflow_run_id=run.id,
        created_at=at,
        updated_at=at,
    )
    session.add(row)
    await session.flush()
    return row


async def _end_run(session, run, status: str = "failed") -> None:
    run.status = status
    run.completed_at = APPROVED_AT
    await session.flush()


# ------------------------------------------------------------------------------- L1 facts


class TestFactsReader:
    def _inputs(self, **kw) -> CardInputs:
        meta = {"lifecycle": {"planned_start": "2026-12-12", "planned_end": "2026-12-19"}}
        meta["lifecycle"].update(kw.pop("life", {}))
        return CardInputs(method=kw.pop("method", "api"), meta=meta, approved_at=APPROVED_AT, **kw)

    def test_before_the_start_reads_scheduled(self):
        assert state(self._inputs(), DAY).state == "scheduled"

    def test_on_the_start_reads_approved(self):
        assert state(self._inputs(), date(2026, 12, 12)).state == "approved"

    def test_a_running_write_reads_executing_and_a_spent_one_failed(self):
        life = {"api_state": "executing", "api_state_since": "2026-12-12T01:00:00"}
        assert state(self._inputs(life=life), date(2026, 12, 12)).state == "executing"
        life = {"api_state": "failed", "api_state_since": "2026-12-12T02:30:00"}
        got = state(self._inputs(life=life), date(2026, 12, 12))
        assert (got.state, got.since) == ("failed", date(2026, 12, 12))

    def test_written_reads_live_on_day_0_then_measuring(self):
        inputs = self._inputs(written_at=datetime(2026, 12, 12, 2, 0))
        assert state(inputs, date(2026, 12, 12)).state == "live"
        got = state(inputs, date(2026, 12, 14))
        assert (got.state, got.since) == ("measuring", date(2026, 12, 13))

    def test_measured_reads_measured_at_the_measure_end(self):
        inputs = self._inputs(written_at=datetime(2026, 12, 12, 2, 0), measured=True)
        got = state(inputs, date(2026, 12, 30))
        assert (got.state, got.since) == ("measured", date(2026, 12, 26))

    def test_overdue_and_closed(self):
        got = state(self._inputs(life={"overdue_since": "2026-12-20"}), date(2026, 12, 21))
        assert (got.state, got.can_replan) == ("overdue", True)
        life = {"closed_at": "2026-12-27T01:00:00", "closed_reason": "khong_ket_luan"}
        fields = api_fields(self._inputs(life=life), date(2026, 12, 28))
        assert fields["state"] == "closed"
        assert fields["closed_at"] == "2026-12-27T01:00:00Z"
        assert fields["closed_reason"] == "khong_ket_luan"
        assert fields["state_label"] == lifecycle.STATE_LABELS["closed"]

    def test_a_promotion_seen_live_reads_live_from_its_begin_date(self):
        inputs = self._inputs(method="verify", promotion_day0=date(2026, 12, 13))
        assert state(inputs, date(2026, 12, 12)).state == "executed"
        assert state(inputs, date(2026, 12, 13)).state == "live"

    def test_q111_an_execution_before_the_start_reads_executed_from_its_real_date(self):
        inputs = self._inputs(life={"executed_at": "2026-12-10T05:00:00"})
        fields = api_fields(inputs, DAY)
        assert fields["state"] == "live"
        assert fields["state_since"] == "2026-12-10"

    def test_api_fields_carry_the_plan_as_iso_dates(self):
        fields = api_fields(self._inputs(), DAY)
        assert fields["planned_start"] == "2026-12-12"
        assert fields["planned_end"] == "2026-12-19"
        assert set(fields) >= {
            "state",
            "state_label",
            "state_since",
            "closed_at",
            "closed_reason",
            "can_replan",
        }


# --------------------------------------------------------------------------------- L2 Duyệt


class TestApprove:
    async def test_no_start_means_today_and_runs_now(self, session, shop, product):
        card, run = await _approved(session, shop, product)
        life = _life(card)
        assert (life["planned_start"], life["planned_end"]) == ("2026-12-10", "2026-12-17")
        assert life["write_method"] == "api"
        assert life["api_state"] == "executing"
        assert run.status == "queued"
        assert tiktok_cards.starts_now(run.status)

    async def test_a_later_start_parks_the_run(self, session, shop, product):
        card, run = await _approved(session, shop, product, planned_start=date(2026, 12, 12))
        assert _life(card)["planned_end"] == "2026-12-19"
        assert "api_state" not in _life(card)
        assert (run.status, run.external_wait_reason) == ("waiting_external", "scheduled_start")
        assert not tiktok_cards.starts_now(run.status)

    async def test_a_start_before_today_is_refused(self, session, shop, product):
        card = await _card(session, shop, product)
        with pytest.raises(ProposalError) as excinfo:
            await _approve(session, shop, card, date(2026, 12, 9))
        assert (excinfo.value.code, excinfo.value.status) == ("planned_start_in_past", 422)

    async def test_a_promotion_card_is_verify_only_and_never_parked(self, session, shop, product):
        card, run = await _approved(
            session, shop, product, lever="flash_sale", planned_start=date(2026, 12, 12)
        )
        assert _life(card)["write_method"] == "verify"
        assert run.status == "queued"
        assert "api_state" not in _life(card)


# ------------------------------------------------------------------------ L3 start-time job


class TestStartTimeJob:
    async def test_the_parked_run_starts_at_the_vn_start_once(self, session, shop, product):
        card, run = await _approved(session, shop, product, planned_start=date(2026, 12, 12))
        read_back = FakeReadBack(False)
        # 23:59 VN on 11/12: not yet
        early = await jobs.tick(
            session, shop.id, now=datetime(2026, 12, 11, 16, 59), read_back=read_back
        )
        assert early.enqueue == []
        assert run.status == "waiting_external"
        # 00:00 VN on 12/12
        moment = datetime(2026, 12, 11, 17, 0)
        result = await jobs.tick(session, shop.id, now=moment, read_back=read_back)
        assert result.enqueue == [run.id]
        assert (run.status, run.started_at) == ("queued", moment)
        assert _life(card)["api_state"] == "executing"
        again = await jobs.tick(session, shop.id, now=moment, read_back=read_back)
        assert again.enqueue == []

    async def test_a_landed_failure_is_executed_without_a_retry(self, session, shop, product):
        card, run = await _approved(session, shop, product)
        failed_at = datetime(2026, 12, 10, 3, 5)
        await _write(session, shop, run, status="failed", at=failed_at)
        await _end_run(session, run)
        read_back = FakeReadBack(True)
        result = await jobs.tick(
            session, shop.id, now=datetime(2026, 12, 10, 3, 10), read_back=read_back
        )
        assert result.executed == 1 and result.enqueue == []
        assert _life(card)["executed_at"] == failed_at.isoformat()
        fields = (await tiktok_cards.stored_fields(session, shop.id))[card.id]
        assert fields["state"] == "live"
        await jobs.tick(session, shop.id, now=datetime(2026, 12, 10, 4, 0), read_back=read_back)
        assert len(read_back.calls) == 1

    async def test_three_tries_30_minutes_apart_then_failed(self, session, shop, product):
        card, run = await _approved(session, shop, product)
        read_back = FakeReadBack(False)
        moment = datetime(2026, 12, 10, 3, 5)
        for attempt in (1, 2, 3):
            await _write(session, shop, run, status="failed", at=moment)
            await _end_run(session, run)
            await jobs.tick(
                session, shop.id, now=moment + timedelta(minutes=1), read_back=read_back
            )
            if attempt == 3:
                break
            assert _life(card)["next_retry_at"] == (moment + timedelta(minutes=30)).isoformat()
            # not before the 30 minutes
            early = await jobs.tick(
                session, shop.id, now=moment + timedelta(minutes=29), read_back=read_back
            )
            assert early.enqueue == []
            moment += timedelta(minutes=30)
            result = await jobs.tick(session, shop.id, now=moment, read_back=read_back)
            assert result.retried == 1 and len(result.enqueue) == 1
            run = await session.get(WorkflowRunRow, result.enqueue[0])
            assert run.action_card_id == card.id and run.status == "queued"
            assert _life(card)["attempts"] == attempt + 1
        assert _life(card)["api_state"] == "failed"
        runs = (
            await session.execute(
                select(WorkflowRunRow).where(WorkflowRunRow.action_card_id == card.id)
            )
        ).scalars()
        assert len(list(runs)) == 3
        later = await jobs.tick(
            session, shop.id, now=moment + timedelta(hours=2), read_back=read_back
        )
        assert later.enqueue == [] and len(read_back.calls) == 3
        fields = (await tiktok_cards.stored_fields(session, shop.id))[card.id]
        assert fields["state"] == "failed"

    async def test_a_run_ended_without_a_write_goes_back_to_approved(self, session, shop, product):
        card, run = await _approved(session, shop, product)
        await _end_run(session, run, "cancelled")
        await jobs.tick(
            session, shop.id, now=datetime(2026, 12, 10, 4, 0), read_back=FakeReadBack(False)
        )
        assert "api_state" not in _life(card)
        assert (await tiktok_cards.stored_fields(session, shop.id))[card.id]["state"] == "approved"


# ------------------------------------------------------------------- Q111 early execution


class TestEarlyExecution:
    async def test_found_before_the_start_is_executed_and_the_start_is_cancelled(
        self, session, shop, product
    ):
        card, run = await _approved(session, shop, product, planned_start=date(2026, 12, 14))
        found_at = datetime(2026, 12, 11, 2, 0)
        await tiktok_cards.mark_executed(
            session, shop.id, card.id, executed_at=found_at, now=datetime(2026, 12, 11, 3, 0)
        )
        assert run.status == "cancelled"
        fields = (await tiktok_cards.stored_fields(session, shop.id))[card.id]
        assert (fields["state"], fields["state_since"]) == ("live", "2026-12-11")
        # the start-time job never writes it
        result = await jobs.tick(
            session, shop.id, now=datetime(2026, 12, 13, 17, 0), read_back=FakeReadBack(False)
        )
        assert result.enqueue == []
        assert await tiktok_cards.executed_day(session, shop.id, run.id) == date(2026, 12, 11)

    async def test_a_closed_card_is_refused(self, session, shop, product):
        card, _ = await _approved(session, shop, product)
        store.set_meta(
            card, lifecycle.mark_closed(store.meta_of(card), "khong_ket_luan", APPROVED_AT)
        )
        with pytest.raises(ProposalError) as excinfo:
            await tiktok_cards.mark_executed(
                session, shop.id, card.id, executed_at=APPROVED_AT, now=APPROVED_AT
            )
        assert (excinfo.value.code, excinfo.value.status) == ("lifecycle_illegal_transition", 409)


# ------------------------------------------------------------------------- L4 promotions


class TestPromotionCards:
    async def test_never_executing_executed_when_seen_live(self, session, shop, product):
        card, run = await _approved(session, shop, product, lever="flash_sale")
        await _end_run(session, run, "failed")
        await jobs.tick(
            session, shop.id, now=datetime(2026, 12, 10, 5, 0), read_back=FakeReadBack(False)
        )
        assert (await tiktok_cards.stored_fields(session, shop.id))[card.id]["state"] == "approved"
        flow = (
            await session.execute(
                select(RunLeverFlow).where(RunLeverFlow.workflow_run_id == run.id)
            )
        ).scalar_one()
        flow.measurement_start = date(2026, 12, 11)
        await session.flush()
        await jobs.tick(
            session, shop.id, now=datetime(2026, 12, 11, 5, 0), read_back=FakeReadBack(False)
        )
        fields = (await tiktok_cards.stored_fields(session, shop.id))[card.id]
        assert (fields["state"], fields["state_since"]) == ("live", "2026-12-11")

    async def test_overdue_when_not_seen_by_the_planned_end(self, session, shop, product):
        card, _ = await _approved(session, shop, product, lever="flash_sale")
        # planned end 17/12; 18/12 VN
        await jobs.tick(
            session, shop.id, now=datetime(2026, 12, 18, 1, 0), read_back=FakeReadBack(False)
        )
        fields = (await tiktok_cards.stored_fields(session, shop.id))[card.id]
        assert (fields["state"], fields["can_replan"]) == ("overdue", True)


# ---------------------------------------------------------------------------- L5 daily step


class TestDailyStep:
    async def test_overdue_turns_at_the_vn_day_not_the_utc_day(self, session, shop, product):
        card, run = await _approved(session, shop, product)
        await _end_run(session, run, "cancelled")
        await jobs.tick(
            session, shop.id, now=datetime(2026, 12, 10, 4, 0), read_back=FakeReadBack(False)
        )
        # 23:59 VN on the planned end (17/12): not overdue
        counts = await jobs.sweep(session, shop.id, now=datetime(2026, 12, 17, 16, 59))
        assert counts.overdue == 0
        # 23:30 UTC on 17/12 = 06:30 VN on 18/12: overdue (the UTC day is still 17/12)
        counts = await jobs.sweep(session, shop.id, now=datetime(2026, 12, 17, 23, 30))
        assert counts.overdue == 1
        assert _life(card)["overdue_since"] == "2026-12-18"
        again = await jobs.sweep(session, shop.id, now=datetime(2026, 12, 17, 23, 45))
        assert again.overdue == 0

    async def test_khong_ket_luan_7_days_after_the_planned_end(self, session, shop, product):
        card, run = await _approved(session, shop, product)
        await _end_run(session, run, "cancelled")
        await jobs.tick(
            session, shop.id, now=datetime(2026, 12, 10, 4, 0), read_back=FakeReadBack(False)
        )
        await jobs.sweep(session, shop.id, now=datetime(2026, 12, 18, 1, 0))
        counts = await jobs.sweep(session, shop.id, now=datetime(2026, 12, 24, 1, 0))
        assert counts.closed_inconclusive == 0
        counts = await jobs.sweep(session, shop.id, now=datetime(2026, 12, 25, 1, 0))
        assert counts.closed_inconclusive == 1
        assert _life(card)["closed_reason"] == "khong_ket_luan"

    async def test_finished_14_days_after_the_measurement_end(self, session, shop, product):
        card, run = await _approved(session, shop, product)
        await _write(session, shop, run, status="succeeded", at=datetime(2026, 12, 10, 3, 5))
        await _end_run(session, run, "completed")
        session.add(RunMeasurementFinal(shop_id=shop.id, workflow_run_id=run.id, label="dat"))
        await session.flush()
        # day 0 = 10/12, measurement end 24/12, close on 07/01
        counts = await jobs.sweep(session, shop.id, now=datetime(2027, 1, 6, 1, 0))
        assert counts.closed_finished == 0
        counts = await jobs.sweep(session, shop.id, now=datetime(2027, 1, 7, 1, 0))
        assert counts.closed_finished == 1
        assert _life(card)["closed_reason"] == "finished"

    async def test_an_executing_card_is_never_marked_overdue(self, session, shop, product):
        card, _ = await _approved(session, shop, product)
        counts = await jobs.sweep(session, shop.id, now=datetime(2026, 12, 20, 1, 0))
        assert counts.overdue == 0
        assert "overdue_since" not in _life(card)


# ------------------------------------------------------------- L10 / L11 changes on TikTok


async def _snapshot(session, shop, title: str):
    from juli_backend.services.product_history.normalize import normalize_detail
    from juli_backend.services.product_history.store import _snapshot_row

    row = _snapshot_row(
        shop.id,
        normalize_detail({"id": "tt-life-1", "title": title, "description": "Mô tả"}),
        now=APPROVED_AT,
        source="webhook_15",
    )
    session.add(row)
    await session.flush()
    return row


async def _record(session, shop, **kw):
    from juli_backend.services.product_history.store import record_change

    base = dict(
        shop_id=shop.id,
        tiktok_product_id="tt-life-1",
        occurred_at=datetime(2026, 12, 11, 2, 0),
        detected_at=datetime(2026, 12, 11, 2, 5),
        source="webhook_15",
        juli_write=False,
        dedup_key=f"test:{uuid.uuid4()}",
    )
    base.update(kw)
    return await record_change(session, **base)


class TestSellerChangeOnTikTok:
    async def test_l10_a_matching_seller_title_change_executes_the_card(
        self, session, shop, product
    ):
        card, run = await _approved(session, shop, product, planned_start=date(2026, 12, 14))
        store.set_meta(card, {"lifecycle": {**_life(card), "target": {"title": "Áo thun mới"}}})
        snap = await _snapshot(session, shop, "Áo thun mới")
        await _record(
            session,
            shop,
            kind="content",
            fields=["title"],
            details={"snapshot_id": str(snap.id)},
            field_attribution={"title": "seller_change"},
        )
        assert _life(card)["executed_at"] == "2026-12-11T02:00:00"
        assert run.status == "cancelled"
        fields = (await tiktok_cards.stored_fields(session, shop.id))[card.id]
        assert (fields["state"], fields["state_since"]) == ("live", "2026-12-11")

    async def test_l10_matches_the_latest_drafted_write(self, session, shop, product):
        card, run = await _approved(session, shop, product)
        await _write(session, shop, run, status="failed", at=APPROVED_AT, title="Tiêu đề Juli")
        await _end_run(session, run)
        snap = await _snapshot(session, shop, "Tiêu đề Juli")
        await _record(
            session,
            shop,
            kind="content",
            fields=["title"],
            details={"snapshot_id": str(snap.id)},
            field_attribution={"title": "seller_change"},
        )
        assert "executed_at" in _life(card)

    async def test_l10_another_value_keeps_the_annotation_only(self, session, shop, product):
        card, run = await _approved(session, shop, product, planned_start=date(2026, 12, 14))
        store.set_meta(card, {"lifecycle": {**_life(card), "target": {"title": "Áo thun mới"}}})
        snap = await _snapshot(session, shop, "Một tiêu đề khác")
        row = await _record(
            session,
            shop,
            kind="content",
            fields=["title"],
            details={"snapshot_id": str(snap.id)},
            field_attribution={"title": "seller_change"},
        )
        assert row is not None
        assert "executed_at" not in _life(card)
        assert run.status == "waiting_external"

    async def test_l11_a_new_matching_promotion_executes_the_card(self, session, shop, product):
        from juli_backend.models.history import PromotionActivity

        card, run = await _approved(session, shop, product, lever="flash_sale")
        session.add(
            PromotionActivity(
                shop_id=shop.id,
                activity_id="act-1",
                activity_type="FLASHSALE",
                status="ONGOING",
                begin_time=datetime(2026, 12, 11, 17, 0),  # 00:00 VN 12/12
                first_seen_at=APPROVED_AT,
                refreshed_at=APPROVED_AT,
            )
        )
        await session.flush()
        kw = dict(
            kind="promotion",
            fields=["flash_sale", "start"],
            source="webhook_63",
            details={"activity_id": "act-1", "activity_type": "FLASHSALE", "status": "ONGOING"},
        )
        await _record(session, shop, **kw)
        flow = (
            await session.execute(
                select(RunLeverFlow).where(RunLeverFlow.workflow_run_id == run.id)
            )
        ).scalar_one()
        assert flow.measurement_start == date(2026, 12, 12)
        assert flow.found["begin_date"] == "2026-12-12"
        # the flow's begin date is day 0; the stored read already says executed
        fields = (await tiktok_cards.stored_fields(session, shop.id))[card.id]
        assert fields["state"] in ("executed", "live", "measuring")
        # the nightly snapshot reporting it again changes nothing (idempotent)
        before = card.metadata_json
        await _record(session, shop, **kw)
        assert card.metadata_json == before

    async def test_l11_another_promotion_type_does_not_match(self, session, shop, product):
        card, _ = await _approved(session, shop, product, lever="flash_sale")
        await _record(
            session,
            shop,
            kind="promotion",
            fields=["shipping_discount", "start"],
            source="webhook_63",
            details={"activity_id": "act-2", "activity_type": "SHIPPING_DISCOUNT"},
        )
        assert "executed_at" not in _life(card)


# ------------------------------------------------------------------- L12 stored, not computed


class TestStoredFields:
    async def test_the_list_reads_one_query_and_computes_nothing(
        self, session, engine, shop, product, monkeypatch
    ):
        for n in range(3):
            await _approved(
                session, shop, await _other_product(session, shop, n), lever="flash_sale"
            )
        await jobs.refresh_fields(session, shop.id, now=APPROVED_AT)

        def _no_compute(*args, **kwargs):
            raise AssertionError("the list endpoint computed a state")

        monkeypatch.setattr("juli_backend.services.tiktok_cards.facts.api_fields", _no_compute)
        statements: list[str] = []

        def _count(conn, cursor, statement, *args):
            statements.append(statement)

        event.listen(engine.sync_engine, "before_cursor_execute", _count)
        try:
            stored = await tiktok_cards.stored_fields(session, shop.id)
        finally:
            event.remove(engine.sync_engine, "before_cursor_execute", _count)
        assert len(stored) == 3
        assert len(statements) == 1

    async def test_benchmark_stored_read_vs_computing_per_request(self, session, shop, product):
        """Method note for the report: 30 cards, best of 3, SQLite in memory."""
        for n in range(30):
            other = await _other_product(session, shop, n)
            card = await _card(session, shop, other, lever="flash_sale")
            await _approve(session, shop, card)
            run = (
                await session.execute(
                    select(WorkflowRunRow).where(WorkflowRunRow.action_card_id == card.id)
                )
            ).scalar_one()
            await _end_run(session, run, "completed")
        await jobs.refresh_fields(session, shop.id, now=APPROVED_AT)

        async def _best(fn) -> float:
            best = float("inf")
            for _ in range(3):
                start = time.perf_counter()
                await fn()
                best = min(best, time.perf_counter() - start)
            return best

        computed = await _best(lambda: jobs.fields_by_card(session, shop.id, now=APPROVED_AT))
        stored = await _best(lambda: tiktok_cards.stored_fields(session, shop.id))
        print(f"tb6-L12 computed={computed * 1000:.1f}ms stored={stored * 1000:.1f}ms cards=30")
        assert stored < computed
