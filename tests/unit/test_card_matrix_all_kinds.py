"""B10-carry-card-matrix-e2e-x: the AUTOMATED half of the Shopee card-kind matrix.

Owner rule: every card kind runs end to end before any card fix. This module drives every
``change_kind`` of ``kinds.KINDS`` (34) through the six stages of the matrix notes, with what runs
without a browser, a prod database or an LLM:

=========  =====================================================================================
Calc       the kind's registry entry and its execution sheet (``sheet.build_sheet``)
Fill       the fill queue's job for the sheet's card (``fill_queue.build_jobs``); a kind with no
           fill job queues nothing and says so
Save       the person presses Shopee's Save: OWNER SITTING (xfail, never skipped silently)
Undo       the revert job of the filled job (``revert_fill._revert_spec``); the live undo is an
           OWNER SITTING (xfail)
Read-back  the read-back comparison on the sheet's change: verified / mismatch / not_seen
Đo lường   the measurement start (``verification.clock_of``) per read-back class
=========  =====================================================================================

A DEFECT is a ``xfail(strict=True, reason="DEFECT: ...")`` case: it states what is wrong, keeps the
gate green and turns red the moment the defect is fixed (then drop the mark). No card code is
changed by this module. Synthetic ids only.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from typing import Any

import pytest

from juli_backend.models.card_events import EVENT_EXECUTED, EVENT_VERIFIED
from juli_backend.models.shopee_fill import STATUS_SAVED, ShopeeFillJob
from juli_backend.services.card_events import verification as readback
from juli_backend.services.shopee_recommendations import (
    fill_queue,
    kinds,
    readback_compare,
    revert_fill,
    sheet,
    verification,
    versions,
)

ALL_KINDS: tuple[str, ...] = tuple(kinds.KINDS)
EXPECTED_KIND_COUNT = 34
#: 23/11/2026 10:00 GMT+7
NOW = datetime(2026, 11, 23, 3, 0, tzinfo=UTC)
P = SimpleNamespace(code="JC-2611-0007")
CATALOG = {
    "v1": {"name": "Hộp 1", "selling": 100_000, "listed": 120_000},
    "v2": {"name": "Hộp 3", "selling": 270_000, "listed": 300_000},
}
OWNER = "owner sitting"


@pytest.fixture(autouse=True)
def _catalog(monkeypatch):
    async def fake(session, shop_id, item_id):
        return {k: dict(v) for k, v in CATALOG.items()}

    monkeypatch.setattr(fill_queue, "catalog_variations", fake)


# ------------------------------------------------------------------------------ fixtures

TARGET = {"item_id": "1001", "campaign_id": "160675212", "voucher_id": "V100"}
BEFORE: dict[str, Any] = {
    "title": "Tên cũ",
    "first_line": "Dòng đầu cũ",
    "cover_url": "https://cf.example.test/old.jpg",
    "text": None,
    "commission_pct": 5.0,
    "daily_budget": 100_000,
    "roas_target": 4.0,
    "status": "listed",
    "stock": 3,
    "skus": [{"sku": "v1", "price": 100_000}, {"sku": "v2", "price": 270_000}],
    "variations": [{"name": "Hộp 1", "price": 100_000, "sku": "S1", "stock": 4}],
}
AFTER: dict[str, Any] = {
    "title": "Tên mới",
    "first_line": "Dòng đầu mới",
    "cover_url": "https://cf.example.test/new.jpg",
    "commission_pct": 9.0,
    "daily_budget": 120_000,
    "roas_target": 5.0,
    "status": "listed",
    "stock": 10,
    "promote": "găng tay",
    "line": "Chỉ 3.000đ/chiếc",
    "discount_pct": 10,
    "skus": [{"sku": "v1", "price": 90_000}, {"sku": "v2", "price": 243_000}],
    "variations": [{"name": "Set 3", "price": 280_000, "sku": "S3", "stock": 10}],
}
_DEAL = {
    "name": "Mua kèm tháng 12",
    "main_item_id": "1001",
    "addons": [{"item_id": "2001", "pct": 10}],
    "start": "2026-11-25",
    "end": "2026-11-30",
}
_PROGRAMME = {
    "name": "Sale cuối tháng",
    "item_id": "1001",
    "variations": [{"variation_id": "v1", "final_price": 90_000}],
    "start": "2026-11-25",
    "start_hour": 9,
    "end": "2026-11-28",
    "end_hour": 21,
}

#: kind -> {inputs, spec, extra, items, after}: what the card holds for the sheet and the fill
CASES: dict[str, dict[str, Any]] = {
    "title": {},
    "description_first_line": {},
    "cover_image": {"extra": {"cover_url": BEFORE["cover_url"]}},
    "variation_restructure": {
        "inputs": {"variations": AFTER["variations"]},
        "extra": {"current_variations": BEFORE["variations"]},
    },
    "min_spend_voucher": {"inputs": {"pct": 10, "min_spend": 90_000, "quantity": 50, "days": 7}},
    "review_voucher": {"inputs": {"pct": 5, "quantity": 50, "days": 7}},
    "voucher_cap": {"inputs": {"value": 4000, "min_spend": 90_000}},
    "ads_budget": {"inputs": {"daily_budget": 120_000}},
    "ads_roas_target": {"inputs": {"roas_target": 5.0}},
    "affiliate_commission": {"inputs": {"commission_pct": 9.0}},
    "bundle_deal": {
        "inputs": {
            "discount_type": "pct",
            "tiers": [{"qty": 2, "value": 5}],
            "start": "2026-11-25",
            "end": "2026-12-05",
            "name": "Combo tháng 12",
        },
        "items": ("1001", "1003"),
    },
    "combo_multi": {"items": ("1001", "1003")},
    "price": {
        "spec": {
            "kind": "price",
            "item_id": "1001",
            "variations": [
                {"variation_id": "v1", "final_price": 90_000},
                {"variation_id": "v2", "change_pct": -10},
            ],
        }
    },
    "product_discount": {"spec": _PROGRAMME, "inputs": {"name": "Sale cuối tháng"}},
    "flash_sale": {
        "spec": {
            "kind": "flash_sale",
            "item_id": "1001",
            "variations": [{"variation_id": "v1", "discount_pct": 20}],
            "units": 50,
            "slot_start": "2026-11-26T12:00",
        },
        "inputs": {"units": 50},
    },
    "add_on": {"spec": {"kind": "add_on", **_DEAL}, "inputs": {"name": _DEAL["name"]}},
    "gift": {
        "spec": {
            "kind": "gift",
            "name": "Quà 12.12",
            "gift": {"item_id": "3001", "qty": 2},
            "trigger": {"type": "min_spend", "amount": 300_000},
        },
        "inputs": {"name": "Quà 12.12"},
        "items": (),
    },
    "listing_hide": {"after": {"status": "unlisted"}},
    "listing_relist": {"after": {"status": "listed"}},
}


def _case(kind: str) -> dict[str, Any]:
    return CASES.get(kind, {})


def _sheet(kind: str) -> dict[str, Any]:
    case = _case(kind)
    return sheet.build_sheet(
        kind,
        dict(TARGET),
        dict(BEFORE),
        {**AFTER, **case.get("after", {})},
        dict(case.get("inputs", {})),
    )


def _card(kind: str) -> dict[str, Any]:
    case = _case(kind)
    items = case.get("items", ("1001",))
    return {
        "change_kind": kind,
        "scope": {"level": "product", "product_ids": list(items)},
        "inputs": dict(case.get("inputs", {})),
        "change": {"target": {"campaign_id": TARGET["campaign_id"]}},
        "execution_sheet": _sheet(kind),
        "versions": [{"version": 1, "spec": case.get("spec", {}), "extra": case.get("extra", {})}],
    }


async def _jobs(kind: str) -> list[dict[str, Any]]:
    return await fill_queue.build_jobs(None, uuid.uuid4(), P, _card(kind), 1, None, NOW)


def _row(job: dict[str, Any]) -> ShopeeFillJob:
    return ShopeeFillJob(
        id=uuid.uuid4(),
        kind=job["kind"],
        payload=job["payload"],
        target=job["target"],
        target_key=job["target_key"],
        seq=1,
        version=1,
        status=STATUS_SAVED,
        captured_ref=None,
        updated_at=NOW.replace(tzinfo=None),
    )


FILLABLE = tuple(k for k in ALL_KINDS if fill_queue.supported(k))
NOT_FILLABLE = tuple(k for k in ALL_KINDS if not fill_queue.supported(k))
#: refused by design: the legacy basket combo is not filled (fill_queue.COMBO_LEGACY_ERROR)
REFUSED_BY_DESIGN = {"combo_multi"}
#: filled, but its undo is the person's: the Connector never undoes an ads edit
UNDO_BY_HAND_KINDS = {"ads_budget", "ads_roas_target"}


def _marked(kinds_: tuple[str, ...], reason: str) -> list[Any]:
    return [pytest.param(k, marks=pytest.mark.xfail(strict=False, reason=reason)) for k in kinds_]


# ------------------------------------------------------------------------------ registry


def test_the_registry_holds_34_kinds_in_8_families():
    assert len(ALL_KINDS) == EXPECTED_KIND_COUNT
    assert {kinds.KINDS[k].family for k in ALL_KINDS} == set(kinds.FAMILIES)
    assert all(kinds.KINDS[k].key == k for k in ALL_KINDS)


def test_the_fillable_kinds_are_the_fill_queues_kinds():
    assert set(FILLABLE) == set(fill_queue._KIND_OF)
    assert len(FILLABLE) == 16 and len(NOT_FILLABLE) == 18


# ------------------------------------------------------------------------------ 1. Calc


@pytest.mark.parametrize("kind", ALL_KINDS)
def test_calc_every_kind_has_a_complete_registry_entry(kind):
    s = kinds.spec(kind)
    assert s.family in kinds.FAMILIES and s.target_metric in kinds.METRICS
    assert s.label and s.page.label
    assert kinds.write_method(kind) in (kinds.WRITE_METHOD_NATIVE, kinds.WRITE_METHOD_NON_NATIVE)
    assert kind in kinds.kinds_of(s.family)
    lo, hi = s.prior
    assert lo <= hi
    keys = [sl.key for sl in s.sliders]
    assert len(keys) == len(set(keys))
    assert all(sl.minimum <= sl.maximum and sl.step >= 0 for sl in s.sliders)


@pytest.mark.parametrize("kind", [k for k in ALL_KINDS if k != "mega_sale"])
def test_calc_every_kind_builds_an_execution_sheet(kind):
    sh = _sheet(kind)
    assert sh["steps"], f"{kind}: the sheet has no step for the person"
    assert sh["changes"], f"{kind}: the sheet carries no change for the read-back"
    assert sh["page"]["label"] == kinds.spec(kind).page.label
    assert sh["revert_steps"], f"{kind}: the sheet names no way back"
    assert sh["save_hint"] == sheet.SAVE_HINT
    assert sh["readback"]["kinds"] == sorted({c["change_kind"] for c in sh["changes"]})


def test_calc_mega_sale_sheet_is_its_children():
    child = {
        "label": "Giảm giá",
        "summary": "-10%",
        "card_id": "c1",
        "changes": [{"change_kind": "price", "target": {}, "expected": {}}],
    }
    sh = sheet.build_sheet("mega_sale", {}, {}, {}, {}, children=[child])
    assert [s["child_card_id"] for s in sh["steps"]] == ["c1"] and len(sh["changes"]) == 1


@pytest.mark.parametrize("kind", ALL_KINDS)
def test_calc_a_kind_with_alternatives_keeps_them_inside_its_sliders(kind):
    rule = versions.ALTERNATIVES.get(kind)
    s = kinds.spec(kind)
    if rule is None:
        assert versions.alternative_inputs(kind, {}) == []
        return
    base = {sl.key: (sl.minimum + sl.maximum) / 2 for sl in s.sliders}
    for alt in versions.alternative_inputs(kind, base):
        assert alt != base
        assert alt == versions.fit_inputs(kind, alt)


# ------------------------------------------------------------------------------ 2. Fill


@pytest.mark.parametrize("kind", [k for k in FILLABLE if k not in REFUSED_BY_DESIGN])
async def test_fill_a_fillable_kind_queues_a_job_without_error(kind):
    jobs = await _jobs(kind)
    assert jobs, f"{kind}: no job"
    for job in jobs:
        assert job["kind"] == fill_queue._KIND_OF[kind]
        assert job["status"] == "queued" and job["error"] is None, job
        assert job["payload"], f"{kind}: empty payload"


async def test_fill_the_legacy_basket_combo_is_refused_in_vietnamese():
    (job,) = await _jobs("combo_multi")
    assert job["status"] == "failed" and job["error"] == fill_queue.COMBO_LEGACY_ERROR


@pytest.mark.parametrize("kind", NOT_FILLABLE)
async def test_fill_a_kind_without_a_fill_job_queues_nothing(kind):
    assert fill_queue.supported(kind) is False
    assert await _jobs(kind) == []  # the person follows the sheet
    assert fill_queue.readback_of(fill_queue._KIND_OF.get(kind, kind)) == (
        fill_queue.READBACK_UNSUPPORTED
    )


# ------------------------------------------------------------------------------ 3. Save


@pytest.mark.parametrize("kind", _marked(ALL_KINDS, OWNER))
async def test_save_the_person_saves_on_seller_centre_and_juli_sees_it(kind):
    pytest.fail(f"{kind}: needs Seller Centre and the Connector (owner sitting)")


# ------------------------------------------------------------------------------ 4. Undo


@pytest.mark.parametrize(
    "kind", [k for k in FILLABLE if k not in REFUSED_BY_DESIGN and k not in UNDO_BY_HAND_KINDS]
)
async def test_undo_a_filled_job_has_a_connector_revert_job(kind):
    (job, *rest) = await _jobs(kind)
    undo = revert_fill._revert_spec(_row(job), dict(BEFORE))
    assert undo is not None, f"{kind}: no revert job"
    assert undo["error"] is None, undo
    assert undo["target_key"].startswith(fill_queue.REVERT_PREFIX)
    assert undo["payload"]["open_path"] or undo["payload"].get("mode")


@pytest.mark.parametrize("kind", sorted(UNDO_BY_HAND_KINDS))
async def test_undo_an_ads_edit_is_the_persons_by_design(kind):
    (job,) = await _jobs(kind)
    assert revert_fill._revert_spec(_row(job), dict(BEFORE)) is None
    # the sheet still tells the person how to go back (the before value)
    assert any(s["after"] is not None for s in _sheet(kind)["revert_steps"])


@pytest.mark.parametrize("kind", NOT_FILLABLE)
def test_undo_a_kind_without_a_fill_is_undone_from_the_sheet(kind):
    if kind == "mega_sale":  # undone through its children's own sheets
        child = {"label": "Giảm giá", "summary": "-10%", "card_id": "c1", "changes": []}
        assert sheet.build_sheet(kind, {}, {}, {}, {}, children=[child])["revert_steps"]
        return
    assert _sheet(kind)["revert_steps"]


@pytest.mark.parametrize("kind", _marked(ALL_KINDS, OWNER))
async def test_undo_live_the_undo_reaches_seller_centre_and_reads_back(kind):
    pytest.fail(f"{kind}: needs Seller Centre and the Connector (owner sitting)")


# ------------------------------------------------------------------------------ 5. Read-back


def _executed_change(change: dict[str, Any]) -> readback.ExecutedChange:
    return readback.ExecutedChange(
        shop_id=uuid.uuid4(),
        card_id=uuid.uuid4(),
        execution_ref="e1",
        change_kind=change["change_kind"],
        target=change["target"],
        expected=change["expected"],
        executed_at=NOW,
    )


def _readable(kind: str) -> bool:
    return all(verification.confirmable(c["change_kind"]) for c in _sheet(kind)["changes"])


READBACK_KINDS = tuple(k for k in ALL_KINDS if k != "mega_sale" and _readable(k))
NO_READER_KINDS = tuple(k for k in ALL_KINDS if k != "mega_sale" and not _readable(k))


@pytest.mark.parametrize(
    "kind", [k for k in READBACK_KINDS if k not in ("cover_image", "price_display")]
)
def test_readback_a_reader_kind_is_verified_mismatched_or_not_seen(kind):
    for change in _sheet(kind)["changes"]:
        c = _executed_change(change)
        seen = readback.Observation(dict(change["expected"]), NOW + timedelta(hours=1))
        assert readback.evaluate(c, [seen], NOW + timedelta(hours=2)).outcome == (
            readback.EVENT_VERIFIED
        )
        assert readback.evaluate(c, [], NOW + timedelta(hours=2)).outcome is None  # pending
        assert readback.evaluate(c, [], NOW + timedelta(hours=49)).outcome == (
            readback.EVENT_NOT_SEEN
        )


@pytest.mark.parametrize(
    "kind", [k for k in READBACK_KINDS if k not in ("cover_image", "price_display")]
)
def test_readback_a_different_value_is_a_mismatch(kind):
    change = _sheet(kind)["changes"][0]
    other = {}
    for key, value in change["expected"].items():
        other[key] = "khác" if isinstance(value, str | list | dict) else (value or 0) + 1
    c = _executed_change(change)
    seen = readback.Observation(other, NOW + timedelta(hours=1))
    assert readback.evaluate(c, [seen], NOW + timedelta(hours=49)).outcome == (
        readback.EVENT_MISMATCH
    )


@pytest.mark.parametrize("kind", ["cover_image", "price_display"])
def test_readback_a_cover_change_is_seen_when_the_first_url_changes(kind):
    change = _sheet(kind)["changes"][0]
    c = _executed_change(change)
    same = readback.Observation({"image_urls": [BEFORE["cover_url"]]}, NOW + timedelta(hours=1))
    moved = readback.Observation({"image_urls": ["https://cf.example.test/x.jpg"]}, NOW)
    moved = readback.Observation(moved.observed, NOW + timedelta(hours=2))
    assert readback.evaluate(c, [same], NOW + timedelta(hours=49)).outcome == (
        readback.EVENT_MISMATCH
    )
    assert readback.evaluate(c, [same, moved], NOW + timedelta(hours=49)).outcome == (
        readback.EVENT_VERIFIED
    )


@pytest.mark.parametrize("kind", ["min_spend_voucher", "review_voucher"])
async def test_readback_a_voucher_list_row_matches_what_was_filled(kind):
    (job,) = await _jobs(kind)
    want = readback_compare.expected_of("voucher", job["payload"])
    assert want, "the voucher fill payload has nothing to compare"
    assert readback_compare.compare(want, dict(want))["result"] == "match"
    bent = {**want, "min_spend": float(want.get("min_spend", 0)) + 1}
    assert readback_compare.compare(want, bent)["result"] == "mismatch"


async def test_readback_a_combo_list_row_matches_what_was_filled():
    (job,) = await _jobs("bundle_deal")
    want = readback_compare.expected_of("combo", job["payload"])
    assert "tiers" in want and readback_compare.confirms(want, dict(want))
    assert not readback_compare.confirms(want, {k: v for k, v in want.items() if k != "tiers"})


async def test_readback_an_affiliate_rate_is_read_back_within_the_rounding():
    (job,) = await _jobs("affiliate_commission")
    pct = job["payload"]["commission_pct"]
    assert readback_compare.same_commission(pct, pct + 0.004)
    assert not readback_compare.same_commission(pct, pct + 1)


@pytest.mark.parametrize("kind", NO_READER_KINDS)
def test_readback_a_kind_without_a_reader_says_so(kind):
    s = kinds.spec(kind)
    assert not _readable(kind)
    # no reader: the registry names none, or names one the sheet does not use
    for change in _sheet(kind)["changes"]:
        assert not verification.confirmable(change["change_kind"])
    assert s.verify_kind is None or kind in ("combo_multi",), (
        f"{kind}: registry says verify_kind={s.verify_kind!r} but the sheet's changes "
        f"{[c['change_kind'] for c in _sheet(kind)['changes']]} have no reader"
    )


@pytest.mark.parametrize("kind", [k for k in ALL_KINDS if kinds.spec(k).verify_kind])
def test_readback_the_registry_reader_is_the_one_the_sheet_emits(kind):
    emitted = {c["change_kind"] for c in _sheet(kind)["changes"]}
    assert kinds.spec(kind).verify_kind in emitted | {"stock"}


@pytest.mark.parametrize("kind", _marked(ALL_KINDS, OWNER))
async def test_readback_live_the_connector_reads_the_object_back_as_khop(kind):
    pytest.fail(f"{kind}: needs the live Connector reading (owner sitting)")


# ------------------------------------------------------------------------------ 6. Đo lường

T0 = NOW.replace(tzinfo=None)


def _event(kind: str, etype: str = EVENT_EXECUTED, at=T0, ref="e1", **payload: Any):
    change = _sheet(kind)["changes"][0]
    body = {"change": change, "execution_ref": ref, **payload}
    return verification.Event(etype, at, ref, body)


def _measure_class(kind: str) -> str:
    """How the card's measurement starts: ``verified`` (a read-back event), ``saved`` (a saved
    reading, never a read-back event) or ``executed`` (Đã làm, no reading exists)."""
    change_kinds = {c["change_kind"] for c in _sheet(kind)["changes"]}
    if change_kinds & set(verification.SAVED_ONLY_KINDS):
        return "saved"
    return "verified" if _readable(kind) else "executed"


@pytest.mark.parametrize("kind", [k for k in ALL_KINDS if k != "mega_sale"])
def test_measure_the_start_follows_the_kinds_read_back_class(kind):
    cls = _measure_class(kind)
    done = _event(kind)
    if cls == "executed":
        clock = verification.clock_of([done], {})
        assert (clock.how, clock.start, clock.learns) == (verification.HOW_EXECUTED, T0, True)
    elif cls == "verified":
        waiting = verification.clock_of([done], {})
        assert (waiting.how, waiting.start) == (verification.HOW_WAITING, None)
        at = T0 + timedelta(hours=3)
        clock = verification.clock_of([done, _event(kind, EVENT_VERIFIED, at)], {})
        assert (clock.how, clock.start, clock.learns) == (verification.HOW_VERIFIED, at, True)
    else:
        none = verification.clock_of([done], {})
        assert (none.how, none.start) == (verification.HOW_UNCONFIRMED, None)
        found = {
            verification.META_KEY: {
                "e1": {
                    "state": verification.STATE_FOUND,
                    "rule": verification.RULE,
                    "at": (T0 + timedelta(days=1)).isoformat(),
                }
            }
        }
        clock = verification.clock_of([done], found)
        assert (clock.how, clock.start) == (verification.HOW_SAVED, T0 + timedelta(days=1))


def test_measure_the_classes_are_the_ones_the_matrix_notes_name():
    by_class: dict[str, list[str]] = {"verified": [], "saved": [], "executed": []}
    for kind in ALL_KINDS:
        if kind != "mega_sale":
            by_class[_measure_class(kind)].append(kind)
    assert set(by_class["saved"]) == {"bundle_deal", "combo_multi", "affiliate_commission"}
    assert len(by_class["verified"]) + len(by_class["saved"]) + len(by_class["executed"]) == 33


def test_measure_mega_sale_is_measured_through_its_children():
    # a mega card carries no change of its own (children do): nothing to start on its own
    assert verification.clock_of([], {}).how == verification.HOW_NOT_EXECUTED


@pytest.mark.parametrize("kind", _marked(ALL_KINDS, OWNER))
async def test_measure_live_the_measured_row_reaches_a_verdict(kind):
    pytest.fail(f"{kind}: needs a real execution and 14 to 28 measured days (owner sitting)")
