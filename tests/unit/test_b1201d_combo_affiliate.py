"""b1201d-t3 (owner decision #270, 2026-12-01): Combo Khuyến Mãi and affiliate commission cards
do not start Đo lường at "Đã làm". They start at the FIRST saved Juli Connector reading that
shows the new setting; ambiguous or absent = unconfirmed (shown, no figure, no verdict, no
learning). SQLite; made-up readings."""

from __future__ import annotations

import uuid
from datetime import date, datetime

import pytest
from sqlalchemy import select

from juli_backend.models.card_events import EVENT_VERIFIED
from juli_backend.models.platform_data import PlatformPromotion
from juli_backend.models.shopee_fill import ShopeeFillJob
from juli_backend.services import shopee_recommendations as reco
from juli_backend.services.card_events import verification as readback
from juli_backend.services.shopee_recommendations import (
    change_sets,
    fill_queue,
    revert_fill,
    service,
    store,
)
from juli_backend.services.shopee_recommendations import verification as clock
from tests.support.builders import make_shop, make_user
from tests.support.shopee_analytics import _src
from tests.unit import test_b1201d_do_luong as do_luong
from tests.unit import test_p100_execution_state as p100
from tests.unit import test_shopee_reco_learning as learn
from tests.unit.test_b1201d_saved_readings import ITEM, at, ev, post, saved

shop = p100.shop
_every_result_is_clean = do_luong._every_result_is_clean

#: the card was marked "Đã làm" on 10/11 03:00 UTC
DONE = at(10)
NAME = "Combo thử 1"
OTHER_ITEM = "1002"
TIERS = [{"qty": 2, "value": 5}, {"qty": 3, "value": 10}]
#: what the executed change of a ``bundle_deal`` card carries (``bundle_tiers`` evaluator)
EXPECTED = {
    "Loại Combo": "Giảm theo %",
    "tiers": [{"units": 2, "value": 5}, {"units": 3, "value": 10}],
}
BY_NAME = {"item_id": ITEM, "item_ids": [ITEM], "combo_name": NAME}
#: what Juli filled into Shopee's combo form (``fill_queue._combo_payload``)
FILLED = {
    "name": NAME,
    "starts_at": "00:00 11-11-2026",
    "ends_at": "23:59 30-11-2026",
    "discount_type": "pct",
    "tiers": TIERS,
    "product_ids": [ITEM],
}


@pytest.fixture
async def sid(session):
    user = await make_user(session)
    return (await make_shop(session, user, platform="shopee")).id


def combo(
    session,
    sid,
    when: datetime,
    combo_id: int,
    *,
    name: str = NAME,
    tiers: list | None = TIERS,
    starts: datetime = datetime(2026, 11, 11),
    ends: datetime = datetime(2026, 11, 30, 23, 59),
    status: str = "2",
    products: int = 1,
    source: str = "extension",
):
    """One combo as the Connector's combos reader saves it (``combo_settings``)."""
    extra: dict = {"combo_id": combo_id, "product_count": products}
    if tiers is not None:
        extra |= {"discount_type": "pct", "tiers": tiers}
    session.add(
        PlatformPromotion(
            shop_id=sid,
            promo_type="bundle",
            program_name=name,
            starts_at=starts,
            ends_at=ends,
            ordinal=combo_id % 1000,
            period_start=when.date(),
            period_end=when.date(),
            order_type="none",
            status=status,
            extra=extra,
            **{**_src(), "source": source, "captured_at": when},
        )
    )


async def combo_of(
    session, sid, target=BY_NAME, *, imported=False, card=None, filled=FILLED, expected=EXPECTED,
    kind="bundle_deal",
):  # fmt: skip
    await session.flush()
    return await clock.resolve(
        session,
        sid,
        change_kind=kind,
        target=target,
        expected=expected,
        executed_at=datetime(2026, 11, 10) if imported else DONE,
        imported=imported,
        card=card,
        filled=filled,
    )


# ------------------------------------------------------------------------- T3-2: combos


@pytest.mark.parametrize("kind", ["bundle_deal", "combo_multi", "combo"])
def test_a_combo_does_not_start_at_da_lam(kind):
    got = clock.clock_of([ev("executed", DONE, change=kind)], {})
    assert (got.start, got.how, got.learns) == (None, clock.HOW_UNCONFIRMED, False)


@pytest.mark.parametrize("kind", ["bundle_deal", "affiliate_commission"])
def test_a_confirmed_combo_or_commission_starts_at_the_reading_and_learns(kind):
    got = clock.clock_of([ev("executed", DONE, change=kind)], saved(when=at(14)))
    assert (got.start, got.how, got.learns) == (at(14), clock.HOW_SAVED, True)


async def test_a_combo_confirmed_later_than_da_lam_starts_at_that_reading(session, sid):
    combo(session, sid, at(12), 7001)
    combo(session, sid, at(15), 7001)
    got = await combo_of(session, sid)
    assert (got.state, got.at) == (clock.STATE_FOUND, at(12))


async def test_a_combo_never_read_is_unconfirmed(session, sid):
    got = await combo_of(session, sid)
    assert (got.state, got.reason, got.at) == (clock.STATE_NONE, "no_matching_reading", None)


async def test_two_combos_of_the_same_name_are_ambiguous(session, sid):
    combo(session, sid, at(12), 7001)
    combo(session, sid, at(12), 7002, tiers=[{"qty": 2, "value": 1}])
    got = await combo_of(session, sid)
    assert (got.state, got.reason, got.at) == (clock.STATE_AMBIGUOUS, "same_name_twice", None)


async def test_two_matching_combos_of_the_same_name_are_ambiguous(session, sid):
    combo(session, sid, at(12), 7001)
    combo(session, sid, at(12), 7002)
    got = await combo_of(session, sid)
    assert (got.state, got.at) == (clock.STATE_AMBIGUOUS, None)


async def test_an_ended_combo_of_the_same_name_does_not_block_the_new_one(session, sid):
    combo(session, sid, at(12), 6000, tiers=None, status="3", ends=datetime(2026, 11, 1))
    combo(session, sid, at(12), 7001)
    got = await combo_of(session, sid)
    assert (got.state, got.at) == (clock.STATE_FOUND, at(12))


async def test_a_combo_that_already_existed_before_is_ambiguous(session, sid):
    combo(session, sid, at(8), 7001)
    combo(session, sid, at(12), 7001)
    got = await combo_of(session, sid)
    assert (got.state, got.reason, got.at) == (clock.STATE_AMBIGUOUS, "matched_before", None)


async def test_a_combo_named_by_its_id_that_already_existed_is_ambiguous(session, sid):
    combo(session, sid, at(8), 7001)
    combo(session, sid, at(12), 7001)
    got = await combo_of(session, sid, {"item_id": ITEM, "combo_id": "7001"})
    assert (got.state, got.reason) == (clock.STATE_AMBIGUOUS, "matched_before")


async def test_a_combo_named_by_its_id_is_read_on_that_id_only(session, sid):
    combo(session, sid, at(11), 7002)
    combo(session, sid, at(13), 7001, name="Tên khác")
    got = await combo_of(session, sid, {"item_id": ITEM, "combo_id": "7001"})
    assert (got.state, got.at) == (clock.STATE_FOUND, at(13))


@pytest.mark.parametrize(
    "ended", [{"ends": datetime(2026, 11, 11, 5), "status": "2"}, {"status": "3"}]
)
async def test_a_combo_read_only_after_it_ended_does_not_confirm(session, sid, ended):
    combo(session, sid, at(20), 7001, **ended)
    got = await combo_of(session, sid, filled=None)
    assert (got.state, got.reason, got.at) == (clock.STATE_NONE, "combo_ended", None)


@pytest.mark.parametrize(
    "reading",
    [
        {"tiers": [{"qty": 2, "value": 5}, {"qty": 3, "value": 8}]},
        {"products": 3},
        {"starts": datetime(2026, 11, 12)},
        {"source": "file"},
        {"name": "Combo khác"},
    ],
)
async def test_a_combo_the_read_back_does_not_call_khop_does_not_confirm(session, sid, reading):
    combo(session, sid, at(12), 7001, **reading)
    got = await combo_of(session, sid)
    assert (got.state, got.at) == (clock.STATE_NONE, None)


async def test_a_combo_reading_without_tiers_is_unreadable_not_unseen(session, sid):
    combo(session, sid, at(12), 7001, tiers=None)
    got = await combo_of(session, sid)
    assert (got.state, got.reason) == (clock.STATE_NONE, "setting_not_readable")
    combo(session, sid, at(14), 7001)  # the detail is read later: still searched, and found
    got = await combo_of(session, sid)
    assert (got.state, got.at) == (clock.STATE_FOUND, at(14))


async def test_an_older_event_without_a_name_is_identified_by_what_juli_filled(session, sid):
    combo(session, sid, at(12), 7001)
    got = await combo_of(session, sid, {"item_id": ITEM, "item_ids": [ITEM]})
    assert (got.state, got.at) == (clock.STATE_FOUND, at(12))


async def test_a_card_without_a_fill_job_is_compared_on_its_own_tiers(session, sid):
    """Done by hand: no filled form, so no run times to compare -- tiers and products only."""
    combo(session, sid, at(12), 7001, starts=datetime(2026, 11, 12, 9, 30))
    got = await combo_of(session, sid, filled=None)
    assert (got.state, got.at) == (clock.STATE_FOUND, at(12))


async def test_a_legacy_multi_product_combo_has_no_comparable_setting(session, sid):
    combo(session, sid, at(12), 7001)
    got = await combo_of(
        session,
        sid,
        filled={},
        kind="combo_multi",
        expected={"Sản phẩm trong combo": "A x1 + B x1", "Mức giảm": "10 %"},
    )
    assert (got.state, got.reason) == (clock.STATE_NONE, "setting_not_readable")


IMPORTED = {"item_id": ITEM, "item_ids": [ITEM]}


def starting(day: int) -> dict:
    return {"inputs": {"start": f"2026-11-{day:02d}", "discount_type": "pct"}}


async def test_an_imported_combo_starts_at_the_first_reading_of_the_cards_own_combo(session, sid):
    combo(session, sid, at(8), 7001, name="Tên đặt tay", starts=datetime(2026, 11, 11))
    combo(session, sid, at(12), 7001, name="Tên đặt tay", starts=datetime(2026, 11, 11))
    got = await combo_of(session, sid, IMPORTED, imported=True, card=starting(10), filled=FILLED)
    # created ahead of its first day, so read before the recorded date; its times are not the
    # card's (an import's filled form was never saved on Shopee)
    assert (got.state, got.at) == (clock.STATE_FOUND, at(8))


async def test_an_imported_combo_older_than_the_card_is_not_the_cards(session, sid):
    combo(session, sid, at(8), 7001, starts=datetime(2026, 11, 1))
    combo(session, sid, at(12), 7001, starts=datetime(2026, 11, 1))
    got = await combo_of(session, sid, IMPORTED, imported=True, card=starting(10), filled=None)
    assert (got.state, got.reason) == (clock.STATE_AMBIGUOUS, "matched_before")


async def test_two_combos_with_an_imported_cards_settings_are_ambiguous(session, sid):
    combo(session, sid, at(12), 7001, name="A")
    combo(session, sid, at(12), 7002, name="B")
    got = await combo_of(session, sid, IMPORTED, imported=True, card=starting(11), filled=None)
    assert (got.state, got.reason) == (clock.STATE_AMBIGUOUS, "several_combos_match")


async def test_an_imported_combo_with_no_name_id_or_start_date_cannot_be_identified(session, sid):
    combo(session, sid, at(12), 7001)
    got = await combo_of(session, sid, IMPORTED, imported=True, card={}, filled=None)
    assert (got.state, got.reason) == (clock.STATE_AMBIGUOUS, "combo_not_identified")


# ------------------------------------------------------------------ T3-3: affiliate commission

COMMISSION = {"commission_pct": 12.0}


def rates(*rows: tuple[str, float | None]) -> list[dict]:
    """``item_catalog`` rows; ``None`` = the post does not read the commission (the products
    reader's daily list never does)."""
    out = []
    for item, pct in rows:
        row: dict = {"item_id": item, "variation_id": "", "item_name": "x"}
        if pct is not None:
            row["commission_pct"] = pct
        out.append(row)
    return out


async def commission_of(session, sid, *, card=None, imported=False, cursor=None):
    await session.flush()
    return await clock.resolve(
        session,
        sid,
        change_kind="affiliate_commission",
        target={"item_id": ITEM},
        expected=COMMISSION,
        executed_at=datetime(2026, 11, 10) if imported else DONE,
        imported=imported,
        card=card,
        cursor=cursor,
    )


def test_a_commission_change_does_not_start_at_da_lam():
    got = clock.clock_of([ev("executed", DONE, change="affiliate_commission")], {})
    assert (got.start, got.how, got.learns) == (None, clock.HOW_UNCONFIRMED, False)


@pytest.mark.parametrize("imported", [False, True])
async def test_commission_starts_at_the_first_saved_reading_of_the_new_percent(
    session, sid, imported
):
    post(session, sid, "item_catalog", at(8), rates((ITEM, 8)))
    post(session, sid, "item_catalog", at(11), rates((ITEM, 8)))
    post(session, sid, "item_catalog", at(13), rates((ITEM, "12.00")))
    post(session, sid, "item_catalog", at(15), rates((ITEM, 5)))
    got = await commission_of(session, sid, imported=imported)
    assert (got.state, got.at) == (clock.STATE_FOUND, at(13))


async def test_commission_old_value_also_matching_is_ambiguous(session, sid):
    post(session, sid, "item_catalog", at(8), rates((ITEM, 12)))
    post(session, sid, "item_catalog", at(12), rates((ITEM, 12)))
    got = await commission_of(session, sid)
    assert (got.state, got.reason, got.at) == (clock.STATE_AMBIGUOUS, "matched_before", None)


async def test_a_card_whose_old_percent_equals_the_new_one_is_ambiguous(session, sid):
    post(session, sid, "item_catalog", at(12), rates((ITEM, 12)))
    card = {"change": {"before": {"commission_pct": 12}}}
    got = await commission_of(session, sid, card=card)
    assert (got.state, got.reason) == (clock.STATE_AMBIGUOUS, "matched_before")


async def test_a_post_that_does_not_read_the_commission_says_nothing(session, sid):
    """Neither "old value" before nor "still the old one" after: it is skipped."""
    post(session, sid, "item_catalog", at(8), rates((ITEM, 8)))
    post(session, sid, "item_catalog", at(9), rates((ITEM, None)))
    post(session, sid, "item_catalog", at(11), rates((ITEM, None)))
    got = await commission_of(session, sid)
    assert (got.state, got.reason) == (clock.STATE_NONE, "no_matching_reading")
    post(session, sid, "item_catalog", at(13), rates((ITEM, 12)))
    later = await commission_of(session, sid, cursor=got.cursor)
    assert (later.state, later.at) == (clock.STATE_FOUND, at(13))


async def test_an_unreadable_commission_is_never_reported_not_seen(session, shop):
    seeded, ids = shop
    await do_luong._executed(
        session,
        seeded,
        ids[2],
        change="affiliate_commission",
    )
    counts = await readback.verify_shop(session, seeded.shop_id, datetime(2026, 11, 20))
    assert (counts.checked, counts.not_seen, counts.mismatch) == (0, 0, 0)


@pytest.mark.parametrize("reading", [(ITEM, 11.9), (OTHER_ITEM, 12)])
async def test_another_percent_or_product_does_not_confirm(session, sid, reading):
    post(session, sid, "item_catalog", at(12), rates(reading))
    got = await commission_of(session, sid)
    assert (got.state, got.at) == (clock.STATE_NONE, None)


async def test_a_file_import_is_not_a_connector_commission_reading(session, sid):
    post(session, sid, "item_catalog", at(12), rates((ITEM, 12)), source="file")
    got = await commission_of(session, sid)
    assert got.state == clock.STATE_NONE


def two_targets() -> dict:
    return {
        "targets": [
            {"id": i, "kind": "item", "ok": True, "variant": {"inputs": {"commission_pct": 12}}}
            for i in (ITEM, OTHER_ITEM)
        ]
    }


async def test_a_card_over_several_products_waits_for_every_one(session, sid):
    """The executed change names the first product only; the card changed them all."""
    post(session, sid, "item_catalog", at(11), rates((ITEM, 12), (OTHER_ITEM, 8)))
    got = await commission_of(session, sid, card=two_targets())
    assert (got.state, got.at, got.cursor) == (clock.STATE_NONE, None, None)
    post(session, sid, "item_catalog", at(14), rates((OTHER_ITEM, 12)))
    got = await commission_of(session, sid, card=two_targets())
    assert (got.state, got.at) == (clock.STATE_FOUND, at(14))


async def test_da_lam_queues_a_read_back_of_a_commission_change(session, shop, monkeypatch):
    """Without it no post-save commission reading exists: the open campaign is only read by a
    job. The change names ``item_id``; the job asks for ``product_ids``."""
    spec = revert_fill._readback_of_change("affiliate_commission", {"item_id": ITEM})
    assert spec is not None
    assert (spec["target"], spec["key"]) == (
        {"product_ids": [ITEM]},
        f"readback:affiliate:{ITEM}",
    )
    assert spec["open_path"] == revert_fill.AFFILIATE_PATH
    assert revert_fill._readback_of_change("affiliate_commission", {}) is None

    monkeypatch.setenv(fill_queue.ENV_FLAG, "1")
    seeded, ids = shop
    await p100._approve(session, seeded, ids[2])
    await reco.mark_executed(session, seeded.shop_id, ids[2], now=p100.T0, user_id=seeded.user.id)
    await session.commit()
    jobs = list(
        await session.scalars(
            select(ShopeeFillJob).where(
                ShopeeFillJob.proposal_id == ids[2],
                ShopeeFillJob.target_key.like(f"{fill_queue.READBACK_PREFIX}affiliate:%"),
            )
        )
    )
    (job,) = jobs
    assert job.payload["target"]["product_ids"]


# --------------------------------------------------------------------------- T3-4: other kinds


def test_every_kind_the_connector_reads_back_follows_the_one_rule():
    with_reader = {
        *readback.CHANGE_KINDS,
        *revert_fill.COMBO_CHANGE_KINDS,
        *fill_queue.READBACK_OF_KIND,
    }
    assert sorted(k for k in with_reader if not clock.confirmable(k)) == []


@pytest.mark.parametrize(
    "kind",
    [
        "ads_purpose",
        "ads_pause",
        "ads_keywords",
        "ads_new_campaign",
        "ads_add_product",
        "ads_remove_product",
        "flash_sale",
        "program_registration",
        "add_on",
        "gift",
        "variation_set",
        "affiliate_target_campaign",
        "affiliate_sample",
        "affiliate_invite",
        "keyword",
        "listing_combo",
    ],
)
def test_a_kind_the_connector_cannot_read_keeps_da_lam(kind):
    assert revert_fill._readback_of_change(kind, {"item_id": ITEM, "name": "x"}) is None
    got = clock.clock_of([ev("executed", DONE, change=kind)], {})
    assert (got.start, got.how) == (DONE, clock.HOW_EXECUTED)


def test_a_pending_read_back_beside_an_unconfirmed_combo_is_still_pending():
    events = [
        ev("executed", DONE, ref="a", change="bundle_deal"),
        ev("executed", DONE, ref="b", change="title"),
    ]
    assert clock.clock_of(events, {}).how == clock.HOW_WAITING
    done = clock.clock_of([*events, ev(EVENT_VERIFIED, at(11), ref="b")], saved("a", when=at(14)))
    assert (done.start, done.learns) == (at(14), True)


def test_an_unnamed_read_back_outcome_never_counts_for_a_combo():
    events = [
        ev("executed", DONE, ref="a", change="bundle_deal"),
        ev("executed", at(10, 4), ref="b", change="title"),
        clock.Event(EVENT_VERIFIED, at(11), "verified:?", {}),
    ]
    got = clock.clock_of(events, saved("a", when=at(14)))
    assert got.start == at(14)


# ------------------------------------------------------------- T3-5: one clock, every reader


async def _combo_card(session, shop, *, imported=False):
    seeded, ids = shop
    extra = {"readback": False, "imported": True} if imported else {}
    ref = await do_luong._executed(session, seeded, ids[1], change="bundle_deal", **extra)
    return seeded, ids[1], ref


async def test_an_unconfirmed_combo_is_listed_with_dashes(session, shop):
    seeded, cid, _ref = await _combo_card(session, shop)
    await do_luong._stale_figures(session, seeded, cid)
    row = await do_luong._row(session, seeded, cid)
    do_luong._unmeasured(row)
    # not "still being read back": it is in Đo lường, not in Thực hiện
    assert (await service.verification_states(session, seeded.shop_id, [cid])) == {}


async def test_the_daily_search_confirms_a_combo_from_the_filled_form(session, shop):
    seeded, cid, _ref = await _combo_card(session, shop)
    event = await _as_change(
        session, cid, {"change_kind": "bundle_deal", "target": BY_NAME, "expected": EXPECTED}
    )
    session.add(
        ShopeeFillJob(
            id=uuid.uuid4(), shop_id=seeded.shop_id, proposal_id=cid, kind="combo",
            target={"product_ids": [ITEM]}, target_key=f"combo:{ITEM}", seq=90, version=9,
            payload=FILLED, status="saved", created_at=DONE, updated_at=DONE,
        )
    )  # fmt: skip
    # an older, ended combo of the same name does not stand in the way
    combo(session, seeded.shop_id, datetime(2026, 11, 10, 7), 7000, tiers=None, status="3")
    combo(session, seeded.shop_id, datetime(2026, 11, 13, 4), 7001)
    await session.commit()
    assert await clock.confirm_saved_readings(session, seeded.shop_id) == 1
    got = (await clock.clocks(session, seeded.shop_id, [cid]))[cid]
    assert (got.day, got.how) == (date(2026, 11, 13), clock.HOW_SAVED)
    row = await do_luong._row(session, seeded, cid, now=datetime(2026, 11, 15, 8))
    assert (row["started"], row["days_measured"]) == ("2026-11-13", 2)
    meta = await store.card_meta(session, seeded.shop_id, cid)
    assert meta[clock.META_KEY][event.dedup_key]["state"] == clock.STATE_FOUND


async def _as_change(session, cid, change, **extra):
    from juli_backend.models.card_events import CardEvent

    event = (
        await session.scalars(
            select(CardEvent).where(CardEvent.card_id == cid, CardEvent.event_type == "executed")
        )
    ).one()
    event.payload = {**event.payload, "change": change, **extra}
    await session.commit()
    return event


@pytest.mark.parametrize("kind", ["bundle_deal", "affiliate_commission"])
async def test_figures_read_from_da_lam_are_withdrawn_then_remeasured_from_the_reading(
    session, kind
):
    """The measuring job, the running Thực tế and learning read the same start."""
    user, _shop, sid = await learn._series_shop(session, uplift=learn.UPLIFT)
    cid, _card = await learn._executed_card(session, sid, user)
    await do_luong._run(session, sid)  # the old rule: read and learned from "Đã làm"
    (cs,) = await change_sets.sets_for(session, sid)
    assert cs.status == change_sets.SET_DONE
    assert len(await store.load_observations(session, sid)) == 1

    if kind == "bundle_deal":
        change = {"change_kind": kind, "target": BY_NAME, "expected": EXPECTED}
    else:
        change = {"change_kind": kind, "target": {"item_id": ITEM}, "expected": COMMISSION}
    event = await _as_change(session, cid, change)
    event.occurred_at = datetime(2026, 10, 1, 3)
    await session.commit()
    report = await do_luong._run(session, sid)
    await session.refresh(cs)
    assert cs.status == change_sets.SET_MEASURING and not cs.result
    assert report.observations_total == 0 and await store.load_observations(session, sid) == []

    seen = datetime(2026, 10, 5, 4)
    if kind == "bundle_deal":
        combo(
            session, sid, seen, 7001, starts=datetime(2026, 10, 5),
            ends=datetime(2026, 10, 30), tiers=TIERS,
        )  # fmt: skip
    else:
        post(session, sid, "item_catalog", seen, rates((ITEM, 12)))
    await session.commit()
    report = await do_luong._run(session, sid)
    await session.refresh(cs)
    assert cs.status == change_sets.SET_DONE
    new = (await do_luong._finals(session, cid))[-1]
    assert (new.occurred_at.date(), new.payload["clock"]) == (date(2026, 10, 19), clock.HOW_SAVED)
    assert cs.result["measurement"]["window"]["from"] == "2026-10-06"
    assert report.observations_total == 1
