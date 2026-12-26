"""b1201d-t2 F4a / F4b / F4c / F3 (owner 2026-12-01): every executed card is in Đo lường (the
tab's count = the rows), measured only from its confirmed start -- on the screen, in the
measuring job, in the running Thực tế and in learning. A joint reading is GMV. SQLite;
synthetic shop."""

from __future__ import annotations

import uuid
from datetime import date, datetime, timedelta
from decimal import Decimal as D
from types import SimpleNamespace

import pytest
from sqlalchemy import select, update

from juli_backend.models.card_events import (
    EVENT_EXECUTED,
    EVENT_IMPACT_FINAL,
    EVENT_MISMATCH,
    EVENT_NOT_SEEN,
    EVENT_VERIFIED,
    CardEvent,
)
from juli_backend.models.shop_proposals import ShopProposal
from juli_backend.models.shopee_plans import ShopRecoChangeSet, ShopRecoPlan
from juli_backend.models.shopee_profit import PlatformItemSnapshot
from juli_backend.services import shopee_recommendations as reco
from juli_backend.services.shopee_recommendations import (
    change_sets,
    measure,
    running,
    service,
    store,
)
from juli_backend.services.shopee_recommendations import execution_state as es
from juli_backend.services.shopee_recommendations import verification as clock
from tests.support.builders import make_shop, make_user
from tests.support.decision_rows import follow_legacy
from tests.unit import test_p100_execution_state as p100
from tests.unit import test_shopee_reco_learning as learn
from tests.unit.test_shopee_reco_routes import NOW

shop = p100.shop
T0 = p100.T0  # 2026-11-10 08:00
IMPORTED_ON = datetime(2026, 11, 10)


async def _executed(session, seeded, card_id, *, change="daily_budget", events=(), **payload):
    """An executed card: one ``executed`` event (``change``), then the given outcomes."""
    await p100._approve(session, seeded, card_id)
    await p100._event(
        session,
        seeded.shop_id,
        card_id,
        EVENT_EXECUTED,
        T0,
        {"change": {"change_kind": change}, **payload},
    )
    ref = f"{EVENT_EXECUTED}:{card_id}:{T0.isoformat()}"
    for event_type, when in events:
        await p100._event(
            session, seeded.shop_id, card_id, event_type, when, {"execution_ref": ref}
        )
    await session.execute(
        update(ShopProposal).where(ShopProposal.id == card_id).values(status="executed")
    )
    await follow_legacy(session, [card_id])
    await session.commit()
    return ref


async def _stale_figures(session, seeded, card_id, *, status="done"):
    """What an older release stored: a figure and a verdict read from the recorded date."""
    metric = {"thuc_te": 5.0, "hien_tai": 4.0, "delta": 1.0, "delta_pct": 25.0}
    actual = {
        "metrics": {k: dict(metric) for k in running.METRICS},
        "days_measured": 3,
        "days": 7,
        "label": "Đã đo 3/7 ngày",
        "final": False,
        "from": "2026-11-10",
        "to": "2026-11-12",
        "base_to": "2026-11-09",
    }
    session.add(
        ShopRecoChangeSet(
            id=uuid.uuid4(),
            shop_id=seeded.shop_id,
            scope="product",
            product_id=f"p-{card_id}",
            executed_on=T0.date(),
            started_at=IMPORTED_ON,
            card_ids=[str(card_id)],
            window_days=7,
            window_source="auto",
            status=status,
            with_shop_wide=False,
            predicted={},
            result={"actual": actual, "label": "Đo xong sau 7 ngày"},
            created_at=T0,
            updated_at=T0,
        )
    )
    await p100._event(
        session,
        seeded.shop_id,
        card_id,
        EVENT_IMPACT_FINAL,
        IMPORTED_ON + timedelta(days=7),
        {"impact_pct": 0.5, "post_days": 7},
    )
    await session.commit()


async def _saved_at(session, seeded, card_id, ref, when):
    await store.set_meta(
        session,
        seeded.shop_id,
        card_id,
        {
            clock.META_KEY: {
                ref: {"state": clock.STATE_FOUND, "at": when.isoformat(), "rule": clock.RULE}
            }
        },
    )
    await session.commit()


async def _row(session, seeded, card_id, *, now=NOW):
    out = await es.measurement_states(session, seeded.shop_id, now=now)
    rows = [c for c in out["cards"] if c["card_id"] == str(card_id)]
    return rows[0] if rows else None


def _unmeasured(row):
    assert row is not None, "the executed card must be listed"
    assert (row["started"], row["ends"], row["days_measured"]) == (None, None, None)
    assert (row["verdict"], row["done"]) == (es.VERDICT_NONE, False)
    assert row["impact_pct"] is None and row["metrics"] == [] and row["actual"] is None
    assert row["ads_actual"] is None and row["label"] is None
    assert row["group"] is None and row["measured_with"] == []
    assert set(row["band"].values()) == {None} and set(row["lift"].values()) == {None}


# ------------------------------------------------------------------ the screen, per state

UNCONFIRMED = {
    "imported": {"readback": False},
    "mismatch": {"events": ((EVENT_MISMATCH, T0 + timedelta(hours=48)),)},
    "not_seen": {"events": ((EVENT_NOT_SEEN, T0 + timedelta(hours=48)),)},
}


@pytest.mark.parametrize("state", sorted(UNCONFIRMED))
async def test_an_unconfirmed_card_is_listed_with_dashes_and_no_figure(session, shop, state):
    seeded, ids = shop
    await _executed(session, seeded, ids[1], **UNCONFIRMED[state])
    await _stale_figures(session, seeded, ids[1])
    row = await _row(session, seeded, ids[1])
    assert row is not None
    _unmeasured(row)


async def test_an_executed_card_without_an_execution_event_is_listed_unmeasured(session, shop):
    seeded, ids = shop
    await p100._approve(session, seeded, ids[1])
    await session.execute(
        update(ShopProposal).where(ShopProposal.id == ids[1]).values(status="executed")
    )
    await follow_legacy(session, [ids[1]])
    await session.commit()
    row = await _row(session, seeded, ids[1])
    assert row is not None
    _unmeasured(row)


async def test_an_imported_card_starts_at_the_saved_reading_not_at_its_date(session, shop):
    seeded, ids = shop
    ref = await _executed(session, seeded, ids[1], readback=False)
    await _stale_figures(session, seeded, ids[1])
    await _saved_at(session, seeded, ids[1], ref, datetime(2026, 11, 13, 4))
    row = await _row(session, seeded, ids[1], now=datetime(2026, 11, 15, 8))
    assert (row["started"], row["days_measured"]) == ("2026-11-13", 2)
    # the stored reading and the running figure of the recorded date are not the card's
    assert (row["verdict"], row["done"]) == (es.VERDICT_RUNNING, False)
    assert row["impact_pct"] is None and row["actual"] is None and row["label"] is None


@pytest.mark.parametrize("outcome", [EVENT_MISMATCH, EVENT_NOT_SEEN])
async def test_a_failed_read_back_confirmed_later_is_measured_from_that_reading(
    session, shop, outcome
):
    seeded, ids = shop
    ref = await _executed(session, seeded, ids[1], events=((outcome, T0 + timedelta(hours=48)),))
    await _saved_at(session, seeded, ids[1], ref, datetime(2026, 11, 14, 4))
    row = await _row(session, seeded, ids[1], now=datetime(2026, 11, 15, 8))
    assert (row["started"], row["days_measured"]) == ("2026-11-14", 1)


async def test_a_verified_card_and_a_kind_without_read_back_keep_their_start(session, shop):
    seeded, ids = shop
    await _executed(session, seeded, ids[1], events=((EVENT_VERIFIED, T0 + timedelta(hours=20)),))
    # a kind the Connector cannot read (this was affiliate_commission until owner #270, which
    # makes the commission wait for a saved reading)
    await _executed(session, seeded, ids[2], change="add_on", readback=False)
    assert (await _row(session, seeded, ids[1]))["started"] == "2026-11-11"
    assert (await _row(session, seeded, ids[2]))["started"] == "2026-11-10"


def _tab_of(card) -> str:
    """The tab badge's rule (the web demo app ``tabOfCard``) for an executed card."""
    if card["status"] == "measured":
        return "do-luong"
    return "thuc-hien" if card["verification"]["state"] == "pending" else "do-luong"


async def test_the_tab_count_equals_the_rows(session, shop):
    seeded, ids = shop
    await _executed(session, seeded, ids[0], **UNCONFIRMED["imported"])
    await _executed(session, seeded, ids[1], **UNCONFIRMED["mismatch"])
    await _executed(session, seeded, ids[2], **UNCONFIRMED["not_seen"])
    await _executed(session, seeded, ids[3], change="price")  # pending: still in Thực hiện
    listed = await service.list_cards(
        session, seeded.shop_id, audience="seller", queue="all", now=NOW
    )
    done = {str(i) for i in ids}
    counted = {c["id"] for c in listed["cards"] if c["id"] in done and _tab_of(c) == "do-luong"}
    rows = (await es.measurement_states(session, seeded.shop_id, now=NOW))["cards"]
    assert {r["card_id"] for r in rows} == counted == {str(i) for i in ids[:3]}
    doing = (await es.execution_states(session, seeded.shop_id, now=NOW))["cards"]
    assert [c["card_id"] for c in doing] == [str(ids[3])]


async def test_a_reverted_card_is_listed_with_dashes(session, shop):
    """Changed by b1201d-fix1 D4: the web tab (`tabOfCard`) counts a reverted executed card in Đo
    lường, so it is a row there too (dashes, never measured); before, it was left out and the
    tab's count was one more than the rows."""
    seeded, ids = shop
    await _executed(session, seeded, ids[1], readback=False)
    await store.set_meta(session, seeded.shop_id, ids[1], {"reverted": {"by": "user:x"}})
    await session.commit()
    row = await _row(session, seeded, ids[1])
    _unmeasured(row)
    assert row["reverted"] is True


# ------------------------------------------------------------------ F3: a joint reading is GMV


def _joint_row(**kw):
    return es.measurement_row(
        p100._card("aov"),
        started=datetime(2026, 10, 1),
        today=date(2026, 11, 13),
        window_days=30,
        window_closed=True,
        reading={"impact_pct": 3.0, "joint": True},
        final=True,
        **kw,
    )


def test_a_joint_reading_is_labelled_gmv_and_never_judged_against_the_card_metrics_range():
    row = _joint_row()
    assert row["metrics"] == [{"metric": "gmv", "change_pct": 3.0}]
    assert row["verdict"] == es.VERDICT_NONE  # a + 300 % GMV change is not "above" an AOV range
    assert row["actual"] is None and set(row["lift"].values()) == {None}


def test_a_joint_readings_verdict_is_the_running_actuals_profit_verdict():
    assert _joint_row(actual_verdict="duoi_khoang")["verdict"] == es.VERDICT_BELOW


# ------------------------------------------------------------------ groups on confirmed starts


def test_sets_are_grouped_and_dated_by_their_confirmed_start():
    from tests.unit.test_shopee_reco_running import START, _cs

    early, late, never = _cs(START, 7), _cs(START + timedelta(days=1), 7), _cs(START, 7)
    starts = {early.id: START + timedelta(days=20), late.id: START + timedelta(days=22)}
    (group,) = running.group_sets([early, late, never], starts)
    assert [s.id for s in group.sets] == [early.id, late.id]
    assert group.start == START + timedelta(days=20)
    assert group.end_excl == START + timedelta(days=29)


# ------------------------------------------------------------------ the job and learning


@pytest.fixture(autouse=True)
def _every_result_is_clean(monkeypatch):
    async def clean(*a, **k):
        return []

    monkeypatch.setattr(measure, "clean_reasons", clean)


PRICE = {
    "change_kind": "price",
    "target": {"item_id": "1001"},
    "expected": {"current_price": 90_000},
}
JOB_NOW = learn.NOW  # 2026-10-31


async def _price_card(session, *, imported=True):
    user, _shop, sid = await learn._series_shop(session, uplift=learn.UPLIFT)
    cid, card = await learn._executed_card(session, sid, user)
    await _as_price_change(session, cid, imported=imported)
    return sid, cid


async def _as_price_change(session, cid, *, imported):
    event = (
        await session.scalars(
            select(CardEvent).where(CardEvent.card_id == cid, CardEvent.event_type == "executed")
        )
    ).one()
    extra = {"readback": False, "imported": True} if imported else {}
    event.payload = {**event.payload, "change": dict(PRICE), **extra}
    if imported:
        event.occurred_at = datetime(2026, 10, 1)
    await session.commit()


async def _reading(session, sid, when, price):
    session.add(
        PlatformItemSnapshot(
            shop_id=sid,
            platform="shopee",
            item_id="1001",
            variation_id="",
            captured_at=when,
            current_price=D(price),
            list_price=D(100_000),
            image_urls=[],
            image_hashes=[],
            category_path=[],
            source="extension",
            source_rank=1,
        )
    )
    await session.commit()


async def _run(session, sid, now=JOB_NOW):
    report = await reco.run_learning(session, sid, now=now, include_natural=False)
    await session.commit()
    assert report.failures.total == 0, report.failures.by_step
    return report


async def _finals(session, cid):
    return list(
        await session.scalars(
            select(CardEvent)
            .where(CardEvent.card_id == cid, CardEvent.event_type == EVENT_IMPACT_FINAL)
            .order_by(CardEvent.occurred_at)
        )
    )


async def test_an_unconfirmed_import_gets_no_figure_no_verdict_and_teaches_nothing(session):
    sid, cid = await _price_card(session)
    await _reading(session, sid, datetime(2026, 9, 20), 100_000)
    report = await _run(session, sid)
    (cs,) = await change_sets.sets_for(session, sid)
    assert cs.status == change_sets.SET_MEASURING and not cs.result
    assert await _finals(session, cid) == [] and report.observations_total == 0


async def test_a_figure_read_from_the_recorded_date_is_withdrawn_then_remeasured(session):
    user, _shop, sid = await learn._series_shop(session, uplift=learn.UPLIFT)
    cid, _card = await learn._executed_card(session, sid, user)
    await _run(session, sid)  # the old rule: read and learned from the execution date
    (cs,) = await change_sets.sets_for(session, sid)
    assert cs.status == change_sets.SET_DONE
    assert len(await store.load_observations(session, sid)) == 1

    await _as_price_change(session, cid, imported=True)  # it can be confirmed, and is not yet
    await _reading(session, sid, datetime(2026, 9, 20), 100_000)
    report = await _run(session, sid)
    await session.refresh(cs)
    assert cs.status == change_sets.SET_MEASURING and not cs.result
    assert report.observations_total == 0 and await store.load_observations(session, sid) == []

    await _reading(session, sid, datetime(2026, 10, 5, 4), 90_000)  # the Connector saw it
    report = await _run(session, sid)
    await session.refresh(cs)
    assert cs.status == change_sets.SET_DONE
    new = (await _finals(session, cid))[-1]
    assert (new.occurred_at.date(), new.payload["post_days"]) == (date(2026, 10, 19), 14)
    assert new.payload["clock"] == clock.HOW_SAVED
    assert cs.result["measurement"]["window"]["from"] == "2026-10-06"
    assert report.observations_total == 1
    (obs,) = await store.load_observations(session, sid)
    assert obs.measured == pytest.approx(new.payload["impact_pct"])


async def test_the_running_actual_starts_at_the_confirmed_day(session):
    sid, _cid = await _price_card(session)
    await _reading(session, sid, datetime(2026, 9, 20), 100_000)
    await _reading(session, sid, datetime(2026, 10, 25, 4), 90_000)
    await _run(session, sid)
    (cs,) = await change_sets.sets_for(session, sid)
    actual = cs.result["actual"]
    assert (actual["from"], actual["base_to"]) == ("2026-10-25", "2026-10-24")
    assert actual["days_measured"] == 7 and cs.status == change_sets.SET_MEASURING


async def test_a_failed_read_back_confirmed_later_is_measured_but_never_learned(session):
    sid, cid = await _price_card(session, imported=False)
    await p100._event(session, sid, cid, EVENT_MISMATCH, datetime(2026, 10, 3, 9), {"observed": {}})
    await session.commit()
    await _reading(session, sid, datetime(2026, 9, 20), 100_000)
    await _reading(session, sid, datetime(2026, 10, 5, 4), 90_000)
    report = await _run(session, sid)
    (final,) = await _finals(session, cid)
    assert final.occurred_at.date() == date(2026, 10, 19)
    assert report.observations_total == 0 and await store.load_observations(session, sid) == []
    (cs,) = await change_sets.sets_for(session, sid)
    assert cs.result["clean"] is False


async def test_an_unconfirmed_card_in_a_set_does_not_enter_the_other_cards_reading(session):
    user, _shop, sid = await learn._series_shop(session, uplift=learn.UPLIFT)
    first, _ = await learn._executed_card(session, sid, user)
    second, _ = await learn._executed_card(session, sid, user, kind="product_discount")
    (cs,) = await change_sets.sets_for(session, sid)
    assert sorted(cs.card_ids) == sorted([str(first), str(second)])
    await _as_price_change(session, second, imported=True)
    report = await _run(session, sid)
    assert len(await _finals(session, first)) == 1 and await _finals(session, second) == []
    # another change ran with it: shown, kept as a bundle, never pooled into the kind's factor
    (obs,) = await store.load_observations(session, sid)
    assert obs.ref == str(first) and obs.bundle and report.observations_total == 1
    await session.refresh(cs)
    assert cs.status == change_sets.SET_DONE and cs.result["joint"] is False


async def test_a_plan_with_an_unconfirmed_card_gets_no_shop_result(session):
    sid, _cid = await _price_card(session)
    (cs,) = await change_sets.sets_for(session, sid)
    plan = ShopRecoPlan(
        id=uuid.uuid4(),
        shop_id=sid,
        code="KH-1",
        status="executed",
        aggregate={"today": {"gmv_30d": 1}, "dgmv_month": {"total": {}}},
        created_at=datetime(2026, 9, 28),
        updated_at=datetime(2026, 9, 28),
    )
    session.add(plan)
    cs.plan_id, cs.status = plan.id, change_sets.SET_DONE
    await session.commit()
    report = measure.LearningReport()
    assert await measure.read_plan_totals(session, sid, JOB_NOW.date(), report) == 0
    assert "shop_result" not in plan.aggregate


async def test_a_card_confirmed_after_its_set_closed_reopens_it_and_is_read_from_then(session):
    """Never "Đo xong" on the other card's figure: the set runs again from the later start."""
    user, _shop, sid = await learn._series_shop(session, uplift=learn.UPLIFT)
    first, _ = await learn._executed_card(session, sid, user)
    second, _ = await learn._executed_card(session, sid, user, kind="product_discount")
    await _as_price_change(session, second, imported=True)
    await _reading(session, sid, datetime(2026, 9, 20), 100_000)
    await _run(session, sid)  # only the first card is confirmed: its set closes
    (cs,) = await change_sets.sets_for(session, sid)
    assert cs.status == change_sets.SET_DONE and cs.result["joint"] is False

    await _reading(session, sid, datetime(2026, 10, 5, 4), 90_000)
    await _run(session, sid)
    await session.refresh(cs)
    assert (cs.status, cs.result["joint"]) == (change_sets.SET_DONE, True)
    assert cs.result["measurement"]["window"]["from"] == "2026-10-06"
    new = (await _finals(session, second))[-1]
    assert (new.occurred_at.date(), new.payload["joint"]) == (date(2026, 10, 19), True)
    again = await _run(session, sid)  # stable: nothing is withdrawn or read a second time
    assert again.readings == 0 and len(await _finals(session, second)) == 1


async def test_a_late_confirmation_in_a_finished_group_reopens_the_whole_group(
    session, monkeypatch
):
    """Both sets of a closed group run again, together, in the same run; no old figure stays."""
    sid = (await make_shop(session, await make_user(session), platform="shopee")).id
    first_card, second_card, late_card = (str(uuid.uuid4()) for _ in range(3))
    days = [date(2026, 10, 1), date(2026, 10, 3)]
    members = [{"card_id": c, "code": None} for c in (first_card, second_card)]
    sets = []
    for day, cards in zip(days, ([first_card], [second_card, late_card]), strict=True):
        cs = ShopRecoChangeSet(
            id=uuid.uuid4(), shop_id=sid, scope="product", product_id="1",
            executed_on=day, started_at=datetime.combine(day, datetime.min.time()),
            card_ids=cards, window_days=14, window_source="auto",
            status=change_sets.SET_DONE, with_shop_wide=False, predicted={},
            created_at=datetime(2026, 10, 1), updated_at=datetime(2026, 10, 1),
        )  # fmt: skip
        session.add(cs)
        sets.append(cs)
    ids = [str(s.id) for s in sets]
    for cs in sets:
        cs.result = {
            "group": {"id": ids[0], "change_sets": ids, "members": members},
            "measurement": {"window": {"from": "2026-10-02"}},
            "joint": True,
            "impact_pct": 1.0,
        }
    await session.flush()
    confirmed = {first_card: days[0], second_card: days[1], late_card: date(2026, 10, 9)}

    async def starts(_session, _shop_id, rows):
        return {s.id: clock.SetStart({c: confirmed[c] for c in s.card_ids}) for s in rows}

    async def executed(_session, _shop_id, **_kw):
        return [(SimpleNamespace(id=c, code=None), {}) for c in confirmed]

    monkeypatch.setattr(clock, "set_starts", starts)
    monkeypatch.setattr(store, "list_cards", executed)
    grouping = await running.regroup(session, sid, datetime(2026, 10, 20))
    assert grouping.grouped_ids == {s.id for s in sets}
    for cs in sets:
        assert cs.status == change_sets.SET_MEASURING
        assert "impact_pct" not in cs.result and "measurement" not in cs.result
        assert late_card in {m["card_id"] for m in cs.result["group"]["members"]}
