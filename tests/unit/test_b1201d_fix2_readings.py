"""b1201d verify-d2 findings 1 / 2 / 3 (independent verifier, 2026-12-01). SQLite; synthetic shop.

- 1: a set re-read alone over a shorter window (a late confirmation split the group) shows the
  reading that matches the set's current result, not the withdrawn group reading that happens to
  end later.
- 2: a re-read with the same start and window over restated stored days is written, so every
  member of the group holds the set's current reading; a re-run writes nothing new.
- 3: the Excel status follows the card's own confirmed start and measured state.
"""

from __future__ import annotations

from datetime import date, datetime, timedelta

from sqlalchemy import func, select

from juli_backend.models.card_events import CardEvent
from juli_backend.models.shop_proposals import ShopProposal
from juli_backend.services.exports import collect
from juli_backend.services.exports import ke_hoach_xlsx as kh
from juli_backend.services.exports.report_calc import DASH
from juli_backend.services.shopee_analytics import materialize
from juli_backend.services.shopee_recommendations import change_sets, store
from juli_backend.services.shopee_recommendations import execution_state as es
from tests.support.shopee_analytics import _line
from tests.unit import test_b1201d_do_luong as dl
from tests.unit import test_b1201d_fix1_measurement as fm
from tests.unit import test_shopee_reco_learning as learn

shop = dl.shop
_every_result_is_clean = dl._every_result_is_clean


async def _rows(session, sid):
    return {
        r["card_id"]: r for r in (await es.measurement_states(session, sid, now=learn.NOW))["cards"]
    }


async def _set_of(session, sid, card):
    for cs in await change_sets.sets_for(session, sid):
        if str(card) in {str(c) for c in cs.card_ids or []}:
            return cs
    raise AssertionError(f"no set holds {card}")


async def _events(session, sid) -> int:
    return int(
        await session.scalar(
            select(func.count()).select_from(CardEvent).where(CardEvent.shop_id == sid)
        )
        or 0
    )


async def test_a_set_read_again_over_a_shorter_window_shows_its_current_reading(session):
    sid, (first, _second, _late) = await fm._late_group(session)
    await dl._run(session, sid)
    await dl._reading(session, sid, datetime(2026, 10, 25, 4), 90_000)  # confirmed very late
    await dl._run(session, sid)

    cs = await _set_of(session, sid, first)
    result = cs.result or {}
    assert cs.status == change_sets.SET_DONE and result.get("impact_pct") is not None
    finals = await dl._finals(session, first)
    assert len({e.payload["post_days"] for e in finals}) > 1  # the withdrawn reading is stored

    row = (await _rows(session, sid))[str(first)]
    assert row["impact_pct"] == result["impact_pct"], (row["impact_pct"], result)
    assert row["label"] == result["label"]


async def test_a_restated_reading_over_the_same_window_reaches_every_member(session):
    user, _shop, sid = await learn._series_shop(session, uplift=learn.UPLIFT)
    first = await fm._card_on(session, sid, user, datetime(2026, 10, 1, 9))
    second = await fm._card_on(session, sid, user, datetime(2026, 10, 3, 9))
    late = await fm._card_on(session, sid, user, datetime(2026, 10, 3, 10))
    await dl._as_price_change(session, late, imported=True)
    await dl._reading(session, sid, datetime(2026, 9, 20), 100_000)
    await dl._run(session, sid)
    n = 900_000  # the stored days are restated before the late confirmation
    for off in range(4, 15):
        for _ in range(8):
            session.add(
                _line(
                    sid,
                    n,
                    date(2026, 10, 1) + timedelta(days=off),
                    "K1001",
                    original=100_000,
                    deal=100_000,
                    promo_kind="none",
                    fees=None,
                )  # fmt: skip
            )
            n += 1
    await session.commit()
    await materialize.backfill_shop(session, sid)
    await session.commit()
    await dl._reading(session, sid, datetime(2026, 10, 3, 11), 90_000)  # same day as the newest
    await dl._run(session, sid)

    results = {
        c: (await _set_of(session, sid, c)).result["impact_pct"] for c in (first, second, late)
    }
    assert len(set(results.values())) == 1, results
    rows = await _rows(session, sid)
    assert {rows[str(c)]["impact_pct"] for c in (first, second, late)} == set(results.values())

    stored = await _events(session, sid)
    again = await dl._run(session, sid)
    assert (await _events(session, sid), again.readings) == (stored, 0)


async def test_the_excel_status_follows_the_cards_own_measurement(session):
    """Finding 3: "Đã đo" only for a card whose own start is confirmed and whose measurement is
    done; an unconfirmed or reverted card reads a dash, as its Đo lường row does."""
    user, _shop, sid = await learn._series_shop(session, uplift=learn.UPLIFT)
    first, _ = await learn._executed_card(session, sid, user)
    second, _ = await learn._executed_card(session, sid, user, kind="product_discount")
    await dl._as_price_change(session, second, imported=True)
    await dl._reading(session, sid, datetime(2026, 9, 20), 100_000)
    await dl._run(session, sid)  # the set closes on the first card alone
    code = {c: (await session.get(ShopProposal, c)).code for c in (first, second)}

    async def statuses():
        out = await collect._cards_of(
            session, sid, shop="x", platform="Shopee", now=learn.NOW, names={}
        )
        return {r.code: r.status for r in out}

    got = await statuses()
    assert got[code[first]] == kh.MEASURED
    assert got[code[second]] == DASH  # never confirmed: no "Đã đo"

    await store.set_meta(session, sid, first, {"reverted": {"by": "user:x"}})
    await session.commit()
    assert (await statuses())[code[first]] == DASH
