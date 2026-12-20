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
from juli_backend.services.tiktok_cards import facts as facts_module
from juli_backend.services.tiktok_cards import jobs, store
from juli_backend.services.tiktok_cards.facts import CardInputs, api_fields, state

# 10:00 VN on 10/12/2026 (VN = UTC+7; stored timestamps are naive UTC)
APPROVED_AT = datetime(2026, 12, 10, 3, 0)
DAY = date(2026, 12, 10)


class FakeReadBack:
    """``jobs.ReadBack`` double (no TikTok read): ``True`` = landed, ``False`` = not landed, or
    a verdict string; a list answers call by call (its last answer repeats). Calls recorded."""

    def __init__(self, landed) -> None:
        self.answers = list(landed) if isinstance(landed, list) else [landed]
        self.calls: list[uuid.UUID] = []

    async def verdict(self, session, shop_id, execution) -> str:
        self.calls.append(execution.id)
        answer = self.answers[min(len(self.calls), len(self.answers)) - 1]
        if answer is True:
            return tiktok_cards.LANDED
        if answer is False:
            return tiktok_cards.NOT_LANDED
        return answer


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


async def _write(
    session,
    shop,
    run,
    *,
    status: str,
    at: datetime,
    title: str = "Tiêu đề mới",
    tool: str = "update_product_listing",
):
    row = ToolExecution(
        shop_id=shop.id,
        approval_id=f"appr-{uuid.uuid4()}",
        tool_name=tool,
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
            "executed_at",
        }
        assert fields["executed_at"] is None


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
        # F5: a fresh read-back before each of the 2 retries, plus one after each failure
        assert later.enqueue == [] and len(read_back.calls) == 5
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


class TestCreationWrites:
    """B10-tiktok-executed-at-backfill: a card whose run creates a product or a discount on
    TikTok is executed at the creation, and a failed creation is never retried."""

    @pytest.mark.parametrize("tool", ["create_product", "create_product_discount"])
    async def test_a_succeeded_creation_executes_the_card_at_its_time(
        self, session, shop, product, tool
    ):
        card, run = await _approved(session, shop, product)
        written = datetime(2026, 12, 10, 3, 0)
        await _write(session, shop, run, status="succeeded", at=written, tool=tool)
        card_in = (await store.inputs_for(session, shop.id, [card]))[card.id]
        assert card_in.written_at == written
        facts = facts_module.card_facts(card_in, date(2026, 12, 10))
        assert (facts.status, facts.executed_at) == ("executed", written)

    async def test_the_tick_stores_executed_at_for_a_legacy_written_card(
        self, session, shop, product
    ):
        """A card written long ago with no stored execution date gets one on the next tick."""
        card, run = await _approved(session, shop, product)
        written = datetime(2026, 8, 28, 3, 0)
        await _write(session, shop, run, status="succeeded", at=written)
        await jobs.refresh_fields(session, shop.id, now=datetime(2026, 12, 11, 1, 0))
        stored = (await tiktok_cards.stored_fields(session, shop.id))[card.id]
        assert stored["executed_at"] == "2026-08-28T03:00:00Z"

    @pytest.mark.parametrize("tool", ["create_product", "create_product_discount"])
    async def test_a_failed_creation_is_not_a_retryable_write(self, session, shop, product, tool):
        _, run = await _approved(session, shop, product)
        await _write(
            session, shop, run, status="failed", at=datetime(2026, 12, 10, 3, 0), tool=tool
        )
        assert await store.writes_by_run(session, shop.id, [run.id], store.STATUS_FAILED) == {}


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

    async def test_q123_measuring_without_a_final_closes_14_days_after_the_measurement_end(
        self, session, shop, product
    ):
        card, run = await _approved(session, shop, product)
        await _write(session, shop, run, status="succeeded", at=datetime(2026, 12, 10, 3, 5))
        await _end_run(session, run, "completed")
        # day 0 = 10/12, measurement end 24/12, no final result: close on 07/01
        counts = await jobs.sweep(session, shop.id, now=datetime(2027, 1, 6, 1, 0))
        assert counts.closed_inconclusive == 0
        counts = await jobs.sweep(session, shop.id, now=datetime(2027, 1, 7, 1, 0))
        assert counts.closed_inconclusive == 1
        assert _life(card)["closed_reason"] == "khong_ket_luan"

    async def test_q123_a_100_day_old_measuring_card_closes_on_the_first_run(
        self, session, shop, product
    ):
        card, run = await _approved(session, shop, product)
        await _write(session, shop, run, status="succeeded", at=datetime(2026, 8, 28, 3, 5))
        await _end_run(session, run, "completed")
        counts = await jobs.sweep(session, shop.id, now=datetime(2026, 12, 6, 1, 0))
        assert counts.closed_inconclusive == 1
        assert _life(card)["closed_reason"] == "khong_ket_luan"
        # a final result that lands later is kept in the run's history; the card stays closed
        session.add(RunMeasurementFinal(shop_id=shop.id, workflow_run_id=run.id, label="dat"))
        await session.flush()
        again = await jobs.sweep(session, shop.id, now=datetime(2026, 12, 7, 1, 0))
        assert (again.closed_inconclusive, again.closed_finished) == (0, 0)
        assert _life(card)["closed_reason"] == "khong_ket_luan"

    async def test_an_executing_card_is_never_marked_overdue(self, session, shop, product):
        card, _ = await _approved(session, shop, product)
        counts = await jobs.sweep(session, shop.id, now=datetime(2026, 12, 20, 1, 0))
        assert counts.overdue == 0
        assert "overdue_since" not in _life(card)


class TestOverdueClose:
    """D524 F3 / D526 (t4-own-writes): an approved card that was never executed closes as
    ``overdue`` 14 days after its approval; an executed card keeps D221."""

    async def _idle_approved(self, session, shop, product):
        card, run = await _approved(session, shop, product)
        await _end_run(session, run, "cancelled")
        await jobs.tick(
            session, shop.id, now=APPROVED_AT + timedelta(hours=1), read_back=FakeReadBack(False)
        )
        return card, run

    async def test_approved_not_executed_closes_14_days_after_the_approval(
        self, session, shop, product
    ):
        card, _ = await self._idle_approved(session, shop, product)
        # approved 10/12 03:00 UTC: 13d 23h later it is still open, at 14d it closes
        counts = await jobs.sweep(
            session, shop.id, now=APPROVED_AT + timedelta(days=14, minutes=-1)
        )
        assert counts.closed_overdue == 0
        counts = await jobs.sweep(session, shop.id, now=APPROVED_AT + timedelta(days=14))
        assert counts.closed_overdue == 1
        assert _life(card)["closed_reason"] == lifecycle.CLOSED_OVERDUE == "overdue"
        fields = api_fields(
            (await store.inputs_for(session, shop.id, [card]))[card.id], date(2026, 12, 25)
        )
        assert (fields["state"], fields["closed_reason"]) == ("closed", "overdue")
        again = await jobs.sweep(session, shop.id, now=APPROVED_AT + timedelta(days=15))
        assert (again.closed_overdue, again.closed_inconclusive, again.closed_finished) == (0, 0, 0)

    async def test_the_tick_closes_it_without_a_manual_step(self, session, shop, product):
        card, _ = await self._idle_approved(session, shop, product)
        result = await jobs.tick(
            session,
            shop.id,
            now=APPROVED_AT + timedelta(days=14, hours=1),
            read_back=FakeReadBack(False),
        )
        assert result.closed_overdue == 1
        stored = (await tiktok_cards.stored_fields(session, shop.id))[card.id]
        assert (stored["state"], stored["closed_reason"]) == ("closed", "overdue")

    async def test_the_parked_run_of_the_closed_card_is_cancelled(self, session, shop, product):
        # a card planned to start in the future: its start is parked until then
        card, run = await _approved(session, shop, product, planned_start=date(2026, 12, 30))
        await jobs.tick(
            session, shop.id, now=APPROVED_AT + timedelta(hours=1), read_back=FakeReadBack(False)
        )
        # Q185: the 14 days count from the planned start (30/12 00:00 VN = 29/12 17:00 UTC)
        before = datetime(2027, 1, 12, 16, 59)
        assert (await jobs.sweep(session, shop.id, now=before)).closed_overdue == 0
        await jobs.sweep(session, shop.id, now=datetime(2027, 1, 12, 17, 0))
        assert _life(card)["closed_reason"] == "overdue"
        assert run.status == "cancelled"

    async def test_an_executed_card_is_not_closed_as_overdue(self, session, shop, product):
        card, run = await _approved(session, shop, product)
        await _write(session, shop, run, status="succeeded", at=datetime(2026, 12, 10, 3, 5))
        await _end_run(session, run, "completed")
        # 20 days after the approval: executed, measuring until 24/12; D221 closes it on 07/01
        counts = await jobs.sweep(session, shop.id, now=APPROVED_AT + timedelta(days=20))
        assert counts.closed_overdue == 0
        assert "closed_reason" not in _life(card)

    async def test_executed_cards_keep_d221_after_the_overdue_rule_exists(
        self, session, shop, product
    ):
        card, run = await _approved(session, shop, product)
        await _write(session, shop, run, status="succeeded", at=datetime(2026, 12, 10, 3, 5))
        await _end_run(session, run, "completed")
        session.add(RunMeasurementFinal(shop_id=shop.id, workflow_run_id=run.id, label="dat"))
        await session.flush()
        counts = await jobs.sweep(session, shop.id, now=datetime(2027, 1, 7, 1, 0))
        assert (counts.closed_finished, counts.closed_overdue) == (1, 0)
        assert _life(card)["closed_reason"] == "finished"

    async def test_an_executing_card_is_skipped_not_closed(self, session, shop, product):
        card, _ = await _approved(session, shop, product)
        jobs._life_patch(card, api_state="executing", api_state_since="2026-12-24T02:00:00")
        await session.flush()
        counts = await jobs.sweep(session, shop.id, now=APPROVED_AT + timedelta(days=14))
        assert counts.closed_overdue == 0
        assert "closed_at" not in _life(card)

    def test_the_state_machine_allows_the_close_reason_and_labels_it(self):
        assert "overdue" in lifecycle.CLOSED_REASONS
        for method in lifecycle.WRITE_METHODS:
            lifecycle.check_transition(method, "approved", "closed")
        meta = lifecycle.mark_closed({}, "overdue", APPROVED_AT)
        assert meta["lifecycle"]["closed_reason"] == "overdue"
        assert lifecycle.LABEL_OVERDUE == "Quá hạn"

    def test_overdue_close_due_with_no_planned_start_counts_from_the_approval(self):
        facts = lifecycle.CardFacts(status="approved", approved_at=APPROVED_AT)
        edge = APPROVED_AT + timedelta(days=14)
        assert lifecycle.overdue_close_due(facts, edge - timedelta(seconds=1)) is False
        assert lifecycle.overdue_close_due(facts, edge) is True
        executed = lifecycle.CardFacts(status="executed", approved_at=APPROVED_AT)
        assert lifecycle.overdue_close_due(executed, edge + timedelta(days=30)) is False
        no_approval = lifecycle.CardFacts(status="approved")
        assert lifecycle.overdue_close_due(no_approval, edge + timedelta(days=30)) is False
        closed = lifecycle.CardFacts(status="approved", approved_at=APPROVED_AT, closed_at=edge)
        assert lifecycle.overdue_close_due(closed, edge + timedelta(days=1)) is False

    def test_q185_a_far_planned_start_counts_the_14_days_from_the_start(self):
        # approved 1/12, planned start 20/12: open on 16/12 (the old rule closed it then)
        approved = datetime(2026, 12, 1, 3, 0)
        facts = lifecycle.CardFacts(
            status="approved", approved_at=approved, planned_start=date(2026, 12, 20)
        )
        assert lifecycle.overdue_close_due(facts, datetime(2026, 12, 16, 3, 0)) is False
        assert lifecycle.overdue_close_due(facts, datetime(2027, 1, 2, 16, 59, 59)) is False
        # 20/12 00:00 VN + 14 days = 3/1 00:00 VN = 2/1 17:00 UTC
        assert lifecycle.overdue_close_due(facts, datetime(2027, 1, 2, 17, 0)) is True
        assert lifecycle.overdue_close_due(facts, datetime(2027, 1, 3, 3, 0)) is True

    def test_q185_a_planned_start_before_the_approval_counts_from_the_approval(self):
        facts = lifecycle.CardFacts(
            status="approved", approved_at=APPROVED_AT, planned_start=date(2026, 12, 1)
        )
        edge = APPROVED_AT + timedelta(days=14)
        assert lifecycle.overdue_close_due(facts, edge - timedelta(seconds=1)) is False
        assert lifecycle.overdue_close_due(facts, edge) is True

    def test_q185_the_default_plan_start_on_the_approval_day_counts_from_the_approval(self):
        # facts carry planned_start = the approval VN day for a card with no stored plan
        facts = lifecycle.CardFacts(status="approved", approved_at=APPROVED_AT, planned_start=DAY)
        edge = APPROVED_AT + timedelta(days=14)
        assert lifecycle.overdue_close_due(facts, edge - timedelta(seconds=1)) is False
        assert lifecycle.overdue_close_due(facts, edge) is True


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


# =============================================================================== Follow-up
# D420 (owner 2026-12-10): F1 detect-don't-block, F2 read-back fields, F3 undecidable reads,
# F4 row lock + queued cancel, F5 read-back before each retry, F6 hook never raises, F7 legacy
# cards listed, F8 content cards wait for their start.


async def _snapshot_of(session, shop, **raw):
    from juli_backend.services.product_history.normalize import normalize_detail
    from juli_backend.services.product_history.store import _snapshot_row

    body = {"id": "tt-life-1", "title": "Tiêu đề cũ", "description": "Mô tả", **raw}
    row = _snapshot_row(shop.id, normalize_detail(body), now=APPROVED_AT, source="webhook_15")
    session.add(row)
    await session.flush()
    return row


async def _seller_change(session, shop, snap, field: str, kind: str = "content"):
    return await _record(
        session,
        shop,
        kind=kind,
        fields=[field],
        details={"snapshot_id": str(snap.id)},
        field_attribution={field: "seller_change"},
    )


class TestF1DetectDontBlock:
    async def test_a_seller_change_on_a_parked_card_is_stored_and_the_write_still_runs(
        self, session, shop, product
    ):
        card, run = await _approved(
            session, shop, product, lever="title", planned_start=date(2026, 12, 14)
        )
        snap = await _snapshot_of(session, shop, title="Tiêu đề người bán")
        await _seller_change(session, shop, snap, "title")
        life = _life(card)
        assert life["outside_changes"] == {
            "title": {"value": "Tiêu đề người bán", "at": "2026-12-11T02:00:00", "planned": None}
        }
        # nothing cancelled, completed or held
        assert "executed_at" not in life
        assert (run.status, run.external_wait_reason) == ("waiting_external", "scheduled_start")
        fields = (await tiktok_cards.stored_fields(session, shop.id))[card.id]
        assert fields["state"] == "scheduled"
        assert fields["outside_changes"] == [
            {
                "field": "title",
                "value": "Tiêu đề người bán",
                "at": "2026-12-11T02:00:00",
                "planned": None,
            }
        ]
        # the start write still runs at the VN start
        result = await jobs.tick(
            session, shop.id, now=datetime(2026, 12, 13, 17, 0), read_back=FakeReadBack(False)
        )
        assert result.enqueue == [run.id]

    async def test_juli_planned_value_is_kept_beside_the_seller_value(self, session, shop, product):
        card, _ = await _approved(
            session, shop, product, lever="title", planned_start=date(2026, 12, 14)
        )
        store.set_meta(card, {"lifecycle": {**_life(card), "target": {"title": "Áo thun mới"}}})
        snap = await _snapshot_of(session, shop, title="Tiêu đề người bán")
        await _seller_change(session, shop, snap, "title")
        assert _life(card)["outside_changes"]["title"]["planned"] == "Áo thun mới"
        assert "executed_at" not in _life(card)

    async def test_a_field_the_card_does_not_change_is_not_stored(self, session, shop, product):
        card, _ = await _approved(
            session, shop, product, lever="title", planned_start=date(2026, 12, 14)
        )
        snap = await _snapshot_of(session, shop, description="Mô tả người bán")
        await _seller_change(session, shop, snap, "description")
        assert "outside_changes" not in _life(card)

    async def test_a_price_change_stores_the_per_sku_prices(self, session, shop, product):
        card, _ = await _approved(session, shop, product, planned_start=date(2026, 12, 14))
        store.set_meta(
            card,
            {"lifecycle": {**_life(card), "target": {"price": [{"sku_id": "s1", "amount": "99"}]}}},
        )
        skus = [{"id": "s1", "price": {"tax_exclusive_price": "120000.00"}}]
        snap = await _snapshot_of(session, shop, skus=skus)
        await _seller_change(session, shop, snap, "price", kind="price")
        stored = _life(card)["outside_changes"]["price"]
        assert stored["value"] == "120000" and stored["planned"] == "99"


class TestF2ReadBackFields:
    DETAIL = {
        "id": "tt-life-1",
        "title": "Tiêu đề Juli",
        "description": "Mô tả Juli",
        "main_images": [{"uri": "tos/new-cover"}, {"uri": "tos/old-2"}],
        "skus": [
            {"id": "s1", "price": {"tax_exclusive_price": "129000.00", "amount": "1"}},
            {"id": "s2", "price": {"tax_exclusive_price": "99000"}},
        ],
    }

    def _verdict(self, payload, detail=None):
        from juli_backend.services.tiktok_cards.readback import verdict_of

        return verdict_of(self.DETAIL if detail is None else detail, payload)

    def test_title_and_description(self):
        base = {"product_id": "tt-life-1"}
        assert self._verdict({**base, "title": "Tiêu đề Juli"}) == "landed"
        assert self._verdict({**base, "description": "Mô tả khác"}) == "not_landed"

    def test_per_sku_price_is_tiktok_tax_exclusive_price(self):
        base = {"product_id": "tt-life-1"}
        landed = [{"sku_ref": "s1", "amount": "129000", "currency": "VND"}]
        assert self._verdict({**base, "price_update": landed}) == "landed"
        moved = [{"sku_ref": "s1", "amount": "129000"}, {"sku_ref": "s2", "amount": "89000"}]
        assert self._verdict({**base, "price_update": moved}) == "not_landed"
        unknown = [{"sku_ref": "S9", "amount": "129000"}]
        assert self._verdict({**base, "price_update": unknown}) == "undecidable"

    # The agent's ledger row exactly as ToolExecutor._build_request_payload writes it: the run's
    # opaque sku_ref token, never a TikTok id (TikTok gets {"skus": [{"id", "price"}]}).
    @staticmethod
    def _ledger_row(sku_ref: str, amount: str) -> dict:
        return {
            "product_id": "tt-life-1",
            "price_update": [{"sku_ref": sku_ref, "amount": amount, "currency": "VND"}],
        }

    def test_a_ledger_price_row_on_a_one_sku_product_resolves_to_that_sku(self):
        one = {**self.DETAIL, "skus": [{"id": "s7", "price": {"tax_exclusive_price": "50000"}}]}
        assert self._verdict(self._ledger_row("S1", "50000"), one) == "landed"
        assert self._verdict(self._ledger_row("S1", "45000"), one) == "not_landed"

    def test_a_price_row_resolves_by_seller_sku(self):
        skus = [
            {"id": "s1", "seller_sku": "SYN-A", "price": {"tax_exclusive_price": "10000"}},
            {"id": "s2", "seller_sku": "SYN-B", "price": {"tax_exclusive_price": "20000"}},
        ]
        detail = {**self.DETAIL, "skus": skus}
        assert self._verdict(self._ledger_row("SYN-B", "20000"), detail) == "landed"
        assert self._verdict(self._ledger_row("SYN-A", "20000"), detail) == "not_landed"

    def test_the_tiktok_request_body_shape_resolves_by_sku_id(self):
        body = {"skus": [{"id": "s2", "price": {"amount": "99000", "currency": "VND"}}]}
        payload = {"product_id": "tt-life-1", "price_update": body}
        assert self._verdict(payload) == "landed"

    def test_an_opaque_ref_on_a_many_sku_product_is_undecidable(self):
        assert self._verdict(self._ledger_row("S1", "129000")) == "undecidable"

    def test_the_runs_sku_ref_map_resolves_an_opaque_ref(self):
        from juli_backend.services.tiktok_cards.readback import verdict_of

        refs = {"S1": "s1", "S2": "s2"}
        assert verdict_of(self.DETAIL, self._ledger_row("S2", "99000"), sku_refs=refs) == "landed"
        moved = verdict_of(self.DETAIL, self._ledger_row("S2", "89000"), sku_refs=refs)
        assert moved == "not_landed"
        # closed map: a ref it does not hold resolves no SKU on a many-SKU product
        unknown = verdict_of(self.DETAIL, self._ledger_row("S9", "99000"), sku_refs=refs)
        assert unknown == "undecidable"

    async def test_the_read_back_takes_the_map_from_the_runs_product_read(
        self, session, shop, product, monkeypatch
    ):
        from juli_backend.services.agent import composition
        from juli_backend.services.tiktok_cards.readback import TikTokReadBack

        async def _resources(*a, **k):
            return object()

        monkeypatch.setattr(composition, "build_read_resources", _resources)
        monkeypatch.setattr(composition, "read_listing_detail", lambda *a, **k: self.DETAIL)
        run = WorkflowRunRow(
            id=uuid.uuid4(),
            shop_id=shop.id,
            product_id=product.id,
            # the run's own product read, kept across the CONFIRM pause (#1389)
            state={"product_detail": self.DETAIL},
            status="failed",
            prompt_version="v1",
            prompt_sha256="0" * 64,
        )
        session.add(run)
        await session.flush()
        execution = ToolExecution(
            shop_id=shop.id,
            approval_id="a",
            tool_name="update_product_price",
            workflow_run_id=run.id,
            payload_json=json.dumps(self._ledger_row("S2", "99000")),
            status="failed",
        )
        assert await TikTokReadBack().verdict(session, shop.id, execution) == "landed"
        execution.payload_json = json.dumps(self._ledger_row("S2", "89000"))
        assert await TikTokReadBack().verdict(session, shop.id, execution) == "not_landed"
        run.state = {}
        await session.flush()
        assert await TikTokReadBack().verdict(session, shop.id, execution) == "undecidable"

    def test_the_cover_is_the_uri_juli_upload_returned(self):
        base = {"product_id": "tt-life-1"}
        assert self._verdict({**base, "image_uri": "tos/new-cover"}) == "landed"
        assert self._verdict({**base, "image_uri": "tos/other"}) == "not_landed"
        no_images = {**self.DETAIL, "main_images": []}
        assert self._verdict({**base, "image_uri": "tos/new-cover"}, no_images) == "undecidable"

    def test_a_write_with_no_comparable_field_or_no_body_is_undecidable(self):
        assert self._verdict({"product_id": "tt-life-1"}) == "undecidable"
        from juli_backend.services.tiktok_cards.readback import verdict_of

        assert verdict_of(None, {"product_id": "tt-life-1", "title": "x"}) == "undecidable"

    async def test_a_read_error_or_no_credential_is_undecidable(self, session, shop, monkeypatch):
        from juli_backend.services.agent import composition
        from juli_backend.services.tiktok_cards.readback import TikTokReadBack

        def _no_credential(*a, **k):
            raise RuntimeError("no credential")

        monkeypatch.setattr(composition, "build_read_resources", _no_credential)
        execution = ToolExecution(
            shop_id=shop.id,
            approval_id="a",
            tool_name="update_product_listing",
            payload_json=json.dumps({"product_id": "tt-life-1", "title": "x"}),
            status="failed",
        )
        assert await TikTokReadBack().verdict(session, shop.id, execution) == "undecidable"
        execution.payload_json = "not json"
        assert await TikTokReadBack().verdict(session, shop.id, execution) == "undecidable"


class TestF3Undecidable:
    async def test_never_rewrites_rereads_each_tick_then_failed_unconfirmed(
        self, session, shop, product, caplog
    ):
        card, run = await _approved(session, shop, product)
        failed_at = datetime(2026, 12, 10, 3, 5)
        await _write(session, shop, run, status="failed", at=failed_at)
        await _end_run(session, run)
        read_back = FakeReadBack("undecidable")
        moment = failed_at + timedelta(minutes=1)
        first = await jobs.tick(session, shop.id, now=moment, read_back=read_back)
        assert first.enqueue == [] and "next_retry_at" not in _life(card)
        assert _life(card)["unconfirmed_reads"] == 1
        # the same tick twice reads once
        await jobs.tick(session, shop.id, now=moment, read_back=read_back)
        assert len(read_back.calls) == 1
        with caplog.at_level("WARNING"):
            for n in (2, 3):
                moment += timedelta(minutes=15)
                result = await jobs.tick(session, shop.id, now=moment, read_back=read_back)
                assert result.enqueue == []
        life = _life(card)
        assert (life["api_state"], life["failed_reason"]) == ("failed", "unconfirmed")
        assert any("unconfirmed" in r.getMessage() for r in caplog.records)
        runs = (
            await session.execute(
                select(WorkflowRunRow).where(WorkflowRunRow.action_card_id == card.id)
            )
        ).scalars()
        assert len(list(runs)) == 1
        later = await jobs.tick(
            session, shop.id, now=moment + timedelta(hours=1), read_back=read_back
        )
        assert later.enqueue == [] and len(read_back.calls) == 3

    async def test_a_decided_read_after_an_undecidable_one_goes_on(self, session, shop, product):
        card, run = await _approved(session, shop, product)
        failed_at = datetime(2026, 12, 10, 3, 5)
        await _write(session, shop, run, status="failed", at=failed_at)
        await _end_run(session, run)
        read_back = FakeReadBack(["undecidable", True])
        await jobs.tick(session, shop.id, now=failed_at + timedelta(minutes=1), read_back=read_back)
        result = await jobs.tick(
            session, shop.id, now=failed_at + timedelta(minutes=16), read_back=read_back
        )
        assert result.executed == 1 and _life(card)["executed_at"] == failed_at.isoformat()


class TestF4Lock:
    def test_the_lock_is_select_for_update(self):
        from sqlalchemy.dialects import postgresql

        stmt = store.lock_statement(uuid.uuid4(), [uuid.uuid4()])
        assert "FOR UPDATE" in str(stmt.compile(dialect=postgresql.dialect()))

    async def test_a_card_executed_while_the_tick_waited_for_its_lock_is_not_started(
        self, session, shop, product, monkeypatch
    ):
        from sqlalchemy import update

        card, run = await _approved(session, shop, product, planned_start=date(2026, 12, 12))
        executed = {**_life(card), "executed_at": "2026-12-11T09:00:00", "executed_source": "x"}
        real = store.lock_card

        async def _handler_commits_first(session_, shop_id, card_id):
            # the external-change handler held the row and committed before the tick got it
            await session_.execute(
                update(ActionCard)
                .where(ActionCard.id == card_id)
                .values(metadata_json=json.dumps({"lifecycle": executed}))
                .execution_options(synchronize_session=False)
            )
            return await real(session_, shop_id, card_id)

        monkeypatch.setattr(store, "lock_card", _handler_commits_first)
        result = await jobs.tick(
            session, shop.id, now=datetime(2026, 12, 11, 17, 0), read_back=FakeReadBack(False)
        )
        assert result.enqueue == [] and result.started == 0
        assert run.status == "cancelled"

    async def test_the_tick_and_the_handlers_take_the_card_lock(
        self, session, shop, product, monkeypatch
    ):
        card, run = await _approved(session, shop, product, planned_start=date(2026, 12, 12))
        locked: list[uuid.UUID] = []
        real = store.lock_card

        async def _spy(session_, shop_id, card_id):
            locked.append(card_id)
            return await real(session_, shop_id, card_id)

        monkeypatch.setattr(store, "lock_card", _spy)
        await jobs.tick(
            session, shop.id, now=datetime(2026, 12, 10, 4, 0), read_back=FakeReadBack(False)
        )
        assert card.id in locked
        locked.clear()
        await tiktok_cards.guard_run(session, shop.id, run, "executed", now=APPROVED_AT)
        assert locked == [card.id]
        locked.clear()
        await tiktok_cards.mark_executed(
            session, shop.id, card.id, executed_at=APPROVED_AT, now=APPROVED_AT
        )
        assert locked and locked[0] == card.id

    async def test_mark_executed_cancels_a_queued_not_yet_running_write(
        self, session, shop, product
    ):
        card, run = await _approved(session, shop, product)
        assert run.status == "queued"
        await tiktok_cards.mark_executed(
            session, shop.id, card.id, executed_at=APPROVED_AT, now=APPROVED_AT
        )
        assert run.status == "cancelled"

    async def test_a_running_write_is_left_alone(self, session, shop, product):
        card, run = await _approved(session, shop, product)
        run.status = "running"
        await session.flush()
        await tiktok_cards.mark_executed(
            session, shop.id, card.id, executed_at=APPROVED_AT, now=APPROVED_AT
        )
        assert run.status == "running"


class TestF5ReadBeforeRetry:
    async def test_landed_before_the_retry_is_executed_and_nothing_is_written(
        self, session, shop, product
    ):
        card, run = await _approved(session, shop, product)
        failed_at = datetime(2026, 12, 10, 3, 5)
        await _write(session, shop, run, status="failed", at=failed_at)
        await _end_run(session, run)
        read_back = FakeReadBack([False, True])
        await jobs.tick(session, shop.id, now=failed_at + timedelta(minutes=1), read_back=read_back)
        assert "next_retry_at" in _life(card)
        result = await jobs.tick(
            session, shop.id, now=failed_at + timedelta(minutes=30), read_back=read_back
        )
        assert result.enqueue == [] and result.retried == 0 and result.executed == 1
        assert len(read_back.calls) == 2
        assert "next_retry_at" not in _life(card)
        fields = (await tiktok_cards.stored_fields(session, shop.id))[card.id]
        assert fields["state"] == "live"


class TestF6HookNeverRaises:
    async def test_an_odd_row_never_raises_into_record_change(self, session, shop, monkeypatch):
        from types import SimpleNamespace

        from juli_backend.services.tiktok_cards import match as match_module
        from juli_backend.services.tiktok_cards import on_external_change

        warned: list[tuple[str, dict]] = []
        monkeypatch.setattr(
            match_module.logger,
            "warning",
            lambda msg, *a, extra=None, **k: warned.append((msg, extra or {})),
        )
        odd = SimpleNamespace(
            shop_id=shop.id, detected_at="not a time", kind="content", tiktok_product_id=None
        )
        returned = await on_external_change(session, odd)

        assert returned is None
        # the bad time was caught inside the guard and logged by type only
        assert warned == [
            (
                "tiktok_card_match_failed",
                {"shop_id": str(shop.id), "error_type": "AttributeError"},
            )
        ]
        # the caller's transaction is still usable afterwards
        assert (await session.execute(text("SELECT 1"))).scalar_one() == 1


class TestF7LegacyCards:
    async def test_a_card_with_no_stored_fields_is_listed_with_no_state(
        self, session, shop, product
    ):
        from juli_backend.services.shop_proposals.lifecycle_sweep import NO_STATE

        card, _ = await _approved(session, shop, product)
        card.metadata_json = None
        await session.flush()
        stored = (await tiktok_cards.stored_fields(session, shop.id))[card.id]
        assert {k: stored[k] for k in NO_STATE} == NO_STATE
        assert stored["outside_changes"] == []


class TestF8ContentCards:
    async def test_a_content_card_waits_for_its_planned_start(self, session, shop, product):
        card = ActionCard(
            id=uuid.uuid4(),
            shop_id=shop.id,
            workflow_key="content_video",
            subject_type="product",
            subject_id=str(product.id),
            priority=1,
            severity="warning",
            title="Synthetic content card",
            recommendation_payload=json.dumps(
                {"content": {"kind": "video", "tiktok_product_id": "tt-life-1"}}
            ),
            status="active",
            computed_at=APPROVED_AT,
        )
        session.add(card)
        await session.flush()
        result = await _approve(session, shop, card, date(2026, 12, 12))
        run = await session.get(WorkflowRunRow, result.run_id)
        assert (run.status, run.external_wait_reason) == ("waiting_external", "scheduled_start")
        assert not tiktok_cards.starts_now(result.status)
        early = await jobs.tick(
            session, shop.id, now=datetime(2026, 12, 11, 16, 59), read_back=FakeReadBack(False)
        )
        assert early.enqueue == []
        started = await jobs.tick(
            session, shop.id, now=datetime(2026, 12, 11, 17, 0), read_back=FakeReadBack(False)
        )
        assert started.enqueue == [run.id]
