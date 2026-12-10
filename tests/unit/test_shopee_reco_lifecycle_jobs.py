"""D375 batch 9 (L3 / L10): fill jobs follow the card lifecycle. A non-native kind's jobs wait
for the planned start (VN day), a native kind's are fillable before it; a closed job never
reopens; no TTL closes a running fill; "Đã làm" by the Connector needs no approver.
SQLite; synthetic shops (fixtures of ``test_p97_fill_queue``)."""

from __future__ import annotations

import uuid
from datetime import date, datetime, timedelta

import pytest
from sqlalchemy import delete, select, update

from juli_backend.models.shop_proposals import ShopProposal, ShopProposalApproval
from juli_backend.models.shopee_fill import ShopeeFillJob
from juli_backend.services.shop_proposals import ProposalError, lifecycle
from juli_backend.services.shopee_recommendations import fill_queue, kinds
from tests.unit import test_p97_fill_queue as fq
from tests.unit.test_shopee_reco_routes import NOW

shop = fq.shop
flag_on = fq._flag_on
_approve = fq._approve
_jobs = fq._jobs

TOMORROW = lifecycle.vn_day(NOW) + timedelta(days=1)


async def _start_on(session, card_id: uuid.UUID, day: date | None) -> None:
    await session.execute(
        update(ShopProposal).where(ShopProposal.id == card_id).values(planned_start=day)
    )
    await session.commit()


async def _served(session, seeded, now: datetime) -> list[str]:
    return [j["id"] for j in await fill_queue.jobs_for_shop(session, seeded.shop_id, now=now)]


async def test_a_non_native_kind_is_held_until_its_planned_start_vn_day(session, shop):
    seeded, ids = shop
    await _approve(session, seeded, ids[0])  # min_spend_voucher: non-native (waived, D375)
    assert kinds.write_method("min_spend_voucher") == lifecycle.METHOD_CONNECTOR_NON_NATIVE
    (job,) = await _jobs(session, seeded)
    await _start_on(session, ids[0], TOMORROW)
    assert str(job.id) not in await _served(session, seeded, NOW)
    # 23:30 UTC the day before is already the start day in Vietnam
    start_vn = lifecycle.vn_midnight_utc(TOMORROW) + timedelta(minutes=30)
    assert start_vn.hour == 17
    assert str(job.id) in await _served(session, seeded, start_vn)
    assert str(job.id) not in await _served(session, seeded, start_vn - timedelta(hours=1))


async def test_a_native_kind_is_fillable_before_its_start(session, shop, monkeypatch):
    seeded, ids = shop
    monkeypatch.setattr(kinds, "NATIVE_SCHEDULE_KINDS", frozenset({"min_spend_voucher"}))
    await _approve(session, seeded, ids[0])
    (job,) = await _jobs(session, seeded)
    await _start_on(session, ids[0], TOMORROW + timedelta(days=5))
    assert str(job.id) in await _served(session, seeded, NOW)


async def test_a_card_with_no_planned_start_is_served_at_once(session, shop):
    seeded, ids = shop
    await _approve(session, seeded, ids[0])
    (job,) = await _jobs(session, seeded)
    await _start_on(session, ids[0], None)
    assert str(job.id) in await _served(session, seeded, NOW)


async def test_no_ttl_closes_a_running_fill(session, shop):
    seeded, ids = shop
    await _approve(session, seeded, ids[0])
    (job,) = await _jobs(session, seeded)
    await _start_on(session, ids[0], None)
    await session.execute(
        update(ShopeeFillJob)
        .where(ShopeeFillJob.id == job.id)
        .values(status="opened", lease_until=NOW - timedelta(days=90))
    )
    await session.commit()
    later = NOW + timedelta(days=120)
    assert str(job.id) in await _served(session, seeded, later)
    await session.refresh(job)
    assert job.status == "opened"


async def test_a_closed_job_never_reopens_and_takes_no_lease(session, shop):
    seeded, ids = shop
    await _approve(session, seeded, ids[0])
    (job,) = await _jobs(session, seeded)
    await fill_queue.cancel(session, seeded.shop_id, job.id)
    await session.commit()
    token = uuid.uuid4()
    same = await fill_queue.report(
        session, seeded.shop_id, job.id, status="cancelled", token_id=token, now=NOW
    )
    assert same["status"] == "cancelled"
    await session.refresh(job)
    assert job.claimed_by_token_id is None and job.lease_until is None
    with pytest.raises(ProposalError) as exc:
        await fill_queue.report(session, seeded.shop_id, job.id, status="opened", now=NOW)
    assert exc.value.status == 409 and exc.value.code == fill_queue.ERROR_JOB_STATE
    await session.refresh(job)
    assert job.status == "cancelled"


async def test_auto_execute_needs_no_approver(session, shop):
    seeded, ids = shop
    await _approve(session, seeded, ids[1])  # ads_budget: one ads_edit job
    await _start_on(session, ids[1], None)
    # an approval row always names someone (DB check); "no approver" = no row of it at all
    await session.execute(
        delete(ShopProposalApproval).where(ShopProposalApproval.proposal_id == ids[1])
    )
    await session.execute(
        update(ShopeeFillJob).where(ShopeeFillJob.proposal_id == ids[1]).values(status="saved")
    )
    await session.commit()
    assert await fill_queue.auto_execute(session, seeded.shop_id, ids[1], now=NOW)
    p = await session.scalar(select(ShopProposal).where(ShopProposal.id == ids[1]))
    assert p.status == "executed"
