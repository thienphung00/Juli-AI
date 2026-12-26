"""D375 batch 9, verifier gaps G2 / G3 / G5 / G6 / G7: the state machine is enforced at runtime,
closed and quá hạn cards serve no fill job (a sweep close cancels the queued ones, never a
running fill), the remaining business dates are VN days, the import clock is the file row's
date, and the lifecycle facts of a list cost a fixed number of queries.
SQLite; synthetic shops (fixtures of ``test_p97_fill_queue``)."""

from __future__ import annotations

import uuid
from datetime import date, datetime, timedelta
from types import SimpleNamespace

import pytest
from sqlalchemy import event, select, update

from juli_backend.models.shop_proposals import ShopProposal
from juli_backend.models.shopee_fill import ShopeeFillJob
from juli_backend.services import shopee_recommendations as reco
from juli_backend.services.planned_changes import importer
from juli_backend.services.shop_proposals import (
    ProposalError,
    lifecycle,
    lifecycle_sweep,
    measurement,
)
from juli_backend.services.shopee_recommendations import (
    change_sets,
    fill_queue,
    kinds,
    product_queue,
    service,
    store,
)
from tests.support.decision_rows import follow_legacy
from tests.unit import test_p97_fill_queue as fq
from tests.unit.test_shopee_reco_routes import NOW

shop = fq.shop
flag_on = fq._flag_on
_approve = fq._approve
_jobs = fq._jobs

START = date(2026, 10, 10)
END = date(2026, 10, 16)
LATE = datetime(2026, 10, 8, 23, 30)  # 06:30 on 9 October in Vietnam


def _at(day: date, hour: int = 3) -> datetime:
    return datetime(day.year, day.month, day.day, hour)


async def _planned(session, seeded, card_id, start=START, end=END):
    await _approve(session, seeded, card_id)
    await session.execute(
        update(ShopProposal).where(ShopProposal.id == card_id).values(planned_start=start)
    )
    await follow_legacy(session, [card_id])
    meta = await store.card_meta(session, seeded.shop_id, card_id)
    block = {**(meta.get("lifecycle") or {}), "planned_end": end.isoformat()}
    await store.set_meta(session, seeded.shop_id, card_id, {"lifecycle": block})
    await session.commit()


async def _served(session, seeded, now: datetime) -> set[str]:
    return {j["id"] for j in await fill_queue.jobs_for_shop(session, seeded.shop_id, now=now)}


# --------------------------------------------------------------- G3 closed / quá hạn jobs


async def test_an_overdue_card_serves_no_job_until_it_is_replanned(session, shop):
    seeded, ids = shop
    await _planned(session, seeded, ids[0])
    (job,) = await _jobs(session, seeded)
    in_window = _at(START + timedelta(1))
    assert str(job.id) in await _served(session, seeded, in_window)
    late = _at(END + timedelta(2))
    await lifecycle_sweep.sweep(session, seeded.shop_id, now=late)
    await session.commit()
    assert str(job.id) not in await _served(session, seeded, late)
    await session.refresh(job)
    assert job.status == "queued"  # held, not cancelled: a re-plan serves it again
    await service.replan(session, seeded.shop_id, ids[0], start=lifecycle.vn_day(late), now=late)
    await session.commit()
    assert str(job.id) in await _served(session, seeded, late)


async def test_a_sweep_close_cancels_queued_jobs_but_never_a_running_fill(session, shop):
    seeded, ids = shop
    await _planned(session, seeded, ids[0])
    await _planned(session, seeded, ids[2])  # affiliate_commission: a second card, own job
    jobs = {j.proposal_id: j for j in await _jobs(session, seeded)}
    queued, running = jobs[ids[0]], jobs[ids[2]]
    await session.execute(
        update(ShopeeFillJob).where(ShopeeFillJob.id == running.id).values(status="opened")
    )
    await session.commit()
    closed = await lifecycle_sweep.sweep(session, seeded.shop_id, now=_at(END + timedelta(8)))
    await session.commit()
    assert closed.closed_inconclusive == 2
    await session.refresh(queued)
    await session.refresh(running)
    assert queued.status == "cancelled"
    assert running.status == "opened"  # L10: no close ends a running fill
    served = await _served(session, seeded, _at(END + timedelta(8)))
    assert str(queued.id) not in served


# ------------------------------------------------------------------ G2 runtime transitions


async def test_marking_a_held_non_native_card_done_before_its_start_is_refused(
    session, shop, monkeypatch
):
    seeded, ids = shop
    monkeypatch.setattr(kinds, "NATIVE_SCHEDULE_KINDS", frozenset())
    await _planned(session, seeded, ids[3], start=date(2026, 10, 20), end=date(2026, 10, 26))
    with pytest.raises(ProposalError) as exc:
        await reco.mark_executed(session, seeded.shop_id, ids[3], now=NOW, user_id=seeded.user.id)
    assert (exc.value.status, exc.value.code) == (409, lifecycle.ERROR_ILLEGAL)
    assert "scheduled -> executed" in exc.value.detail
    p = await session.scalar(select(ShopProposal).where(ShopProposal.id == ids[3]))
    assert p.status == "approved"


async def test_a_native_kind_may_be_marked_done_before_its_start(session, shop, monkeypatch):
    seeded, ids = shop
    kind = (await service._proposal(session, seeded.shop_id, ids[3]))[1]["change_kind"]
    monkeypatch.setattr(kinds, "NATIVE_SCHEDULE_KINDS", frozenset({kind}))
    await _planned(session, seeded, ids[3], start=date(2026, 10, 20), end=date(2026, 10, 26))
    await reco.mark_executed(session, seeded.shop_id, ids[3], now=NOW, user_id=seeded.user.id)
    p = await session.scalar(select(ShopProposal).where(ShopProposal.id == ids[3]))
    assert p.status == "executed"


async def test_a_closed_card_can_be_neither_executed_nor_replanned(session, shop):
    seeded, ids = shop
    await _planned(session, seeded, ids[3])
    when = _at(END + timedelta(8))
    await lifecycle_sweep.sweep(session, seeded.shop_id, now=when)
    await session.commit()
    with pytest.raises(ProposalError) as done:
        await reco.mark_executed(session, seeded.shop_id, ids[3], now=when, user_id=seeded.user.id)
    assert done.value.code == lifecycle.ERROR_ILLEGAL and "closed -> executed" in done.value.detail
    with pytest.raises(ProposalError) as again:
        await service.replan(session, seeded.shop_id, ids[3], start=END + timedelta(20), now=when)
    assert again.value.code == lifecycle.ERROR_ILLEGAL


async def test_a_late_execution_of_an_overdue_card_is_allowed(session, shop):
    seeded, ids = shop
    await _planned(session, seeded, ids[3])
    late = _at(END + timedelta(2))
    await lifecycle_sweep.sweep(session, seeded.shop_id, now=late)
    await reco.mark_executed(session, seeded.shop_id, ids[3], now=late, user_id=seeded.user.id)
    meta = await store.card_meta(session, seeded.shop_id, ids[3])
    assert "overdue_since" not in meta["lifecycle"]  # overdue -> executed (connector)


async def test_the_guard_refuses_what_the_table_forbids_through_the_service(session, shop):
    seeded, ids = shop
    await _planned(session, seeded, ids[3])
    p, card = await service._proposal(session, seeded.shop_id, ids[3])
    with pytest.raises(ProposalError) as exc:
        await lifecycle_sweep.guard(
            session, seeded.shop_id, p, card, lifecycle.STATE_MEASURED, now=_at(START)
        )
    assert "approved -> measured" in exc.value.detail


async def test_the_measurement_end_never_moves_a_closed_card(session, shop):
    seeded, ids = shop
    await _planned(session, seeded, ids[3])
    await _approve(session, seeded, ids[1])
    await lifecycle_sweep.sweep(session, seeded.shop_id, now=_at(END + timedelta(8)))
    closed = await measurement._closed_ids(session, seeded.shop_id, [ids[3], ids[1]])
    assert closed == {ids[3]}
    assert measurement._may_measure(True) is False and measurement._may_measure(False) is True


# ------------------------------------------------------------------------- G5 VN days


def test_change_set_days_left_counts_vn_days_at_2330_utc():
    cs = SimpleNamespace(
        id=uuid.uuid4(),
        scope="product",
        product_id="1",
        plan_id=None,
        executed_on=date(2026, 10, 1),
        started_at=datetime(2026, 10, 1, 3),
        card_ids=[],
        window_days=14,
        window_source="default",
        status=change_sets.SET_MEASURING,
        with_shop_wide=False,
        cut_at=None,
        cut_days=None,
        result=None,
        predicted=None,
    )
    out = change_sets.to_json(cs, now=LATE)  # VN 9 Oct; the window ends 15 Oct
    assert out["days_left"] == 6 and out["until"] == "2026-10-15"


def test_a_product_queue_window_ends_on_the_vn_day():
    started = datetime(2026, 9, 23, 3)  # VN 23 Sep; 14 days + 1 -> over on VN 8 Oct
    kw = dict(executed_at=started, verified_at=None, plan_days=14, has_final_reading=False)
    assert product_queue.window_over(now=datetime(2026, 10, 7, 16, 59), **kw) is False
    assert product_queue.window_over(now=datetime(2026, 10, 7, 17, 0), **kw) is True


async def test_the_importer_reads_the_vn_day(session, monkeypatch):
    seen: dict[str, date] = {}

    class Repo:
        def __init__(self, _s):
            pass

        async def window(self, _shop, *, end, **_k):
            seen["ads_end"] = end
            return []

    monkeypatch.setattr(importer, "PlatformDailyMetricsRepo", Repo)
    await importer._stored_ad_types(session, uuid.uuid4(), now=LATE)
    assert seen["ads_end"] == date(2026, 10, 9)

    def parse(_cells, today):
        seen["today"] = today
        return [], ["missing"]

    monkeypatch.setattr(importer, "_read", lambda data: [])
    monkeypatch.setattr(importer.pr, "parse_sheet", parse)
    await importer._prepare(session, uuid.uuid4(), b"x", now=LATE)
    assert seen["today"] == date(2026, 10, 9)


# ------------------------------------------------------------------ G6 import clock


async def test_an_imported_done_row_is_executed_on_its_file_date_not_the_import_time(session, shop):
    seeded, ids = shop
    await _approve(session, seeded, ids[3])
    row_day = date(2026, 10, 3)
    import_time = datetime(2026, 10, 8, 23, 30)  # VN 9 Oct: the old clock would say 8 or 9 Oct
    row = SimpleNamespace(on=row_day, ref="R1")
    actor = SimpleNamespace(kind="seller", user_id=seeded.user.id, staff_id=None)
    await importer._execute(session, seeded.shop_id, ids[3], row, actor, number=1, now=import_time)
    meta = await store.card_meta(session, seeded.shop_id, ids[3])
    executed = datetime.fromisoformat(meta["executed_at"])
    assert lifecycle.vn_day(executed) == row_day != lifecycle.vn_day(import_time)
    (cs,) = [
        c for c in await change_sets.sets_for(session, seeded.shop_id) if str(ids[3]) in c.card_ids
    ]
    assert cs.executed_on == row_day


# --------------------------------------------------------------------- G7 no N+1


async def test_the_lifecycle_facts_of_a_list_cost_a_fixed_number_of_queries(session, shop):
    seeded, ids = shop
    for cid in ids:
        await _approve(session, seeded, cid)
    rows = await store.list_cards(session, seeded.shop_id)
    engine = session.bind.sync_engine if hasattr(session.bind, "sync_engine") else session.bind
    count = {"n": 0}

    def tick(*_a, **_k):
        count["n"] += 1

    event.listen(engine, "before_cursor_execute", tick)
    try:
        await lifecycle_sweep.card_facts(session, seeded.shop_id, rows[:1])
        one = count["n"]
        count["n"] = 0
        got = await lifecycle_sweep.card_facts(session, seeded.shop_id, rows)
        many = count["n"]
    finally:
        event.remove(engine, "before_cursor_execute", tick)
    assert len(got) == len(rows) >= 4
    assert many == one  # one metadata query for the whole list, not one per card
