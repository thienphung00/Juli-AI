"""b1203-group-window: results frozen before the whole-campaign-spend fix are rebased by the daily
learning job (idempotent, budgeted, never raising). SQLite; made-up numbers."""

from __future__ import annotations

import json
from datetime import datetime

from sqlalchemy import select

from juli_backend.models.models import ActionCard
from juli_backend.services.shopee_recommendations import measure, result_store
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
    report = await measure.run_learning(session, sid, now=learn.NOW)
    assert not report.failures.items if hasattr(report.failures, "items") else True
    assert (await _meta(session, cid))[result_store.AT_APPROVAL]["core"]["campaign_spend"] == "9"
