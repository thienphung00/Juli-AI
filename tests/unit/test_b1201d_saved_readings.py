"""b1201d-t2 F4b (owner 2026-12-01): the ONE start of Đo lường. A read-back card starts when the
Juli Connector confirmed it; an imported card (never read back) at the FIRST saved Connector
reading that shows the new setting, never at its recorded date; a kind without a read-back at
"Đã làm". Ambiguous or absent = unconfirmed. SQLite; made-up readings."""

from __future__ import annotations

import uuid
from datetime import date, datetime, timedelta
from decimal import Decimal as D

import pytest

from juli_backend.models.ingest import IngestRawPayload
from juli_backend.models.platform_data import PlatformItem, PlatformPromotion
from juli_backend.models.shopee_profit import PlatformItemSnapshot
from juli_backend.services.ingest.mapping import campaign_segment
from juli_backend.services.shopee_recommendations import verification as clock
from tests.support.builders import make_shop, make_user
from tests.support.shopee_analytics import _src

#: an import recorded on 10/11 ("Ngày thực hiện": a date, no time)
RECORDED = datetime(2026, 11, 10)
ITEM = "1001"


def at(day: int, hour: int = 3) -> datetime:
    return datetime(2026, 11, day, hour)


@pytest.fixture
async def sid(session):
    user = await make_user(session)
    return (await make_shop(session, user, platform="shopee")).id


def post(session, sid, dataset: str, when: datetime, rows: list[dict], source="extension"):
    """One saved Connector post (``ingest_raw_payloads``)."""
    session.add(
        IngestRawPayload(
            id=uuid.uuid4(),
            shop_id=sid,
            platform="shopee",
            dataset=dataset,
            source=source,
            source_version="t",
            captured_at=when,
            received_at=when,
            period_start=when.date(),
            period_end=when.date(),
            granularity="period",
            order_type="none",
            content_hash=uuid.uuid4().hex,
            row_count=len(rows),
            payload={"rows": rows},
        )
    )


def snap(session, sid, when: datetime, *, variation="", source="extension", **values):
    fields = {
        "current_price": D(100_000),
        "list_price": D(100_000),
        "stock": 10,
        "image_urls": ["cover-old"],
        "status": None,
        **values,
    }
    session.add(
        PlatformItemSnapshot(
            shop_id=sid,
            platform="shopee",
            item_id=ITEM,
            variation_id=variation,
            captured_at=when,
            image_hashes=[],
            category_path=[],
            source=source,
            source_rank=1,
            **fields,
        )
    )


def voucher(
    session,
    sid,
    when: datetime,
    voucher_id: int,
    *,
    amount=10_000,
    min_spend=99_000,
    starts=datetime(2026, 11, 10),
    ends=datetime(2026, 11, 30),
):
    session.add(
        PlatformPromotion(
            shop_id=sid,
            promo_type="voucher",
            program_name=f"V{voucher_id}",
            starts_at=starts,
            ends_at=ends,
            ordinal=0,
            period_start=when.date(),
            period_end=when.date(),
            order_type="none",
            extra={"voucher_id": voucher_id, "discount_amount": amount, "min_spend": min_spend},
            **{**_src(), "source": "extension", "captured_at": when},
        )
    )


async def resolve(session, sid, kind, expected, target=None, *, bound=RECORDED, **kw):
    await session.flush()
    return await clock.resolve(
        session,
        sid,
        change_kind=kind,
        target={"item_id": ITEM} if target is None else target,
        expected=expected,
        executed_at=bound,
        imported=True,
        **kw,
    )


# --------------------------------------------------------------------------- title / mô tả


def catalog(name: str, first_line: str | None = None) -> list[dict]:
    row = {"item_id": ITEM, "variation_id": "", "item_name": name}
    if first_line is not None:
        row["description_first_line"] = first_line
    return [row]


@pytest.mark.parametrize(
    ("kind", "key"), [("title", "title"), ("description_first_line", "first_line")]
)
async def test_text_kinds_start_at_the_first_saved_reading_with_the_new_text(
    session, sid, kind, key
):
    def rows(text):
        return catalog(text) if kind == "title" else catalog("x", text)

    post(session, sid, "item_catalog", at(8), rows("Cũ"))
    post(session, sid, "item_catalog", at(10), rows("Cũ"))
    post(session, sid, "item_catalog", at(12), rows("Mới  nhất"))  # NFKC, single spaces
    post(session, sid, "item_catalog", at(14), rows("Mới nhất"))
    post(session, sid, "item_catalog", at(16), rows("Đổi lần nữa"))  # value changed again
    got = await resolve(session, sid, kind, {key: "Mới nhất"})
    assert (got.state, got.at) == (clock.STATE_FOUND, at(12))


async def test_title_old_value_also_matching_is_ambiguous(session, sid):
    post(session, sid, "item_catalog", at(8), catalog("Mới"))  # already so before the date
    post(session, sid, "item_catalog", at(12), catalog("Mới"))
    got = await resolve(session, sid, "title", {"title": "Mới"})
    assert (got.state, got.reason, got.at) == (clock.STATE_AMBIGUOUS, "matched_before", None)


async def test_title_changed_again_before_any_reading_showed_it_is_not_found(session, sid):
    post(session, sid, "item_catalog", at(8), catalog("Cũ"))
    post(session, sid, "item_catalog", at(12), catalog("Khác hẳn"))
    got = await resolve(session, sid, "title", {"title": "Mới"})
    assert (got.state, got.at) == (clock.STATE_NONE, None)


async def test_a_file_import_is_not_a_connector_reading(session, sid):
    post(session, sid, "item_catalog", at(12), catalog("Mới"), source="file")
    got = await resolve(session, sid, "title", {"title": "Mới"})
    assert got.state == clock.STATE_NONE


async def test_a_reading_on_the_recorded_day_gmt7_counts_and_gives_its_own_time(session, sid):
    post(session, sid, "item_catalog", at(8), catalog("Cũ"))
    early = datetime(2026, 11, 9, 20)  # 10/11 03:00 GMT+7
    post(session, sid, "item_catalog", early, catalog("Mới"))
    got = await resolve(session, sid, "title", {"title": "Mới"})
    assert (got.state, got.at) == (clock.STATE_FOUND, early)


async def test_a_later_run_reads_only_the_posts_received_after_the_last_one(session, sid):
    post(session, sid, "item_catalog", at(8), catalog("Cũ"))
    post(session, sid, "item_catalog", at(11), catalog("Cũ"))
    first = await resolve(session, sid, "title", {"title": "Mới"})
    assert (first.state, first.cursor) == (clock.STATE_NONE, at(11))
    post(session, sid, "item_catalog", at(13), catalog("Mới"))
    got = await resolve(session, sid, "title", {"title": "Mới"}, cursor=first.cursor)
    assert (got.state, got.at) == (clock.STATE_FOUND, at(13))


# ------------------------------------------------------------- price / stock / listing / cover


@pytest.mark.parametrize(
    ("kind", "expected", "old", "new", "other"),
    [
        (
            "price",
            {"current_price": 90_000},
            {"current_price": D(100_000)},
            {"current_price": D(90_000)},
            {"current_price": D(80_000)},
        ),
        ("stock", {"stock": 50}, {"stock": 10}, {"stock": 50}, {"stock": 49}),
        (
            "listing_status",
            {"status": "unlisted"},
            {"status": None},
            {"status": "unlisted"},
            {"status": None},
        ),
        (
            "images",
            {"image_urls": {"changed_from": ["cover-old"]}},
            {"image_urls": ["cover-old"]},
            {"image_urls": ["cover-new"]},
            {"image_urls": ["cover-old"]},
        ),
    ],
)
async def test_snapshot_kinds(session, sid, kind, expected, old, new, other):
    snap(session, sid, at(1), **old)
    snap(session, sid, at(12), **new)
    snap(session, sid, at(15), **other)  # changed again: the first matching reading stays
    got = await resolve(session, sid, kind, expected)
    assert (got.state, got.at) == (clock.STATE_FOUND, at(12))


@pytest.mark.parametrize(
    ("kind", "expected", "values"),
    [
        ("price", {"current_price": 90_000}, {"current_price": D(90_000)}),
        ("stock", {"stock": 50}, {"stock": 50}),
        ("listing_status", {"status": "unlisted"}, {"status": "unlisted"}),
        ("images", {"image_urls": {"changed_from": ["cover-old"]}}, {"image_urls": ["new"]}),
    ],
)
async def test_snapshot_kinds_already_new_before_the_date_are_ambiguous(
    session, sid, kind, expected, values
):
    snap(session, sid, at(1), **values)
    snap(session, sid, at(12), **values, sold_total=3)
    got = await resolve(session, sid, kind, expected)
    assert (got.state, got.reason) == (clock.STATE_AMBIGUOUS, "matched_before")


@pytest.mark.parametrize("before", [[], [None], [""]])
async def test_a_cover_change_from_an_unknown_old_cover_is_ambiguous(session, sid, before):
    snap(session, sid, at(1))
    snap(session, sid, at(12), image_urls=["cover-new"])
    got = await resolve(session, sid, "images", {"image_urls": {"changed_from": before}})
    assert (got.state, got.reason) == (clock.STATE_AMBIGUOUS, "old_value_unknown")


async def test_a_cover_change_without_an_earlier_reading_is_ambiguous(session, sid):
    snap(session, sid, at(12), image_urls=["cover-new"])
    got = await resolve(session, sid, "images", {"image_urls": {"changed_from": ["cover-old"]}})
    assert (got.state, got.reason) == (clock.STATE_AMBIGUOUS, "no_earlier_reading")


async def test_a_sku_price_is_read_on_its_own_variation(session, sid):
    for vid, sku in (("11", "A"), ("12", "B")):
        session.add(
            PlatformItem(
                shop_id=sid,
                item_id=ITEM,
                variation_id=vid,
                variation_name=sku,
                seller_sku=sku,
                extra={},
                **_src(),
            )
        )
    snap(session, sid, at(1), variation="12")
    snap(session, sid, at(11), current_price=D(90_000))  # the item row is not the SKU
    snap(session, sid, at(13), variation="12", current_price=D(90_000))
    target = {"item_id": ITEM, "sku": "B"}
    got = await resolve(session, sid, "price", {"current_price": 90_000}, target)
    assert (got.state, got.at) == (clock.STATE_FOUND, at(13))
    unknown = await resolve(
        session, sid, "price", {"current_price": 90_000}, {"item_id": ITEM, "sku": "Z"}
    )
    assert (unknown.state, unknown.reason) == (clock.STATE_NONE, "sku_not_resolved")


async def test_variations_are_rebuilt_from_each_post_and_the_prices_then_read(session, sid):
    def rows(names):
        return [{"item_id": ITEM, "variation_id": "", "item_name": "x"}] + [
            {"item_id": ITEM, "variation_id": str(i), "variation_name": n}
            for i, n in enumerate(names, 11)
        ]

    snap(session, sid, at(1), variation="11")
    snap(session, sid, at(1), variation="12")
    post(session, sid, "item_catalog", at(8), rows(["Đỏ"]))
    post(session, sid, "item_catalog", at(12), rows(["Đỏ", "Xanh"]))
    # the read-back's shape: rows sorted by casefolded name
    expected = {
        "variations": [
            {"name": n, "price": 100_000} for n in sorted(["Đỏ", "Xanh"], key=str.casefold)
        ]
    }
    got = await resolve(session, sid, "variations", expected)
    assert (got.state, got.at) == (clock.STATE_FOUND, at(12))


# --------------------------------------------------------------------------------------- ads


def ads(campaign: str | None, **values) -> list[dict]:
    return [{"date": "2026-11-08", "campaign_id": campaign, **values}]


@pytest.mark.parametrize(
    ("kind", "campaign", "field", "old", "new"),
    [
        ("daily_budget", "777", "daily_budget", "50000", "80000"),
        ("roas_target", "777", "roi_two_target", 3, 5),
        ("roas_target", None, "roi_target", 3, 5),
    ],
)
async def test_ads_kinds_read_the_saved_campaign_posts(
    session, sid, kind, campaign, field, old, new
):
    name = "daily_budget" if kind == "daily_budget" else "roas_target"
    post(session, sid, "ads_campaign_daily", at(8), ads(campaign, **{field: old}))
    post(session, sid, "ads_campaign_daily", at(11), ads("999", **{field: new}))  # another one
    # two days of one post disagree: that reading shows nothing
    post(
        session,
        sid,
        "ads_campaign_daily",
        at(12),
        ads(campaign, **{field: new}) + ads(campaign, **{field: old}),
    )
    post(session, sid, "ads_campaign_daily", at(13), ads(campaign, **{field: new}))
    post(session, sid, "ads_campaign_daily", at(15), ads(campaign, **{field: old}))
    got = await resolve(
        session, sid, kind, {name: float(new)}, {"campaign_id": campaign} if campaign else {}
    )
    assert (got.state, got.at) == (clock.STATE_FOUND, at(13))


async def test_ads_old_value_also_matching_is_ambiguous(session, sid):
    post(session, sid, "ads_campaign_daily", at(8), ads("777", daily_budget=80_000))
    post(session, sid, "ads_campaign_daily", at(12), ads("777", daily_budget=80_000))
    got = await resolve(
        session, sid, "daily_budget", {"daily_budget": 80_000}, {"campaign_id": "777"}
    )
    assert got.state == clock.STATE_AMBIGUOUS


@pytest.mark.parametrize(
    "expected",
    [{"daily_budget": None, "unlimited": True}, {}],
)
async def test_a_setting_no_reading_can_show_is_unconfirmed(session, sid, expected):
    post(session, sid, "ads_campaign_daily", at(12), ads("777", daily_budget=0))
    got = await resolve(session, sid, "daily_budget", expected, {"campaign_id": "777"})
    assert (got.state, got.reason) == (clock.STATE_NONE, "setting_not_readable")


# ----------------------------------------------------------------------------------- voucher

WANT = {"discount_amount": 10_000, "min_spend": 99_000}


async def voucher_of(session, sid, target=None):
    return await resolve(session, sid, "voucher", WANT, target or {"voucher_id": None})


async def test_a_new_voucher_with_the_settings_confirms_at_its_first_reading(session, sid):
    voucher(session, sid, at(8), 1, amount=5_000)  # another one
    voucher(session, sid, at(11), 2)
    voucher(session, sid, at(12), 2)
    voucher(session, sid, at(20), 2, amount=1)  # changed again
    got = await voucher_of(session, sid)
    assert (got.state, got.at) == (clock.STATE_FOUND, at(11))


async def test_a_voucher_that_already_had_the_settings_before_is_ambiguous(session, sid):
    voucher(session, sid, at(8), 1, starts=datetime(2026, 11, 1))
    voucher(session, sid, at(12), 1, starts=datetime(2026, 11, 1))
    got = await voucher_of(session, sid)
    assert (got.state, got.reason) == (clock.STATE_AMBIGUOUS, "matched_before")


async def test_a_voucher_read_only_after_it_ended_does_not_confirm(session, sid):
    voucher(session, sid, at(20), 3, starts=datetime(2026, 11, 10), ends=datetime(2026, 11, 15))
    got = await voucher_of(session, sid)
    assert (got.state, got.reason) == (clock.STATE_NONE, "voucher_ended")


async def test_two_vouchers_with_the_same_settings_are_ambiguous(session, sid):
    voucher(session, sid, at(11), 4)
    voucher(session, sid, at(11), 5)
    got = await voucher_of(session, sid)
    assert (got.state, got.reason) == (clock.STATE_AMBIGUOUS, "several_vouchers_match")
    one = await voucher_of(session, sid, {"voucher_id": "5"})
    assert (one.state, one.at) == (clock.STATE_FOUND, at(11))


def starting(day: int) -> dict:
    return {"inputs": {"start": f"2026-11-{day:02d}"}}


async def test_the_cards_own_voucher_read_before_its_date_is_found(session, sid):
    """A voucher is created ahead of its first day: the one that starts with the card is the
    card's, even when the Connector read it before the recorded date."""
    voucher(session, sid, at(8), 6, starts=datetime(2026, 11, 10))
    voucher(session, sid, at(11), 6, starts=datetime(2026, 11, 10))
    got = await resolve(session, sid, "voucher", WANT, {"voucher_id": None}, card=starting(10))
    assert (got.state, got.at) == (clock.STATE_FOUND, at(8))


async def test_an_older_voucher_with_the_same_settings_is_not_the_cards(session, sid):
    voucher(session, sid, at(8), 7, starts=datetime(2026, 11, 1))
    voucher(session, sid, at(12), 7, starts=datetime(2026, 11, 1))
    got = await resolve(session, sid, "voucher", WANT, {"voucher_id": None}, card=starting(10))
    assert (got.state, got.reason) == (clock.STATE_AMBIGUOUS, "matched_before")


async def test_two_vouchers_starting_with_the_card_are_ambiguous(session, sid):
    voucher(session, sid, at(8), 8, starts=datetime(2026, 11, 10))
    voucher(session, sid, at(15), 9, starts=datetime(2026, 11, 11))
    got = await resolve(session, sid, "voucher", WANT, {"voucher_id": None}, card=starting(10))
    assert (got.state, got.reason) == (clock.STATE_AMBIGUOUS, "several_vouchers_match")


async def test_a_campaign_the_change_does_not_name_is_read_by_the_cards_campaign_key(session, sid):
    card = {"scope": {"campaign_key": campaign_segment("777")}}
    post(session, sid, "ads_campaign_daily", at(8), ads("777", roi_two_target=3))
    post(session, sid, "ads_campaign_daily", at(11), ads(None, roi_target=5))  # the shop's row
    post(session, sid, "ads_campaign_daily", at(12), ads("999", roi_two_target=5))
    post(session, sid, "ads_campaign_daily", at(13), ads("777", roi_two_target=5))
    got = await resolve(
        session, sid, "roas_target", {"roas_target": 5}, {"campaign_id": None}, card=card
    )
    assert (got.state, got.at) == (clock.STATE_FOUND, at(13))


async def test_no_saved_voucher_reading_is_unconfirmed(session, sid):
    got = await voucher_of(session, sid)
    assert (got.state, got.reason) == (clock.STATE_NONE, "no_matching_reading")


# ------------------------------------------------------------------------ the clock (pure)


def ev(kind, when, *, ref="r1", change="daily_budget", **payload):
    if kind == "executed":
        body = {"change": {"change_kind": change}, **payload}
        return clock.Event(kind, when, ref, body)
    return clock.Event(kind, when, f"{kind}:{ref}", {"execution_ref": ref, **payload})


def saved(ref="r1", state=clock.STATE_FOUND, when=at(14)):
    return {
        clock.META_KEY: {
            ref: {"state": state, "at": when.isoformat() if when else None, "rule": clock.RULE}
        }
    }


def test_a_read_back_card_starts_when_the_connector_confirmed_it():
    got = clock.clock_of([ev("executed", at(10)), ev("verified", at(11))], {})
    assert (got.start, got.how, got.learns) == (at(11), clock.HOW_VERIFIED, True)


def test_a_pending_read_back_has_no_start():
    got = clock.clock_of([ev("executed", at(10))], saved())
    assert (got.start, got.how) == (None, clock.HOW_WAITING)


@pytest.mark.parametrize("outcome", ["mismatch", "not_seen"])
def test_a_failed_read_back_has_no_start_until_confirmed_and_never_learns(outcome):
    events = [ev("executed", at(10)), ev(outcome, at(12))]
    got = clock.clock_of(events, {})
    assert (got.start, got.how, got.learns) == (None, clock.HOW_FAILED, False)
    later = clock.clock_of(events, saved(when=at(14)))
    assert (later.start, later.how, later.learns) == (at(14), clock.HOW_SAVED, False)


@pytest.mark.parametrize("meta", [{}, saved(state=clock.STATE_AMBIGUOUS, when=None)])
def test_an_import_never_starts_at_its_recorded_date(meta):
    got = clock.clock_of([ev("executed", RECORDED, readback=False)], meta)
    assert (got.start, got.how, got.learns) == (None, clock.HOW_UNCONFIRMED, False)


def test_an_import_starts_at_the_saved_reading():
    got = clock.clock_of([ev("executed", RECORDED, readback=False)], saved(when=at(14)))
    assert (got.start, got.how, got.learns) == (at(14), clock.HOW_SAVED, True)


@pytest.mark.parametrize("kind", ["add_on", "gift", "ads_add_product"])
def test_a_kind_without_a_read_back_starts_at_da_lam(kind):
    """``affiliate_commission`` left this list: owner #270 (2026-12-01), it waits for the
    Connector's confirmation (``test_b1201d_combo_affiliate``)."""
    got = clock.clock_of([ev("executed", at(10), change=kind, readback=False)], {})
    assert (got.start, got.how, got.learns) == (at(10), clock.HOW_EXECUTED, True)


@pytest.mark.parametrize("kind", ["listing_status", "variations", "description_first_line"])
def test_every_read_back_kind_waits_for_confirmation(kind):
    """The old clock knew a shorter kind list and started these at "Đã làm"."""
    got = clock.clock_of([ev("executed", at(10), change=kind)], {})
    assert got.start is None


def test_every_confirmable_change_must_be_confirmed_and_the_latest_is_the_start():
    events = [
        ev("executed", at(10), ref="a", change="price"),
        ev("executed", at(10), ref="b", change="stock"),
        ev("verified", at(11), ref="a"),
    ]
    assert clock.clock_of(events, {}).start is None
    assert clock.clock_of([*events, ev("verified", at(13), ref="b")], {}).start == at(13)


def test_a_card_with_no_execution_event_has_no_start():
    assert clock.clock_of([], {}).how == clock.HOW_NOT_EXECUTED


def test_days_helper():
    assert clock.Clock(at(14), clock.HOW_SAVED).day == date(2026, 11, 14)
    assert clock.Clock(None, clock.HOW_WAITING).day is None
    assert at(14) - at(13) == timedelta(days=1)
