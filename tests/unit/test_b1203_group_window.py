"""b1203-group-window: results frozen before the whole-campaign-spend fix are rebased by the daily
learning job (idempotent, budgeted, never raising). SQLite; made-up numbers."""

from __future__ import annotations

import json
from datetime import datetime

from sqlalchemy import select

from juli_backend.models.models import ActionCard
from juli_backend.models.shop_proposals import ShopProposal
from juli_backend.services.shopee_recommendations import change_sets, measure, result_store
from tests.unit import test_shopee_reco_learning as learn
from tests.unit.test_b1201d_fix1_measurement import _card_on


async def _meta(session, cid) -> dict:
    row = await session.scalar(select(ActionCard).where(ActionCard.id == cid))
    return json.loads(row.metadata_json or "{}")


async def _set_meta(session, cid, meta) -> None:
    row = await session.scalar(select(ActionCard).where(ActionCard.id == cid))
    row.metadata_json = json.dumps(meta)
    await session.flush()


def _block(core: dict) -> dict:
    return {"core": core, "cost_total": 100.0, "forecast": {"keep": 1}}


async def _frozen_card(session, sid, user, day, *, frozen_core, current_core):
    cid = await _card_on(session, sid, user, day)
    meta = await _meta(session, cid)
    meta[result_store.AT_APPROVAL] = {**_block(frozen_core), "version": 1}
    meta[result_store.META_RESULTS] = {"1": _block(current_core)}
    await _set_meta(session, cid, meta)
    return cid


async def test_only_cards_frozen_before_the_fix_are_rebased_and_a_second_run_writes_nothing(
    session,
):
    user, _shop, sid = await learn._series_shop(session, uplift=learn.UPLIFT)
    old = await _frozen_card(
        session, sid, user, datetime(2026, 10, 1, 9),
        frozen_core={"cost_total": "10"}, current_core={"cost_total": "10", "campaign_spend": "90"},
    )  # fmt: skip
    done = await _frozen_card(
        session, sid, user, datetime(2026, 10, 2, 9),
        frozen_core={"campaign_spend": "70"}, current_core={"campaign_spend": "75"},
    )  # fmt: skip
    plain = await _frozen_card(
        session, sid, user, datetime(2026, 10, 3, 9),
        frozen_core={"cost_total": "5"}, current_core={"cost_total": "5", "campaign_spend": None},
    )  # fmt: skip
    assert await result_store.rebase_frozen(session, sid) == 1
    frozen = (await _meta(session, old))[result_store.AT_APPROVAL]
    assert frozen["core"]["campaign_spend"] == "90"  # only the whole spend is taken
    assert frozen["core"]["cost_total"] == "10" and frozen["forecast"] == {"keep": 1}
    assert (await _meta(session, done))[result_store.AT_APPROVAL]["core"]["campaign_spend"] == "70"
    assert "campaign_spend" not in (await _meta(session, plain))[result_store.AT_APPROVAL]["core"]
    assert await result_store.rebase_frozen(session, sid) == 0  # idempotent


async def _close_set(session, sid, cid, status) -> None:
    """Close the card's change set (its proposal stays ``executed``, as in production)."""
    sets = [
        cs
        for cs in await change_sets.sets_for(session, sid)
        if str(cid) in [str(c) for c in cs.card_ids or []]
    ]
    assert sets, "mark_executed should have opened a change set"
    for cs in sets:
        cs.status = status
    await session.flush()


async def _closed_vs_live(session, status):
    user, _shop, sid = await learn._series_shop(session, uplift=learn.UPLIFT)
    done = await _frozen_card(
        session, sid, user, datetime(2026, 10, 1, 9),
        frozen_core={"cost_total": "10"}, current_core={"campaign_spend": "90"},
    )  # fmt: skip
    live = await _frozen_card(
        session, sid, user, datetime(2026, 10, 2, 9),
        frozen_core={"cost_total": "10"}, current_core={"campaign_spend": "80"},
    )  # fmt: skip
    await _close_set(session, sid, done, status)
    row = await session.scalar(select(ShopProposal).where(ShopProposal.id == done))
    assert row.status == "executed"  # the proposal never turns "measured"
    return sid, done, live


async def test_a_card_with_a_done_change_set_is_never_rebased_but_a_running_one_is(session):
    sid, done, live = await _closed_vs_live(session, change_sets.SET_DONE)
    before = (await _meta(session, done))[result_store.AT_APPROVAL]
    assert await result_store.rebase_frozen(session, sid) == 1
    assert (await _meta(session, done))[result_store.AT_APPROVAL] == before  # byte for byte
    assert (await _meta(session, live))[result_store.AT_APPROVAL]["core"]["campaign_spend"] == "80"
    assert await result_store.rebase_frozen(session, sid) == 0


async def test_a_reopened_change_set_is_rebased_again_once(session):
    sid, done, _live = await _closed_vs_live(session, change_sets.SET_DONE)
    before = (await _meta(session, done))[result_store.AT_APPROVAL]
    assert await result_store.rebase_frozen(session, sid) == 1  # only the running card
    assert (await _meta(session, done))[result_store.AT_APPROVAL] == before  # closed: untouched
    for cs in await change_sets.sets_for(session, sid):
        if str(done) in [str(c) for c in cs.card_ids or []]:
            change_sets._reopen(  # what _withdraw_stale / a new execution does
                cs, str(done), [], executed_at=learn.NOW, now=learn.NOW
            )
    await session.flush()
    assert await result_store.rebase_frozen(session, sid) == 1  # measuring again: written once
    assert (await _meta(session, done))[result_store.AT_APPROVAL]["core"]["campaign_spend"] == "90"
    assert await result_store.rebase_frozen(session, sid) == 0  # idempotent


async def test_a_card_with_a_cut_change_set_is_never_rebased(session):
    sid, done, live = await _closed_vs_live(session, change_sets.SET_CUT)
    before = (await _meta(session, done))[result_store.AT_APPROVAL]
    assert await result_store.rebase_frozen(session, sid) == 1
    assert (await _meta(session, done))[result_store.AT_APPROVAL] == before
    assert (await _meta(session, live))[result_store.AT_APPROVAL]["core"]["campaign_spend"] == "80"


async def test_a_card_with_no_change_set_is_rebased(session):
    user, _shop, sid = await learn._series_shop(session, uplift=learn.UPLIFT)
    cid = await _frozen_card(
        session, sid, user, datetime(2026, 10, 1, 9),
        frozen_core={}, current_core={"campaign_spend": "9"},
    )  # fmt: skip
    for cs in await change_sets.sets_for(session, sid):
        await session.delete(cs)
    await session.flush()
    assert not await change_sets.sets_for(session, sid)
    assert await result_store.rebase_frozen(session, sid) == 1
    assert (await _meta(session, cid))[result_store.AT_APPROVAL]["core"]["campaign_spend"] == "9"


async def test_the_rebase_is_budgeted_per_run(session):
    user, _shop, sid = await learn._series_shop(session, uplift=learn.UPLIFT)
    for i in range(3):
        await _frozen_card(
            session, sid, user, datetime(2026, 10, 1 + i, 9),
            frozen_core={}, current_core={"campaign_spend": "9"},
        )  # fmt: skip
    assert await result_store.rebase_frozen(session, sid, limit=2) == 2
    assert await result_store.rebase_frozen(session, sid, limit=2) == 1
    assert await result_store.rebase_frozen(session, sid, limit=2) == 0


async def test_a_card_with_unreadable_metadata_is_skipped_never_raised(session):
    user, _shop, sid = await learn._series_shop(session, uplift=learn.UPLIFT)
    bad = await _card_on(session, sid, user, datetime(2026, 10, 1, 9))
    meta = await _meta(session, bad)
    meta[result_store.AT_APPROVAL] = "not a result"
    await _set_meta(session, bad, meta)
    good = await _frozen_card(
        session, sid, user, datetime(2026, 10, 2, 9),
        frozen_core={}, current_core={"campaign_spend": "9"},
    )  # fmt: skip
    assert await result_store.rebase_frozen(session, sid) == 1
    assert (await _meta(session, good))[result_store.AT_APPROVAL]["core"]["campaign_spend"] == "9"


async def test_the_daily_learning_job_runs_the_rebase(session):
    user, _shop, sid = await learn._series_shop(session, uplift=learn.UPLIFT)
    cid = await _frozen_card(
        session, sid, user, datetime(2026, 10, 1, 9),
        frozen_core={}, current_core={"campaign_spend": "9"},
    )  # fmt: skip
    before = await _meta(session, cid)
    assert "campaign_spend" not in before[result_store.AT_APPROVAL]["core"]
    report = await measure.run_learning(session, sid, now=learn.NOW)
    assert not report.failures.by_step.get("rebase_frozen_results")
    after = await _meta(session, cid)
    assert after[result_store.AT_APPROVAL]["core"]["campaign_spend"] == "9"
    assert after[result_store.AT_APPROVAL]["forecast"] == {"keep": 1}  # nothing else moved
    assert await result_store.rebase_frozen(session, sid) == 0


# ------------------------------------------------ a closed group keeps each member's own figure

PRIMARY = {
    "state": "measured", "label": "Đo xong sau 14 ngày", "group": {"from": "2026-11-12"},
    "actual": {"from": "2026-11-12", "base_to": "2026-11-11", "days": 14},
    "ads_actual": [{"from": "2026-11-12"}],
}  # fmt: skip


def test_a_later_member_keeps_its_own_figure_when_the_group_closes():
    own = {
        "actual": {"from": "2026-11-14", "base_to": "2026-11-13", "days": 7},
        "reset_card_ids": ["x"],
    }
    got = measure.member_result(PRIMARY, own)
    assert got["actual"] == own["actual"] and got["reset_card_ids"] == ["x"]
    assert got["group"] == PRIMARY["group"] and got["state"] == "measured"
    assert "ads_actual" not in got  # the primary's campaign days are not the member's


def test_a_member_with_no_figure_of_its_own_gets_none_from_the_primary():
    got = measure.member_result(PRIMARY, {"state": "running"})
    assert "actual" not in got and "ads_actual" not in got and got["group"] == PRIMARY["group"]
    assert measure.member_result(PRIMARY, None).get("actual") is None


def test_a_member_with_the_same_start_and_another_window_keeps_its_days():
    own = {"actual": {"from": "2026-11-12", "base_to": "2026-11-11", "days": 7}}
    assert measure.member_result(PRIMARY, own)["actual"]["days"] == 7
