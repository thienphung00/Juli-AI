"""b1201d-fix1 D1 / D2 / D4 (independent verifier, 2026-12-01). SQLite; synthetic shop.

- D1: after a late confirmation re-reads a finished group over a longer window, every member holds
  the same current reading (stored events and every screen); a re-run writes nothing new; group
  readings never teach.
- D2: a card with no confirmed start shows no Thực tế, no verdict and no "Đã đo xong" on the card
  page, the card list and Đo lường.
- D4: a reverted card the tab counts in Đo lường is a row there too (dashes, no figure).
"""

from __future__ import annotations

import uuid
from datetime import datetime

from sqlalchemy import select

from juli_backend.models.card_events import EVENT_IMPACT_FINAL, EVENT_VERIFIED, CardEvent
from juli_backend.services.shopee_recommendations import (
    change_sets,
    service,
    store,
)
from juli_backend.services.shopee_recommendations import execution_state as es
from tests.unit import test_b1201d_do_luong as dl
from tests.unit import test_shopee_reco_learning as learn

shop = dl.shop
_every_result_is_clean = dl._every_result_is_clean


async def _card_on(session, sid, user, when):
    """An executed flash-sale card on product 1001, marked done at ``when``."""
    env = await learn.load_env(session, sid, as_of=learn.END)
    cand = learn.Candidate(
        "flash_sale",
        ("1001",),
        {"discount_pct": 15, "units": 100, "slot_days": 1},
        wiring_key="sale",
    )
    card = learn.build_card(env, cand, now=learn.NOW)
    card["measurement_plan"]["planned_days"] = 14
    card["rank"] = {"position": 1, "score": 1, "detail": {}, "mode": "x", "explore": False}
    cid = await store.save_card(
        session, sid, card, cycle=f"c-{uuid.uuid4().hex[:6]}", position=1,
        now=datetime(2026, 9, 28),
    )  # fmt: skip
    await learn.reco.publish(session, sid, [cid], now=datetime(2026, 9, 28))
    await learn.reco.decide(
        session, sid, cid, decision="approve", user_id=user.id, now=datetime(2026, 9, 29)
    )
    await learn.reco.mark_executed(session, sid, cid, now=when, executed_at=when, user_id=user.id)
    await session.commit()
    return cid


async def _late_group(session):
    """Two sets on one product, read as a group; the third card (an import) is confirmed after
    the group finished (verifier finding 1)."""
    user, _shop, sid = await learn._series_shop(session, uplift=learn.UPLIFT)
    first = await _card_on(session, sid, user, datetime(2026, 10, 1, 9))
    second = await _card_on(session, sid, user, datetime(2026, 10, 3, 9))
    late = await _card_on(session, sid, user, datetime(2026, 10, 3, 10))
    await dl._as_price_change(session, late, imported=True)
    await dl._reading(session, sid, datetime(2026, 9, 20), 100_000)
    return sid, (first, second, late)


async def test_a_late_confirmation_leaves_every_group_member_on_one_current_reading(session):
    sid, cards = await _late_group(session)
    await dl._run(session, sid)
    first_reading = {
        c: [e.payload["post_days"] for e in await dl._finals(session, c)] for c in cards
    }
    assert first_reading[cards[2]] == []  # the import was not confirmed yet

    await dl._reading(session, sid, datetime(2026, 10, 5, 4), 90_000)  # confirmed late
    await dl._run(session, sid)
    newest = {}
    for c in cards:
        last = (await dl._finals(session, c))[-1]
        newest[c] = (last.payload["impact_pct"], last.occurred_at.date(), last.payload["post_days"])
    assert len(set(newest.values())) == 1, newest

    rows = {
        r["card_id"]: r for r in (await es.measurement_states(session, sid, now=learn.NOW))["cards"]
    }
    assert {rows[str(c)]["impact_pct"] for c in cards} == {newest[cards[0]][0]}
    # one group, one window on every row (a row's own start / end stay its own: finding 6)
    windows = {
        tuple((rows[str(c)]["group"] or {}).get(k) for k in ("from", "to", "days")) for c in cards
    }
    assert len(windows) == 1 and None not in next(iter(windows)), windows
    assert {rows[str(c)]["verdict"] for c in cards} == {rows[str(cards[0])]["verdict"]}

    stored = len(list(await session.scalars(select(CardEvent).where(CardEvent.shop_id == sid))))
    again = await dl._run(session, sid)  # nothing new: nothing written, nothing learned
    after = len(list(await session.scalars(select(CardEvent).where(CardEvent.shop_id == sid))))
    assert (after, again.readings, again.observations_total) == (stored, 0, 0)
    learned = [o.ref for o in await store.load_observations(session, sid)]
    assert len(learned) == len(set(learned))  # each card at most once


async def test_an_unconfirmed_card_shows_no_figure_on_the_card_page_or_list(session):
    user, _shop, sid = await learn._series_shop(session, uplift=learn.UPLIFT)
    first, _ = await learn._executed_card(session, sid, user)
    second, _ = await learn._executed_card(session, sid, user, kind="product_discount")
    await dl._as_price_change(session, second, imported=True)
    await dl._reading(session, sid, datetime(2026, 9, 20), 100_000)
    await dl._run(session, sid)  # the set closes on the first card alone
    (cs,) = await change_sets.sets_for(session, sid)
    assert cs.status == change_sets.SET_DONE

    detail = await service.card_detail(session, sid, second, audience="seller")
    m = detail["measurement"] or {}
    assert detail["status"] == "executed"  # never "measured" ("Đã đo xong")
    assert (m.get("actual"), m.get("label"), m.get("window_closed")) == (None, None, False)
    assert m.get("group") is None and m.get("measured_with") == [] and m.get("ads_actual") is None
    assert [j for j in detail["journey"] if j["event"] == EVENT_IMPACT_FINAL] == []

    listed = await service.list_cards(session, sid, audience="seller", queue="all", now=learn.NOW)
    mine = next(c for c in listed["cards"] if c["id"] == str(second))
    assert mine["status"] == "executed" and (mine["measurement"] or {}).get("actual") is None

    # the confirmed card keeps its own figures
    own = await service.card_detail(session, sid, first, audience="seller")
    assert own["status"] == "measured" and own["measurement"]["label"]


async def test_a_confirmed_card_never_shows_a_figure_read_from_a_siblings_start(session):
    """The set was read from the first card's start before the second card was confirmed later:
    until the set is read again, the second card's page carries no figure from that start."""
    user, _shop, sid = await learn._series_shop(session, uplift=learn.UPLIFT)
    first, _ = await learn._executed_card(session, sid, user)
    second, _ = await learn._executed_card(session, sid, user, kind="product_discount")
    await dl._as_price_change(session, second, imported=True)
    await dl._reading(session, sid, datetime(2026, 9, 20), 100_000)
    await dl._run(session, sid)
    await dl._reading(session, sid, datetime(2026, 10, 25, 4), 90_000)  # confirmed, not re-read
    detail = await service.card_detail(session, sid, second, audience="seller")
    m = detail["measurement"] or {}
    assert detail["status"] == "executed"
    assert m.get("actual") is None and m.get("label") is None


def _tab_of(card) -> str | None:
    """the web demo app ``tabOfCard`` for an executed / measured card."""
    if card["status"] == "measured":
        return "do-luong"
    if card["status"] != "executed":
        return None
    return "thuc-hien" if card["verification"]["state"] == "pending" else "do-luong"


async def test_a_reverted_card_the_tab_counts_is_a_row_with_dashes(session, shop):
    seeded, ids = shop
    await dl._executed(session, seeded, ids[0], readback=False)
    await dl._executed(
        session, seeded, ids[1], change="price",
        events=((EVENT_VERIFIED, dl.T0 + dl.timedelta(hours=20)),),
    )  # fmt: skip
    await dl._stale_figures(session, seeded, ids[1])
    await store.set_meta(session, seeded.shop_id, ids[1], {"reverted": {"by": "user:x"}})
    await session.commit()
    listed = await service.list_cards(
        session, seeded.shop_id, audience="seller", queue="all", now=dl.NOW
    )
    counted = {c["id"] for c in listed["cards"] if c["id"] in {str(ids[0]), str(ids[1])}
               and _tab_of(c) == "do-luong"}  # fmt: skip
    rows = (await es.measurement_states(session, seeded.shop_id, now=dl.NOW))["cards"]
    assert {r["card_id"] for r in rows} == counted == {str(ids[0]), str(ids[1])}
    row = next(r for r in rows if r["card_id"] == str(ids[1]))
    dl._unmeasured(row)
    assert row["reverted"] is True
    detail = await service.card_detail(session, seeded.shop_id, ids[1], audience="seller")
    assert (detail["measurement"] or {}).get("actual") is None
    assert detail["status"] == "executed"


async def test_a_reverted_card_teaches_nothing(session):
    user, _shop, sid = await learn._series_shop(session, uplift=learn.UPLIFT)
    cid, _ = await learn._executed_card(session, sid, user)
    await store.set_meta(session, sid, cid, {"reverted": {"by": "user:x"}})
    await session.commit()
    report = await dl._run(session, sid)
    assert report.observations_total == 0 and await store.load_observations(session, sid) == []
