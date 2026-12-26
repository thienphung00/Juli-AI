"""D375 / D387 / D175 / D221 batch 9 (L2 / L5 / L6 / L7 / L8 / L11): the daily lifecycle step
on stored cards, the API state fields, re-plan, no product holds and the VN business day.
SQLite; synthetic shops (fixtures of ``test_p97_fill_queue``)."""

from __future__ import annotations

import json
import uuid
from datetime import date, datetime, timedelta
from pathlib import Path

import pytest
from sqlalchemy import update

from juli_backend.models.shop_proposals import ShopProposal
from juli_backend.services import shopee_recommendations as reco
from juli_backend.services.shop_proposals import ProposalError, lifecycle, lifecycle_sweep
from juli_backend.services.shop_proposals.measurement import day_zero
from juli_backend.services.shopee_recommendations import (
    change_sets,
    plans,
    precompute,
    service,
    store,
    verification,
)
from juli_backend.services.shopee_recommendations.cards import build_card
from juli_backend.services.shopee_recommendations.loader import load_env
from juli_backend.services.shopee_recommendations.model import Candidate
from tests.support.decision_rows import follow_legacy
from tests.support.shopee_reco import AS_OF
from tests.unit import test_p97_fill_queue as fq
from tests.unit.test_shopee_reco_routes import NOW

shop = fq.shop
flag_on = fq._flag_on
_approve = fq._approve

START = date(2026, 10, 10)
END = date(2026, 10, 16)
FIXTURES = Path(__file__).with_name("test_shopee_reco_card_states.json")  # B5: B's UI tests


def _at(day: date, hour: int = 3) -> datetime:
    """A naive-UTC moment on the VN ``day`` (03:00 UTC = 10:00 VN)."""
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


async def _fields(session, seeded, card_id, now, **kw):
    out = await service._list_cards(
        session, seeded.shop_id, audience="ops", queue="all", now=now, **kw
    )
    return {c["id"]: c for c in out["cards"]}.get(str(card_id))


# ------------------------------------------------------------------------- L2 quá hạn


async def test_an_unexecuted_card_turns_overdue_after_its_window_and_frees_its_product(
    session, shop
):
    seeded, ids = shop
    await _planned(session, seeded, ids[3])  # product_discount on one product
    card = await store.card_payload(session, seeded.shop_id, ids[3])
    assert await store.find_open_duplicate(session, seeded.shop_id, card) is not None
    on_end = await lifecycle_sweep.sweep(session, seeded.shop_id, now=_at(END))
    assert on_end.overdue == 0
    swept = await lifecycle_sweep.sweep(session, seeded.shop_id, now=_at(END + timedelta(1)))
    await session.commit()
    assert swept.overdue == 1 and swept.closed == 0
    row = await _fields(session, seeded, ids[3], _at(END + timedelta(1)))
    assert (row["state"], row["state_since"], row["can_replan"]) == (
        "overdue",
        (END + timedelta(1)).isoformat(),
        True,
    )
    assert row["status"] == "approved"  # never auto-cancelled; history kept
    assert await store.find_open_duplicate(session, seeded.shop_id, card) is None  # product free
    again = await lifecycle_sweep.sweep(session, seeded.shop_id, now=_at(END + timedelta(2)))
    assert again == lifecycle_sweep.SweepCounts()  # idempotent


async def test_an_overdue_card_is_replanned_and_its_history_kept(session, shop):
    seeded, ids = shop
    await _planned(session, seeded, ids[3])
    late = _at(END + timedelta(2))
    await lifecycle_sweep.sweep(session, seeded.shop_id, now=late)
    new_start = END + timedelta(5)
    with pytest.raises(ProposalError) as past:
        await service.replan(session, seeded.shop_id, ids[3], start=END, now=late)
    assert past.value.status == 422
    await service.replan(
        session, seeded.shop_id, ids[3], start=new_start, end=new_start + timedelta(6), now=late
    )
    await session.commit()
    meta = await store.card_meta(session, seeded.shop_id, ids[3])
    assert "overdue_since" not in meta["lifecycle"]
    assert (
        meta["lifecycle"]["replanned"][0]["was_overdue_since"] == (END + timedelta(2)).isoformat()
    )
    row = await _fields(session, seeded, ids[3], late)
    assert row["state"] == "scheduled" and row["can_replan"] is False
    with pytest.raises(ProposalError) as twice:
        await service.replan(session, seeded.shop_id, ids[3], start=new_start, now=late)
    assert twice.value.code == lifecycle.ERROR_ILLEGAL


async def test_a_replan_is_refused_when_an_open_twin_took_the_product(session, shop, monkeypatch):
    seeded, ids = shop
    await _planned(session, seeded, ids[3])
    late = _at(END + timedelta(2))
    await lifecycle_sweep.sweep(session, seeded.shop_id, now=late)
    twin = ShopProposal(id=ids[0])  # any other open card stands in as the twin

    async def found(*_a, **_k):
        return twin

    monkeypatch.setattr(store, "find_open_duplicate", found)
    with pytest.raises(ProposalError) as exc:
        await service.replan(session, seeded.shop_id, ids[3], start=END + timedelta(5), now=late)
    assert exc.value.code == service.ERROR_DUPLICATE_OPEN


# ------------------------------------------------------------- L7 / L8 closing, idempotent


async def test_unconfirmed_seven_days_after_the_window_closes_as_khong_ket_luan(session, shop):
    seeded, ids = shop
    await _planned(session, seeded, ids[3])
    await lifecycle_sweep.sweep(session, seeded.shop_id, now=_at(END + timedelta(1)))
    day7 = await lifecycle_sweep.sweep(session, seeded.shop_id, now=_at(END + timedelta(7)))
    assert day7.closed == 0
    when = _at(END + timedelta(8))
    preview = await lifecycle_sweep.preview(session, seeded.shop_id, now=when)
    assert preview.closed_inconclusive == 1
    meta_before = await store.card_meta(session, seeded.shop_id, ids[3])
    assert "closed_at" not in meta_before.get("lifecycle", {})  # the preview writes nothing
    closed = await lifecycle_sweep.sweep(session, seeded.shop_id, now=when)
    await session.commit()
    assert closed.closed_inconclusive == 1
    meta = (await store.card_meta(session, seeded.shop_id, ids[3]))["lifecycle"]
    assert meta["closed_reason"] == "khong_ket_luan" and meta["outcome"] == "Không kết luận"
    assert meta["overdue_since"] == (END + timedelta(1)).isoformat()  # history kept
    assert await lifecycle_sweep.sweep(session, seeded.shop_id, now=when + timedelta(3)) == (
        lifecycle_sweep.SweepCounts()
    )
    listed = await service._list_cards(
        session, seeded.shop_id, audience="ops", status="closed", queue="all", now=when
    )
    (row,) = listed["cards"]  # the closed list is readable
    assert (row["state"], row["closed_reason"], row["can_replan"]) == (
        "closed",
        "khong_ket_luan",
        False,
    )
    assert row["closed_at"].endswith("Z")
    with pytest.raises(ProposalError):
        await service.replan(session, seeded.shop_id, ids[3], start=END + timedelta(20), now=when)


async def test_a_finished_card_closes_fourteen_days_after_its_measurement_ended(
    session, shop, monkeypatch
):
    seeded, ids = shop
    await _approve(session, seeded, ids[3])
    await session.execute(
        update(ShopProposal).where(ShopProposal.id == ids[3]).values(status="measured")
    )
    await follow_legacy(session, [ids[3]])
    await session.commit()
    ended = date(2026, 10, 20)

    async def states(_s, _shop, card_ids):
        return {str(c): {"window_closed": True, "ends_on": ended.isoformat()} for c in card_ids}

    monkeypatch.setattr(service, "measurement_states", states)
    early = await lifecycle_sweep.sweep(session, seeded.shop_id, now=_at(ended + timedelta(13)))
    assert early.closed == 0
    done = await lifecycle_sweep.sweep(session, seeded.shop_id, now=_at(ended + timedelta(14)))
    assert done.closed_finished == 1
    again = await lifecycle_sweep.sweep(session, seeded.shop_id, now=_at(ended + timedelta(20)))
    assert again == lifecycle_sweep.SweepCounts()


async def test_the_daily_run_reports_the_lifecycle_counts(session, shop):
    from juli_backend.services.shopee_recommendations import daily_generation

    seeded, ids = shop
    await _planned(session, seeded, ids[3])
    run = await daily_generation.run_shop(
        session, seeded.shop_id, now=_at(END + timedelta(1)), trigger="test"
    )
    assert run.overdue == 1 and run.closed == 0


# ------------------------------------------------------------------- L6 no product holds


async def test_two_cards_of_one_product_are_both_kept_and_the_duplicate_rule_holds(session, shop):
    seeded, ids = shop
    await _approve(session, seeded, ids[3])  # product_discount 15 % on the product
    env = await load_env(session, seeded.shop_id, as_of=AS_OF, now=NOW)
    assert env.locked == {}
    other = build_card(
        env,
        Candidate("product_discount", ("1001",), {"discount_pct": 25}, wiring_key="ctor"),
        now=NOW,
    )
    same = await store.card_payload(session, seeded.shop_id, ids[3])
    assert other is not None
    assert await store.find_open_duplicate(session, seeded.shop_id, other) is None
    assert await store.find_open_duplicate(session, seeded.shop_id, same) is not None


# ------------------------------------------------------------------------ L5 VN dates


def test_every_day_key_is_the_vn_day_at_2330_utc():
    late = datetime(2026, 10, 8, 23, 30)  # 06:30 on 9 October in Vietnam
    vn = date(2026, 10, 9)
    assert plans.plan_today(late) == vn
    assert change_sets._day(late) == vn
    assert precompute._day(late) == vn.isoformat()
    assert lifecycle.vn_today(late) == vn
    assert day_zero(late, None) == vn


def test_measurement_starts_at_the_later_of_execution_and_period_start():
    late = datetime(2026, 10, 8, 23, 30)
    assert day_zero(late, date(2026, 10, 12)) == date(2026, 10, 12)
    assert day_zero(late, date(2026, 10, 1)) == date(2026, 10, 9)
    clock = verification.Clock(start=late, how="matched", floor=date(2026, 10, 12))
    assert clock.day == date(2026, 10, 12)
    assert verification.Clock(start=late, how="matched").day == date(2026, 10, 9)


async def test_a_card_executed_at_2330_utc_is_recorded_on_the_vn_day(session, shop):
    seeded, ids = shop
    await _approve(session, seeded, ids[3])
    late = datetime(2026, 10, 8, 23, 30)
    await reco.mark_executed(session, seeded.shop_id, ids[3], now=late, user_id=seeded.user.id)
    await session.commit()
    meta = await store.card_meta(session, seeded.shop_id, ids[3])
    assert meta["executed_at"].startswith("2026-10-08T23:30")  # stored moment stays UTC
    row = await _fields(session, seeded, ids[3], late)
    assert row["state"] == "executed" and row["state_since"] == "2026-10-09"


# ------------------------------------------------------------------ L11 fixtures for B


def test_the_committed_state_fixtures_match_the_derivation():
    data = json.loads(FIXTURES.read_text(encoding="utf-8"))
    assert set(data["fields"]) == {
        "state",
        "state_label",
        "state_since",
        "closed_at",
        "closed_reason",
        "can_replan",
    }
    seen = set()
    for case in data["cases"]:
        f = case["facts"]
        facts = lifecycle.CardFacts(
            status=f["status"],
            planned_start=_d(f.get("planned_start")),
            planned_end=_d(f.get("planned_end")),
            executed_at=_dt(f.get("executed_at")),
            approved_at=_dt(f.get("approved_at")),
            clock_day=_d(f.get("clock_day")),
            measured=bool(f.get("measured")),
            measure_end=_d(f.get("measure_end")),
            overdue_since=_d(f.get("overdue_since")),
            closed_at=_dt(f.get("closed_at")),
            closed_reason=f.get("closed_reason"),
        )
        got = lifecycle.derive(facts, date.fromisoformat(case["today"])).fields(facts)
        assert got == case["api"], case["name"]
        seen.add(got["state"])
    assert seen == set(lifecycle.STATES) - {"executing", "failed"}  # API states: TikTok track


def _d(raw):
    return None if raw is None else date.fromisoformat(raw)


def _dt(raw):
    return None if raw is None else datetime.fromisoformat(raw)


# ------------------------------------------------ Q194 overdue close (shared 14-day rule)

LONG_END = START + timedelta(60)  # window far ahead: the 7-day unconfirmed close is not in play
#: approved NOW (2026-10-08 03:00 UTC), planned start 2026-10-10 -> the clock starts at 00:00 VN of
#: the start (2026-10-09 17:00 UTC); 14 days later:
OVERDUE_AT = datetime(2026, 10, 23, 17, 0)


async def _fill_job(session, seeded, card_id, status, key="t1"):
    from juli_backend.models.shopee_fill import ShopeeFillJob

    session.add(
        ShopeeFillJob(
            id=uuid.uuid4(),
            shop_id=seeded.shop_id,
            proposal_id=card_id,
            version=1,
            kind="title",
            target={},
            target_key=key,
            seq=1,
            payload={},
            status=status,
        )
    )
    await session.commit()


async def _end_fill_jobs(session, card_id, status="captured"):
    """The approval enqueues the card's fill jobs; a finished fill is what the close waits for."""
    from juli_backend.models.shopee_fill import ShopeeFillJob

    await session.execute(
        update(ShopeeFillJob).where(ShopeeFillJob.proposal_id == card_id).values(status=status)
    )
    await session.commit()


async def _lifecycle_meta(session, seeded, card_id):
    return (await store.card_meta(session, seeded.shop_id, card_id)).get("lifecycle", {})


async def test_an_approved_unexecuted_card_closes_as_overdue_at_fourteen_days(session, shop):
    seeded, ids = shop
    await _planned(session, seeded, ids[3], end=LONG_END)
    await _end_fill_jobs(session, ids[3])
    early = OVERDUE_AT - timedelta(minutes=1)
    assert await lifecycle_sweep.sweep(session, seeded.shop_id, now=early) == (
        lifecycle_sweep.SweepCounts()
    )  # 13 days and 23:59: not yet
    preview = await lifecycle_sweep.preview(session, seeded.shop_id, now=OVERDUE_AT)
    assert preview.closed_overdue == 1
    done = await lifecycle_sweep.sweep(session, seeded.shop_id, now=OVERDUE_AT)
    await session.commit()
    assert (done.closed_overdue, done.closed, done.overdue) == (1, 1, 0)
    assert preview == done  # A3: the dry run counts what the sweep does
    meta = await _lifecycle_meta(session, seeded, ids[3])
    assert meta["closed_reason"] == lifecycle.CLOSED_OVERDUE
    row = await _fields(session, seeded, ids[3], OVERDUE_AT, status="closed")
    assert (row["state"], row["closed_reason"], row["can_replan"]) == ("closed", "overdue", False)
    again = await lifecycle_sweep.sweep(session, seeded.shop_id, now=OVERDUE_AT + timedelta(3))
    assert again == lifecycle_sweep.SweepCounts()  # idempotent


async def test_a_planned_start_after_the_approval_moves_the_overdue_clock(session, shop):
    seeded, ids = shop
    later = START + timedelta(10)  # the clock starts at 00:00 VN of this day, not at approval
    await _planned(session, seeded, ids[3], start=later, end=LONG_END)
    await _end_fill_jobs(session, ids[3])
    at_approval_plus_14 = datetime(2026, 10, 22, 3, 0)
    assert await lifecycle_sweep.sweep(session, seeded.shop_id, now=at_approval_plus_14) == (
        lifecycle_sweep.SweepCounts()
    )
    start_utc = lifecycle.vn_midnight_utc(later)
    done = await lifecycle_sweep.sweep(
        session, seeded.shop_id, now=start_utc + lifecycle.OVERDUE_CLOSE_AFTER
    )
    assert done.closed_overdue == 1


async def test_an_executed_card_is_not_overdue_closed(session, shop):
    seeded, ids = shop
    await _planned(session, seeded, ids[3], end=LONG_END)
    await session.execute(
        update(ShopProposal).where(ShopProposal.id == ids[3]).values(status="executed")
    )
    await follow_legacy(session, [ids[3]])
    await session.commit()
    now = OVERDUE_AT + timedelta(days=5)
    counts = await lifecycle_sweep.sweep(session, seeded.shop_id, now=now)
    assert counts.closed_overdue == 0
    assert "closed_reason" not in await _lifecycle_meta(session, seeded, ids[3])


async def test_a_card_with_no_approval_time_is_never_overdue_closed(session, shop):
    seeded, ids = shop
    await _planned(session, seeded, ids[3], end=LONG_END)
    meta = await store.card_meta(session, seeded.shop_id, ids[3])
    assert meta.get("approved_at")
    await store.set_meta(session, seeded.shop_id, ids[3], {"approved_at": None})
    await session.commit()
    counts = await lifecycle_sweep.sweep(
        session, seeded.shop_id, now=OVERDUE_AT + timedelta(days=30)
    )
    assert counts.closed_overdue == 0


@pytest.mark.parametrize("status", ["queued", "opened", "filled", "saved"])
async def test_an_open_fill_job_blocks_the_overdue_close(session, shop, status):
    seeded, ids = shop
    await _planned(session, seeded, ids[3], end=LONG_END)
    await _end_fill_jobs(session, ids[3])  # only the job under test is open
    await _fill_job(session, seeded, ids[3], status)
    assert await lifecycle_sweep.preview(session, seeded.shop_id, now=OVERDUE_AT) == (
        lifecycle_sweep.SweepCounts()
    )
    counts = await lifecycle_sweep.sweep(session, seeded.shop_id, now=OVERDUE_AT)
    assert counts.closed_overdue == 0
    assert "closed_reason" not in await _lifecycle_meta(session, seeded, ids[3])


async def test_the_card_closes_on_the_next_sweep_after_its_fill_job_ends(session, shop):
    from juli_backend.models.shopee_fill import ShopeeFillJob

    seeded, ids = shop
    await _planned(session, seeded, ids[3], end=LONG_END)
    await _end_fill_jobs(session, ids[3])
    await _fill_job(session, seeded, ids[3], "filled")
    assert (await lifecycle_sweep.sweep(session, seeded.shop_id, now=OVERDUE_AT)).closed == 0
    await session.execute(
        update(ShopeeFillJob).where(ShopeeFillJob.proposal_id == ids[3]).values(status="captured")
    )
    await session.commit()
    done = await lifecycle_sweep.sweep(session, seeded.shop_id, now=OVERDUE_AT + timedelta(days=1))
    assert done.closed_overdue == 1
