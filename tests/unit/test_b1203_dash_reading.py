"""Batch 4 slice 2 part A (owner #308). An "ambiguous" title / cover change (no later reading can
prove it) starts Đo lường at its "Đã làm" time, flagged unproven in the data (no screen text);
an imported combo gets its read-back job queued by itself. SQLite; made-up readings."""

from __future__ import annotations

from datetime import datetime

import pytest
from sqlalchemy import select

from juli_backend.models.shopee_fill import ShopeeFillJob
from juli_backend.services.shopee_recommendations import (
    fill_queue,
    revert_fill,
    store,
)
from juli_backend.services.shopee_recommendations import verification as clock
from tests.unit import test_b1201d_do_luong as do_luong
from tests.unit import test_p100_execution_state as p100
from tests.unit.test_b1201d_saved_readings import RECORDED, at, ev, saved

shop = p100.shop
AMBIGUOUS = saved(state=clock.STATE_AMBIGUOUS, when=None)


# -------------------------------------------------------------------------- the clock (pure)


@pytest.mark.parametrize("kind", ["title", "images"])
def test_an_ambiguous_import_starts_at_da_lam_unproven_and_never_learns(kind):
    got = clock.clock_of([ev("executed", RECORDED, change=kind, readback=False)], AMBIGUOUS)
    assert (got.start, got.how, got.learns, got.unproven) == (
        RECORDED,
        clock.HOW_UNPROVEN,
        False,
        True,
    )


def test_a_found_reading_is_proven_and_still_wins():
    events = [ev("executed", RECORDED, change="title", readback=False)]
    got = clock.clock_of(events, saved(when=at(14)))
    assert (got.start, got.how, got.learns, got.unproven) == (at(14), clock.HOW_SAVED, True, False)


@pytest.mark.parametrize("kind", ["price", "stock", "daily_budget", "voucher", "bundle_deal"])
def test_an_ambiguous_change_of_another_kind_stays_unconfirmed(kind):
    got = clock.clock_of([ev("executed", RECORDED, change=kind, readback=False)], AMBIGUOUS)
    assert (got.start, got.how, got.unproven) == (None, clock.HOW_UNCONFIRMED, False)


def test_an_ambiguous_title_whose_read_back_failed_stays_unconfirmed():
    events = [ev("executed", at(10), change="title"), ev("mismatch", at(12))]
    got = clock.clock_of(events, AMBIGUOUS)
    assert (got.start, got.how, got.unproven) == (None, clock.HOW_FAILED, False)


def test_an_answer_of_an_older_rule_does_not_start_the_card():
    stale = {clock.META_KEY: {"r1": {"state": clock.STATE_AMBIGUOUS, "rule": clock.RULE - 1}}}
    got = clock.clock_of([ev("executed", RECORDED, change="title", readback=False)], stale)
    assert (got.start, got.unproven) == (None, False)


def test_an_unproven_change_beside_a_proven_one_starts_at_the_latest():
    events = [
        ev("executed", at(10), ref="a", change="title", readback=False),
        ev("executed", at(10), ref="b", change="price"),
        ev("verified", at(13), ref="b"),
    ]
    got = clock.clock_of(events, saved(ref="a", state=clock.STATE_AMBIGUOUS, when=None))
    assert (got.start, got.unproven, got.learns) == (at(13), True, False)


# ----------------------------------------------------------------- what the seller view returns


async def _ambiguous(session, seeded, card_id, kind):
    ref = await do_luong._executed(session, seeded, card_id, change=kind, readback=False)
    await store.set_meta(
        session,
        seeded.shop_id,
        card_id,
        {clock.META_KEY: {ref: {"state": clock.STATE_AMBIGUOUS, "reason": "matched_before",
                                "at": None, "rule": clock.RULE}}},
    )  # fmt: skip
    await session.commit()
    return ref


@pytest.mark.parametrize("kind", ["title", "images"])
async def test_the_seller_row_of_an_ambiguous_change_starts_at_da_lam_and_says_unproven(
    session, shop, kind
):
    seeded, ids = shop
    await _ambiguous(session, seeded, ids[1], kind)
    row = await do_luong._row(session, seeded, ids[1], now=datetime(2026, 11, 14, 8))
    assert (row["started"], row["start_unproven"]) == ("2026-11-10", True)
    assert row["days_measured"] == 4
    assert (row["verdict"], row["done"]) == (do_luong.es.VERDICT_RUNNING, False)
    # no sentence for the screen: the row carries data only, no text about the doubt
    assert not [v for v in row.values() if isinstance(v, str) and "ambiguous" in v.lower()]


async def test_the_seller_row_of_other_cards_is_not_flagged(session, shop):
    seeded, ids = shop
    await do_luong._executed(session, seeded, ids[1], change="daily_budget", readback=False)
    unconfirmed = await do_luong._row(session, seeded, ids[1])
    do_luong._unmeasured(unconfirmed)
    assert unconfirmed["start_unproven"] is False
    await do_luong._executed(session, seeded, ids[2], change="add_on", readback=False)
    row = await do_luong._row(session, seeded, ids[2])
    assert (row["started"], row["start_unproven"]) == ("2026-11-10", False)


async def test_a_proven_reading_replaces_the_unproven_start(session, shop):
    seeded, ids = shop
    ref = await _ambiguous(session, seeded, ids[1], "title")
    await do_luong._saved_at(session, seeded, ids[1], ref, datetime(2026, 11, 13, 4))
    row = await do_luong._row(session, seeded, ids[1], now=datetime(2026, 11, 14, 8))
    assert (row["started"], row["start_unproven"]) == ("2026-11-13", False)


# ---------------------------------------------------- an imported combo gets its read-back job


async def _jobs(session, card_id):
    return list(
        await session.scalars(
            select(ShopeeFillJob).where(
                ShopeeFillJob.proposal_id == card_id,
                ShopeeFillJob.kind == revert_fill.KIND_READBACK,
            )
        )
    )


async def test_an_imported_combo_with_no_name_or_id_still_gets_a_read_back_job(
    session, shop, monkeypatch
):
    monkeypatch.setenv(fill_queue.ENV_FLAG, "1")
    seeded, ids = shop
    await do_luong._executed(session, seeded, ids[1], change="bundle_deal", readback=False)
    queued = await revert_fill.queue_readback_after_executed(
        session, seeded.shop_id, ids[1], now=p100.T0
    )
    await session.commit()
    (job,) = await _jobs(session, ids[1])
    assert len(queued) == 1 and job.status == "queued"
    assert job.payload["datasets"] == [revert_fill.DATASET_COMBOS]
    assert job.payload["open_path"] == revert_fill.COMBO_LIST_PATH
    assert job.target["combo_name"]
    # a second "Đã làm" pass keeps the one job
    await revert_fill.queue_readback_after_executed(session, seeded.shop_id, ids[1], now=p100.T0)
    await session.commit()
    assert len(await _jobs(session, ids[1])) == 1


async def test_a_named_combo_keeps_its_own_name_and_a_title_import_needs_no_job(
    session, shop, monkeypatch
):
    monkeypatch.setenv(fill_queue.ENV_FLAG, "1")
    seeded, ids = shop
    await do_luong._executed(session, seeded, ids[1], change="bundle_deal", readback=False)
    from tests.unit.test_b1201d_combo_affiliate import BY_NAME, EXPECTED, _as_change

    await _as_change(
        session, ids[1], {"change_kind": "bundle_deal", "target": BY_NAME, "expected": EXPECTED}
    )
    await revert_fill.queue_readback_after_executed(session, seeded.shop_id, ids[1], now=p100.T0)
    await session.commit()
    (job,) = await _jobs(session, ids[1])
    assert job.target["combo_name"] == BY_NAME["combo_name"]
