"""D413 / D375 (batch 9 t1g4): the native-schedule set and the fill payload's period. A native
kind's forward job is served before the card's planned start, so its payload start must BE the
planned start (never "now + 2 h"). Synthetic data only; SQLite for the served-job tests."""

from __future__ import annotations

from datetime import date, datetime, timedelta

from sqlalchemy import update

from juli_backend.models.shop_proposals import ShopProposal
from juli_backend.services.shop_proposals import lifecycle
from juli_backend.services.shopee_recommendations import fill_queue, kinds
from tests.unit import test_p97_fill_queue as fq
from tests.unit.test_shopee_reco_routes import NOW

shop = fq.shop
flag_on = fq._flag_on
_approve = fq._approve
_jobs = fq._jobs

#: the D413 capture (sc-native-schedule-2026-12-10): kinds whose Seller Centre form keeps a
#: future start and lists it as upcoming
CAPTURED_NATIVE = frozenset(
    {
        "product_discount",
        "bundle_deal",
        "add_on",
        "gift",
        "flash_sale",
        "min_spend_voucher",
        "review_voucher",
        "voucher_cap",
        "ads_new_campaign",
        "affiliate_target_campaign",
        "affiliate_invite",
    }
)
#: 10:00 on 08/10/2026 in Vietnam (NOW is 03:00 UTC)
START = date(2026, 10, 15)
END = date(2026, 10, 21)


def _shopee(day: date, hh: int = 0, mm: int = 0) -> str:
    return datetime(day.year, day.month, day.day, hh, mm).strftime("%H:%M %d-%m-%Y")


def _retime(job_kind: str, payload: dict, **kw) -> dict:
    args = {"planned_start": START, "planned_end": END, "chosen_end": None, "now": NOW}
    args.update(kw)
    return fill_queue.retime_for_planned_start(job_kind, payload, **args)


# ----------------------------------------------------------------------------- N1 / N5


def test_the_write_method_matrix_matches_the_capture_for_all_34_kinds():
    assert len(kinds.KINDS) == 34
    assert frozenset(kinds.NATIVE_SCHEDULE_KINDS) == CAPTURED_NATIVE
    for kind in kinds.KINDS:
        want = (
            lifecycle.METHOD_CONNECTOR_NATIVE
            if kind in CAPTURED_NATIVE
            else lifecycle.METHOD_CONNECTOR_NON_NATIVE
        )
        assert kinds.WRITE_METHODS[kind] == want, kind


def test_the_add_on_page_path_is_the_verified_capture_path():
    page = kinds.KINDS["add_on"].page
    assert page.path == "/portal/marketing/add-on-deal/create"
    assert page.verified is True
    assert kinds.KINDS["gift"].page.path == page.path


# ----------------------------------------------------------------------------- N2


def test_a_voucher_starts_at_the_planned_start_and_ends_at_the_planned_end():
    old = {
        "starts_at": _shopee(date(2026, 10, 8), 12),
        "ends_at": _shopee(date(2026, 10, 9), 11, 59),
    }
    out = _retime("voucher", old)
    assert out["starts_at"] == _shopee(START)
    assert out["ends_at"] == _shopee(END, 23, 59)


def test_the_sellers_chosen_end_is_kept_over_the_planned_end():
    out = _retime(
        "voucher",
        {"starts_at": _shopee(START), "ends_at": _shopee(date(2026, 10, 18), 23, 59)},
        chosen_end=date(2026, 10, 18),
    )
    assert out["ends_at"] == _shopee(date(2026, 10, 18), 23, 59)


def test_a_discount_programme_never_starts_before_the_next_full_hour():
    late = datetime(2026, 10, 14, 16, 45)  # 23:45 VN on 14/10, planned start 15/10
    out = _retime("product_discount", {"starts_at": "x", "ends_at": "y"}, now=late)
    assert out["starts_at"] == _shopee(START)  # next full hour = 00:00 on 15/10
    out = _retime(
        "product_discount", {"starts_at": "x", "ends_at": "y"}, now=late - timedelta(minutes=50)
    )
    assert out["starts_at"] == _shopee(START)


def test_a_voucher_is_raised_to_ten_minutes_ahead_when_the_start_is_that_close():
    late = datetime(2026, 10, 14, 16, 55)  # 23:55 VN on 14/10
    out = _retime("voucher", {"starts_at": "x", "ends_at": "y"}, now=late)
    assert out["starts_at"] == _shopee(START, 0, 5)


def test_combo_add_on_and_gift_are_raised_to_one_hour_ahead():
    late = datetime(2026, 10, 14, 16, 55)  # 23:55 VN on 14/10
    for job_kind in ("combo", "add_on", "gift"):
        out = _retime(job_kind, {"starts_at": "x", "ends_at": "y"}, now=late)
        assert out["starts_at"] == _shopee(START, 0, 55), job_kind
        assert out["ends_at"] == _shopee(END, 23, 59), job_kind


def test_a_sellers_own_hour_on_the_planned_day_is_kept():
    out = _retime("combo", {"starts_at": _shopee(START, 14, 30), "ends_at": _shopee(END, 23, 59)})
    assert out["starts_at"] == _shopee(START, 14, 30)


def test_a_flash_sale_slot_moves_to_the_planned_day_and_keeps_its_hour_and_label():
    slot = {
        "day": "2026-10-09",
        "label": "19:00:00 - 21:00:00",
        "starts_at": _shopee(date(2026, 10, 9), 19),
        "hours": 2,
    }
    out = _retime("flash_sale", {"slot": slot, "units": 5})
    assert out["slot"]["day"] == START.isoformat()
    assert out["slot"]["starts_at"] == _shopee(START, 19)
    assert out["slot"]["label"] == slot["label"] and out["units"] == 5
    assert slot["day"] == "2026-10-09"  # the stored payload is not mutated


def test_the_end_is_at_least_one_hour_after_the_start():
    out = _retime(
        "combo",
        {"starts_at": "x", "ends_at": "y"},
        planned_end=START,
        now=datetime(2026, 10, 14, 16, 55),
    )
    assert out["starts_at"] == _shopee(START, 0, 55)
    assert out["ends_at"] == _shopee(START, 23, 59)
    out = _retime("combo", {"starts_at": _shopee(START, 23, 30), "ends_at": "y"}, planned_end=START)
    assert out["ends_at"] == _shopee(START + timedelta(days=1), 0, 30)


# ----------------------------------------------------------------------------- N3


def test_a_planned_start_today_past_or_none_leaves_the_payload_as_it_was():
    payload = {
        "starts_at": _shopee(date(2026, 10, 8), 12),
        "ends_at": _shopee(date(2026, 10, 9), 11, 59),
    }
    for start in (date(2026, 10, 8), date(2026, 9, 1), None):
        for job_kind in ("voucher", "combo", "product_discount", "add_on", "gift"):
            out = _retime(job_kind, payload, planned_start=start)
            assert out is payload, (job_kind, start)
    slot_payload = {"slot": {"day": "2026-10-09", "starts_at": _shopee(date(2026, 10, 9), 9)}}
    assert _retime("flash_sale", slot_payload, planned_start=date(2026, 10, 8)) is slot_payload


def test_a_kind_without_a_period_is_not_touched():
    payload = {"open_path": "/x", "budget": {"mode": "unlimited"}}
    assert _retime("ads_edit", payload) is payload


# ----------------------------------------------------------------------------- served jobs


async def _plan(session, card_id, day: date | None) -> None:
    await session.execute(
        update(ShopProposal).where(ShopProposal.id == card_id).values(planned_start=day)
    )
    await session.commit()


async def _served_payload(session, seeded) -> dict:
    (row,) = await fill_queue.jobs_for_shop(session, seeded.shop_id, now=NOW)
    return row["payload"]


async def test_a_served_native_voucher_job_carries_the_cards_planned_period(session, shop):
    seeded, ids = shop
    await _approve(session, seeded, ids[0])  # min_spend_voucher, native since D413
    (job,) = await _jobs(session, seeded)
    stored = dict(job.payload)
    day = lifecycle.vn_day(NOW) + timedelta(days=6)
    await _plan(session, ids[0], day)
    payload = await _served_payload(session, seeded)
    assert payload["starts_at"] == _shopee(day)
    assert payload["ends_at"] == _shopee(day + timedelta(days=13), 23, 59)  # default 14-day plan
    assert payload["name"] == stored["name"]
    assert job.payload == stored  # computed at serve time, never written back


async def test_a_served_native_job_with_a_planned_start_today_or_none_is_unchanged(session, shop):
    seeded, ids = shop
    await _approve(session, seeded, ids[0])
    (job,) = await _jobs(session, seeded)
    for day in (None, lifecycle.vn_day(NOW)):
        await _plan(session, ids[0], day)
        assert await _served_payload(session, seeded) == job.payload


# ----------------------------------------------------------------------------- batch-10 B


async def test_a_later_version_serves_its_own_chosen_end_not_the_base_cards(
    session, shop, monkeypatch
):
    seeded, ids = shop
    await _approve(session, seeded, ids[0])
    (job,) = await _jobs(session, seeded)
    day = lifecycle.vn_day(NOW) + timedelta(days=6)
    await _plan(session, ids[0], day)
    base_end, v2_end = day + timedelta(days=3), day + timedelta(days=9)
    real = fill_queue.store.card_payload

    async def card_payload(sess, shop_id, card_id):
        card = dict(await real(sess, shop_id, card_id) or {})
        card["inputs"] = {**(card.get("inputs") or {}), "end": base_end.isoformat()}
        card["versions"] = [
            {"version": 1, "inputs": card["inputs"]},
            {"version": 2, "inputs": {**card["inputs"], "end": v2_end.isoformat()}},
        ]
        return card

    monkeypatch.setattr(fill_queue.store, "card_payload", card_payload)
    await session.execute(update(type(job)).where(type(job).id == job.id).values(version=2))
    await session.commit()
    payload = await _served_payload(session, seeded)
    assert payload["ends_at"] == _shopee(v2_end, 23, 59)
    shown = await fill_queue.jobs_of_card(session, seeded.shop_id, ids[0], now=NOW)
    assert shown[0]["payload"]["ends_at"] == _shopee(v2_end, 23, 59)


async def test_a_native_job_served_after_its_stored_start_never_sends_a_past_start(session, shop):
    seeded, ids = shop
    await _approve(session, seeded, ids[0])
    (job,) = await _jobs(session, seeded)
    stored = dict(job.payload)
    later = NOW + timedelta(days=3)  # the card's planned start (None or today) is long behind
    for day in (None, lifecycle.vn_day(later)):
        await _plan(session, ids[0], day)
        (row,) = await fill_queue.jobs_for_shop(session, seeded.shop_id, now=later)
        start = fill_queue._shopee_dt(row["payload"]["starts_at"])
        assert start >= fill_queue._local_now(later) + timedelta(minutes=10), day
        end = fill_queue._shopee_dt(row["payload"]["ends_at"])
        assert end >= start + timedelta(hours=1)
    assert job.payload == stored  # computed at serve time, never written back


def test_a_past_start_moves_to_the_earliest_per_form_and_keeps_a_later_one():
    now = datetime(2026, 10, 20, 3, 5)  # 10:05 VN
    old = {
        "starts_at": _shopee(date(2026, 10, 8), 12),
        "ends_at": _shopee(date(2026, 10, 9), 11, 59),
    }
    for job_kind, want in (
        ("voucher", _shopee(date(2026, 10, 20), 10, 15)),
        ("product_discount", _shopee(date(2026, 10, 20), 11)),
        ("combo", _shopee(date(2026, 10, 20), 11, 5)),
    ):
        out = _retime(job_kind, old, planned_start=date(2026, 10, 8), now=now)
        assert out["starts_at"] == want, job_kind
        assert fill_queue._shopee_dt(out["ends_at"]) >= fill_queue._shopee_dt(want) + timedelta(
            hours=1
        )
    ahead = {
        "starts_at": _shopee(date(2026, 10, 20), 15),
        "ends_at": _shopee(date(2026, 10, 22), 23, 59),
    }
    assert _retime("voucher", ahead, planned_start=date(2026, 10, 20), now=now) is ahead


async def test_jobs_for_shop_covers_each_family_and_raises_a_discount_to_the_next_full_hour(
    session, shop
):
    seeded, ids = shop
    await _approve(session, seeded, ids[0])  # voucher
    await _approve(session, seeded, ids[3])  # product_discount
    await _approve(session, seeded, ids[2])  # affiliate_commission (not native: not served early)
    day = lifecycle.vn_day(NOW) + timedelta(days=6)
    for card_id in (ids[0], ids[3]):
        await _plan(session, card_id, day)
    served = {
        r["kind"]: r for r in await fill_queue.jobs_for_shop(session, seeded.shop_id, now=NOW)
    }
    assert {"voucher", "product_discount"} <= set(served)
    assert served["voucher"]["payload"]["starts_at"] == _shopee(day)
    assert served["product_discount"]["payload"]["starts_at"] == _shopee(day)
    assert served["affiliate_commission"]["payload"].get("starts_at") is None
    # the day before, 23:20 VN: the discount is raised to the next full hour (00:00 on the day)
    eve = datetime.combine(day - timedelta(days=1), datetime.min.time()) + timedelta(
        hours=16, minutes=20
    )
    again = {r["kind"]: r for r in await fill_queue.jobs_for_shop(session, seeded.shop_id, now=eve)}
    assert again["product_discount"]["payload"]["starts_at"] == _shopee(day)
    assert again["voucher"]["payload"]["starts_at"] == _shopee(day)


async def test_the_card_checklist_and_a_report_show_the_retimed_start(session, shop):
    seeded, ids = shop
    await _approve(session, seeded, ids[0])
    (job,) = await _jobs(session, seeded)
    stored = dict(job.payload)
    day = lifecycle.vn_day(NOW) + timedelta(days=6)
    await _plan(session, ids[0], day)
    (listed,) = await fill_queue.jobs_of_card(session, seeded.shop_id, ids[0], now=NOW)
    assert listed["payload"]["starts_at"] == _shopee(day) != stored["starts_at"]
    out = await fill_queue.report(session, seeded.shop_id, job.id, status="opened", now=NOW)
    assert out["payload"]["starts_at"] == _shopee(day)
    assert job.payload["starts_at"] == stored["starts_at"]


# ----------------------------------------------------------------------------- batch-10 D434


def _slot(day: date, hh: int = 19) -> dict:
    return {
        "day": day.isoformat(),
        "label": "19:00:00 - 21:00:00",
        "starts_at": _shopee(day, hh),
        "hours": 2,
    }


def test_a_flash_sale_slot_that_has_started_or_is_too_far_ahead_is_held_with_a_reason():
    today = lifecycle.vn_day(NOW)  # 10:00 on 08/10 in Vietnam
    held = fill_queue.flash_hold
    assert held("flash_sale", {"slot": _slot(today, 9)}, NOW) == "Khung giờ Flash Sale đã qua"
    assert (
        held("flash_sale", {"slot": _slot(today - timedelta(days=1))}, NOW)
        == "Khung giờ Flash Sale đã qua"
    )
    far = {"slot": _slot(today + timedelta(days=fill_queue.FLASH_MAX_DAYS_AHEAD + 1))}
    assert held("flash_sale", far, NOW) == "Shopee chỉ cho đặt Flash Sale trong 7 ngày tới"
    for ok in (today + timedelta(days=1), today + timedelta(days=7)):
        assert held("flash_sale", {"slot": _slot(ok)}, NOW) is None
    assert held("flash_sale", {"slot": _slot(today, 19)}, NOW) is None  # later today: not past
    assert held("voucher", {"slot": _slot(today, 9)}, NOW) is None  # only a Flash Sale slot


async def _as_flash(session, job_id, slot: dict) -> None:
    from juli_backend.models.shopee_fill import ShopeeFillJob

    await session.execute(
        update(ShopeeFillJob)
        .where(ShopeeFillJob.id == job_id)
        .values(kind="flash_sale", payload={"slot": slot, "units": 5})
    )
    await session.commit()


async def test_a_flash_sale_job_with_a_past_or_too_distant_slot_is_not_served_and_says_why(
    session, shop
):
    seeded, ids = shop
    await _approve(session, seeded, ids[0])
    (job,) = await _jobs(session, seeded)
    today = lifecycle.vn_day(NOW)
    for slot, why in (
        (_slot(today, 9), "Khung giờ Flash Sale đã qua"),
        (_slot(today + timedelta(days=9)), "Shopee chỉ cho đặt Flash Sale trong 7 ngày tới"),
    ):
        await _as_flash(session, job.id, slot)
        assert await fill_queue.jobs_for_shop(session, seeded.shop_id, now=NOW) == []
        (listed,) = await fill_queue.jobs_of_card(session, seeded.shop_id, ids[0], now=NOW)
        assert listed["held"] == why and listed["status"] == "queued"
    # two days later the far slot is inside the 7 days: served, no reason
    await _as_flash(session, job.id, _slot(today + timedelta(days=9)))
    (served,) = await fill_queue.jobs_for_shop(session, seeded.shop_id, now=NOW + timedelta(days=2))
    assert (
        "held" not in served
        and served["payload"]["slot"]["day"] == (today + timedelta(days=9)).isoformat()
    )


async def test_a_held_flash_sale_job_is_never_claimed_and_takes_no_limit_slot(session, shop):
    import uuid

    from juli_backend.models.shopee_fill import ShopeeFillJob

    seeded, ids = shop
    await _approve(session, seeded, ids[0])
    await _approve(session, seeded, ids[1])
    first, second = (await _jobs(session, seeded))[:2]
    assert first.id != second.id
    await _as_flash(session, first.id, _slot(lifecycle.vn_day(NOW), 9))  # slot already past
    token = uuid.uuid4()
    got = await fill_queue.jobs_for_shop(session, seeded.shop_id, limit=1, token_id=token, now=NOW)
    assert [d["id"] for d in got] == [str(second.id)]  # the held job took no slot
    assert (await session.get(ShopeeFillJob, first.id)).claimed_by_token_id is None
    (listed,) = [
        d
        for d in await fill_queue.jobs_of_card(session, seeded.shop_id, first.proposal_id, now=NOW)
        if d["id"] == str(first.id)
    ]
    assert listed["held"] == "Khung giờ Flash Sale đã qua"  # the seller still sees why


async def test_a_same_day_non_native_job_never_sends_a_past_start_when_served(session, shop):
    seeded, ids = shop
    await _approve(session, seeded, ids[0])
    (job,) = await _jobs(session, seeded)
    stored = dict(job.payload)
    non_native = next(k for k in kinds.KINDS if k not in kinds.NATIVE_SCHEDULE_KINDS)
    proposal = await session.get(ShopProposal, ids[0])
    proposal.change_after = {**(proposal.change_after or {}), "change_kind": non_native}
    await session.commit()
    later = NOW + timedelta(days=3)  # the stored start is behind us, the card is not held
    await _plan(session, ids[0], lifecycle.vn_day(later))
    (row,) = await fill_queue.jobs_for_shop(session, seeded.shop_id, now=later)
    start = fill_queue._shopee_dt(row["payload"]["starts_at"])
    assert start >= fill_queue._local_now(later) + timedelta(minutes=10)
    assert fill_queue._shopee_dt(row["payload"]["ends_at"]) >= start + timedelta(hours=1)
    assert job.payload == stored  # computed at serve time, never written back
