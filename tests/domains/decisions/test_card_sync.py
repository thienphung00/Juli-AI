"""ETL-B5 card sync (spec G-1217-bottleneck-engine v3 §6.1 rule 6 and rule 9, §9, §10 A3).

Each scenario of design note §11f that card sync owns is a run over a sequence of end days, fed
the judged signal days (``card_sync.Day``) the chain reads from ``bottleneck_signals``; the
assertions are on the ``decision_cards`` rows the real writer leaves. The engine-side scenarios
(S2 blip, S5 immaterial, S6 / S7 shop vs product cut, S10 second metric) belong to the engine
tests. Synthetic shop, items and figures only.
"""

from __future__ import annotations

import uuid
from datetime import date, datetime, timedelta
from decimal import Decimal as D

import pytest
from sqlalchemy import select

from juli_backend.domains.decisions import card_sync, states, writer
from juli_backend.models.decision_cards import DecisionCard
from juli_backend.services.shop_proposals import lifecycle

pytestmark = pytest.mark.anyio

D0 = date(2026, 12, 1)
NOW = datetime(2026, 12, 1, 3, 0, 0)
CTOR = ("product", "item-1", "ctor")
VIEWS = ("product", "item-1", "views")
SHOP_CTOR = ("shop", "", "ctor")


def _day(n: int, signals=None, *, skipped=(), stale=False) -> card_sync.Day:
    return card_sync.Day(
        end_day=D0 + timedelta(days=n),
        stale=stale,
        signals=dict(signals or {}),
        skipped=frozenset(skipped),
    )


def _fig(gmv: int = 1_000_000, *, path: str = "a", reference: str = "0.10", rank: int = 1):
    return card_sync.Figures(
        path=path,
        kind="funnel",
        rank=rank,
        current=D("0.05"),
        reference=D(reference),
        bound=D("0.08"),
        sigma=D("0.01"),
        drop_pct=50.0,
        delta_gmv=D(gmv),
        delta_profit=None,
        share_of_period_gmv=0.05,
        strategies=({"name": "voucher", "level": "shop", "write": "W", "trade_off": []},),
    )


class Run:
    """Card sync over consecutive end days, the previous judged day carried forward."""

    def __init__(self, session, shop_id, *, window: int = 7, platform: str = "shopee"):
        self.session, self.shop_id, self.window, self.platform = session, shop_id, window, platform
        self.days: dict[int, card_sync.Day | None] = {}

    async def on(self, n: int, day: card_sync.Day | None, *, window: int | None = None):
        self.days[n] = day
        counts = await card_sync.sync(
            self.session,
            self.shop_id,
            platform=self.platform,
            window_days=window or self.window,
            today=day,
            previous=self.days.get(n - 1),
            now=NOW + timedelta(days=n),
            shadow=False,  # a switched-on shop; the shadow mode: tests/unit/test_b5_card_sync_chain
        )
        await self.session.flush()
        return counts


async def _cards(session, shop_id, key=None) -> list[DecisionCard]:
    rows = (
        await session.scalars(
            select(DecisionCard)
            .where(DecisionCard.shop_id == shop_id)
            .order_by(DecisionCard.created_at, DecisionCard.id)
        )
    ).all()
    if key is None:
        return list(rows)
    return [r for r in rows if (r.level, r.item_id or "", r.metric) == key]


def _open(cards):
    return [c for c in cards if c.status in states.OPEN_STATUSES and c.closed_at is None]


def _engine(card: DecisionCard) -> dict:
    return card.meta[card_sync.META_KEY]


async def _seller(session, card: DecisionCard, name: str, n: int) -> None:
    """What the seller's move will do on an engine card (the writer's move, as a route would)."""
    await writer.move_bottleneck_card(session, card.shop_id, card.id, name, now=NOW + timedelta(n))
    await session.flush()


# -- S1 normal --------------------------------------------------------------------------------


async def test_s1_created_updated_then_approved_and_measured(session, shop):
    run = Run(session, shop.id)
    counts = await run.on(0, _day(0, {CTOR: _fig(1_000_000)}))
    assert counts.created == 1
    (card,) = await _cards(session, shop.id, CTOR)
    assert (card.status, card.origin, card.level, card.item_id, card.metric) == (
        "sent",
        "engine",
        "product",
        "item-1",
        "ctor",
    )
    assert card.platform == "shopee" and card.sent_at == NOW
    assert _engine(card)["figures"]["delta_gmv"] == "1000000"

    counts = await run.on(1, _day(1, {CTOR: _fig(900_000)}))
    assert (counts.created, counts.updated) == (0, 1)
    await session.refresh(card)
    assert _engine(card)["figures"]["delta_gmv"] == "900000"
    assert _engine(card)["end_day"] == (D0 + timedelta(1)).isoformat()

    await _seller(session, card, "approve", 2)
    for n in range(3, 20):  # plan + measure: no second card, numbers kept as approved
        counts = await run.on(n, _day(n, {CTOR: _fig(2_000_000)}))
        assert counts.created == 0 and counts.skipped_running == 1
    await _seller(session, card, "execute", 20)
    await run.on(21, _day(21, {CTOR: _fig(2_000_000)}))
    await writer.measure(session, card.id, now=NOW + timedelta(22))
    await session.flush()
    cards = await _cards(session, shop.id, CTOR)
    assert [c.status for c in cards] == ["measured"]
    assert _engine(cards[0])["figures"]["delta_gmv"] == "900000"


# -- S3 short dip, S4 flicker, S15 late correction ---------------------------------------------


async def test_s3_two_clear_days_in_a_row_close_the_card_as_resolved(session, shop):
    run = Run(session, shop.id)
    await run.on(0, _day(0, {CTOR: _fig()}))
    await run.on(1, _day(1, {CTOR: _fig()}))
    await run.on(2, _day(2, {CTOR: _fig()}))
    counts = await run.on(3, _day(3))
    assert counts.resolved == 0
    assert len(_open(await _cards(session, shop.id, CTOR))) == 1
    counts = await run.on(4, _day(4))
    assert counts.resolved == 1
    (card,) = await _cards(session, shop.id, CTOR)
    assert (card.status, card.withdrawn_reason) == ("withdrawn", card_sync.REASON_RESOLVED)


async def test_s4_flicker_keeps_the_same_card_open(session, shop):
    run = Run(session, shop.id)
    await run.on(0, _day(0, {CTOR: _fig()}))
    await run.on(1, _day(1))
    counts = await run.on(2, _day(2, {CTOR: _fig()}))
    assert (counts.created, counts.updated, counts.resolved) == (0, 1, 0)
    await run.on(3, _day(3))
    cards = await _cards(session, shop.id, CTOR)
    assert len(cards) == 1 and cards[0].status == "sent"


async def test_a_skipped_key_is_not_a_clear_day(session, shop):
    """``skipped`` = not evaluable today (unknown), never "the signal is gone"."""
    run = Run(session, shop.id)
    await run.on(0, _day(0, {CTOR: _fig()}))
    await run.on(1, _day(1, skipped={CTOR}))
    await run.on(2, _day(2))
    assert len(_open(await _cards(session, shop.id, CTOR))) == 1


async def test_a_day_with_no_judged_marker_is_not_a_clear_day(session, shop):
    run = Run(session, shop.id)
    await run.on(0, _day(0, {CTOR: _fig()}))
    counts = await run.on(1, None)
    assert counts.not_judged == 1
    await run.on(2, _day(2))
    assert len(_open(await _cards(session, shop.id, CTOR))) == 1


async def test_s15_a_late_correction_updates_then_closes_after_two_clear_days(session, shop):
    run = Run(session, shop.id)
    await run.on(0, _day(0, {CTOR: _fig(1_000_000)}))
    await run.on(1, _day(1, {CTOR: _fig(1_000_000)}))
    # a late settlement rewrites end day 1: the drop is now smaller, then under the cut
    await run.on(1, _day(1, {CTOR: _fig(600_000)}))
    (card,) = await _cards(session, shop.id, CTOR)
    assert _engine(card)["figures"]["delta_gmv"] == "600000"
    await run.on(1, _day(1))
    assert len(_open(await _cards(session, shop.id, CTOR))) == 1  # one clear day only
    counts = await run.on(2, _day(2))
    assert counts.resolved == 1
    assert (await _cards(session, shop.id, CTOR))[0].withdrawn_reason == card_sync.REASON_RESOLVED


# -- S8 shop card later explained by product cards ----------------------------------------------


async def test_s8_a_shop_card_explained_by_product_cards_closes_on_the_clear_day_rule(
    session, shop
):
    """The engine writes no row for a shop key the products explain >= 50 % (chain.py rule 3), so
    the table cannot tell "explained" from "recovered": the shop card closes through the
    2-clear-day rule (``resolved``), never next to a duplicate; the product cards are created."""
    run = Run(session, shop.id)
    await run.on(0, _day(0, {SHOP_CTOR: _fig(1_000_000, path="shop_card")}))
    product = {("product", f"item-{i}", "ctor"): _fig(400_000, rank=i) for i in (1, 2)}
    counts = await run.on(1, _day(1, product))
    assert counts.created == 2
    await run.on(2, _day(2, product))
    (shop_card,) = await _cards(session, shop.id, SHOP_CTOR)
    assert (shop_card.status, shop_card.withdrawn_reason, shop_card.item_id) == (
        "withdrawn",
        card_sync.REASON_RESOLVED,
        None,
    )
    assert len(_open(await _cards(session, shop.id))) == 2


# -- S9 worse, S16 thin product gets its own baseline -------------------------------------------


async def test_s9_a_growing_drop_updates_the_same_card_tagged_worse(session, shop):
    run = Run(session, shop.id)
    await run.on(0, _day(0, {CTOR: _fig(1_000_000, path="b")}))
    await run.on(1, _day(1, {CTOR: _fig(1_500_000, path="b")}))
    (card,) = await _cards(session, shop.id, CTOR)
    assert _engine(card)["worse"] is True and _engine(card)["label"] == card_sync.LABEL_WORSE
    await run.on(1, _day(1, {CTOR: _fig(1_500_000, path="b")}))  # a rerun keeps the day's tag
    assert _engine(card)["worse"] is True
    await run.on(2, _day(2, {CTOR: _fig(1_400_000, path="b")}))
    await session.refresh(card)
    assert _engine(card)["worse"] is False and _engine(card)["label"] is None
    await run.on(3, _day(3, {CTOR: _fig(1_400_000, path="critical")}))  # (b) -> critical
    await session.refresh(card)
    assert _engine(card)["worse"] is True
    assert len(await _cards(session, shop.id)) == 1


async def test_s16_the_reference_moves_to_the_own_baseline_on_the_same_card(session, shop):
    run = Run(session, shop.id)
    await run.on(0, _day(0, {CTOR: _fig(path="thin_b", reference="0.12")}))
    await run.on(1, _day(1, {CTOR: _fig(path="a", reference="0.09")}))
    (card,) = await _cards(session, shop.id, CTOR)
    assert (_engine(card)["figures"]["path"], _engine(card)["figures"]["reference"]) == (
        "a",
        "0.09",
    )


# -- S11 approved and running --------------------------------------------------------------------


@pytest.mark.parametrize("moves", [("approve",), ("approve", "execute")])
async def test_s11_no_new_card_on_a_running_key_other_metrics_still_get_cards(session, shop, moves):
    run = Run(session, shop.id)
    await run.on(0, _day(0, {CTOR: _fig()}))
    (card,) = await _cards(session, shop.id, CTOR)
    for name in moves:
        await _seller(session, card, name, 1)
    counts = await run.on(2, _day(2, {CTOR: _fig(), VIEWS: _fig(rank=2)}))
    assert (counts.created, counts.skipped_running) == (1, 1)
    assert len(await _cards(session, shop.id, CTOR)) == 1
    assert len(await _cards(session, shop.id, VIEWS)) == 1
    for n in range(3, 40):  # never expires nor resolves while running
        await run.on(n, _day(n))
    await session.refresh(card)
    assert card.status == moves[-1].replace("approve", "approved").replace("execute", "executed")


def test_s11_running_statuses_are_the_ones_lifecycle_derive_calls_running_or_measuring():
    """Brief: "being measured" is derived (``lifecycle.derive``); card sync blocks a key on the
    statuses that derive to a running / measuring state, and only those."""
    running = {
        lifecycle.STATE_APPROVED,
        lifecycle.STATE_SCHEDULED,
        lifecycle.STATE_EXECUTING,
        lifecycle.STATE_FAILED,
        lifecycle.STATE_EXECUTED,
        lifecycle.STATE_LIVE,
        lifecycle.STATE_MEASURING,
        lifecycle.STATE_OVERDUE,
    }
    today = D0
    derived = {
        s
        for s in states.STATUSES
        if lifecycle.derive(
            lifecycle.CardFacts(status=s, clock_day=today - timedelta(3)), today
        ).state
        in running
    } | {
        s
        for s in states.STATUSES
        if lifecycle.derive(lifecycle.CardFacts(status=s), today).state in running
    }
    assert derived == set(card_sync.RUNNING_STATUSES)


# -- S12 ignored, S13 dismissed ------------------------------------------------------------------


async def test_s12_an_ignored_card_expires_after_one_window_then_a_new_card_comes(session, shop):
    run = Run(session, shop.id)
    for n in range(0, 7):
        counts = await run.on(n, _day(n, {CTOR: _fig()}))
        assert counts.expired == 0
    counts = await run.on(7, _day(7, {CTOR: _fig(1_200_000)}))
    assert (counts.expired, counts.created) == (1, 0)
    (old,) = await _cards(session, shop.id, CTOR)
    assert (old.status, old.withdrawn_reason) == ("withdrawn", card_sync.REASON_EXPIRED)
    counts = await run.on(8, _day(8, {CTOR: _fig(1_300_000)}))
    assert counts.created == 1
    old, new = await _cards(session, shop.id, CTOR)
    assert new.status == "sent" and _engine(new)["figures"]["delta_gmv"] == "1300000"


async def test_s12_the_clock_follows_the_window_length(session, shop):
    run = Run(session, shop.id, window=30)
    for n in range(0, 30):
        assert (await run.on(n, _day(n, {CTOR: _fig()}))).expired == 0
    assert (await run.on(30, _day(30, {CTOR: _fig()}))).expired == 1


async def test_s13_a_dismissed_card_closes_and_the_next_run_creates_a_new_one(session, shop):
    run = Run(session, shop.id)
    await run.on(0, _day(0, {CTOR: _fig()}))
    (card,) = await _cards(session, shop.id, CTOR)
    await _seller(session, card, "reject", 1)  # "Bỏ qua"
    counts = await run.on(1, _day(1, {CTOR: _fig(1_100_000)}))
    assert counts.created == 1
    old, new = await _cards(session, shop.id, CTOR)
    assert (old.status, new.status) == ("rejected", "sent")


# -- S14 stale data --------------------------------------------------------------------------------


async def test_s14_stale_data_no_new_cards_numbers_stay_and_the_clock_pauses(session, shop):
    run = Run(session, shop.id)
    await run.on(0, _day(0, {CTOR: _fig(1_000_000)}))
    for n in range(1, 4):
        await run.on(n, _day(n, {CTOR: _fig(1_000_000)}))
    for n in range(4, 14):  # ten stale days: more than the window
        counts = await run.on(n, _day(n, {CTOR: _fig(5_000_000), VIEWS: _fig()}, stale=True))
        assert (counts.created, counts.updated, counts.expired) == (0, 0, 0)
        assert counts.skipped_stale == 2
    (card,) = await _cards(session, shop.id)
    assert card.status == "sent" and _engine(card)["figures"]["delta_gmv"] == "1000000"
    assert _engine(card)["stale"] is True
    assert _engine(card)["end_day"] == (D0 + timedelta(3)).isoformat()  # dữ liệu đến ngày
    for n in range(14, 17):  # fresh again: the clock resumes at 3 of 7
        assert (await run.on(n, _day(n, {CTOR: _fig()}))).expired == 0
    assert _engine(card)["stale"] is False
    assert (await run.on(17, _day(17, {CTOR: _fig()}))).expired == 1


async def test_s14_two_clear_days_need_fresh_data(session, shop):
    run = Run(session, shop.id)
    await run.on(0, _day(0, {CTOR: _fig()}))
    await run.on(1, _day(1, stale=True))
    await run.on(2, _day(2))
    assert len(_open(await _cards(session, shop.id, CTOR))) == 1


# -- S17 window changed in Settings ------------------------------------------------------------


async def test_s17_window_change_recomputes_or_closes_unanswered_cards(session, shop):
    run = Run(session, shop.id)
    await run.on(0, _day(0, {CTOR: _fig(), VIEWS: _fig(rank=2), SHOP_CTOR: _fig(rank=3)}))
    (approved,) = await _cards(session, shop.id, SHOP_CTOR)
    await _seller(session, approved, "approve", 0)
    counts = await run.on(1, _day(1, {CTOR: _fig(3_000_000)}), window=30)
    assert (counts.updated, counts.window_changed) == (1, 1)
    (ctor,) = await _cards(session, shop.id, CTOR)
    assert _engine(ctor)["window_days"] == 30
    assert _engine(ctor)["figures"]["delta_gmv"] == "3000000"
    (views,) = await _cards(session, shop.id, VIEWS)
    assert (views.status, views.withdrawn_reason) == ("withdrawn", card_sync.REASON_WINDOW)
    await session.refresh(approved)
    assert approved.status == "approved" and _engine(approved)["window_days"] == 7


# -- rule 9 manual cards -------------------------------------------------------------------------


@pytest.mark.parametrize("origin", ["manual", "agent"])
async def test_rule9_no_engine_card_on_a_key_held_by_an_open_manual_card(session, shop, origin):
    manual = writer.NewCard(
        id=uuid.uuid4(),
        shop_id=shop.id,
        cycle="2026-12",
        kind="price",
        subject_type="item",
        item_id="item-1",
        subject_label="Synthetic product",
        change_after={},
        reason="synthetic",
        metric="ctor",
        origin=origin,
        now=NOW,
    )
    await writer.create_card(session, manual)
    await session.flush()
    run = Run(session, shop.id)
    counts = await run.on(0, _day(0, {CTOR: _fig(), VIEWS: _fig(rank=2)}))
    assert (counts.created, counts.skipped_manual) == (1, 1)
    assert [c.origin for c in await _cards(session, shop.id, CTOR)] == [states.origin_of(origin)]


async def test_a_rerun_of_the_same_end_day_moves_nothing_twice(session, shop):
    run = Run(session, shop.id)
    await run.on(0, _day(0, {CTOR: _fig()}))
    for _ in range(3):
        counts = await run.on(1, _day(1, {CTOR: _fig()}))
        assert counts.created == 0
    (card,) = await _cards(session, shop.id, CTOR)
    assert _engine(card)["unanswered_days"] == 1


async def test_counts_carry_no_money(session, shop):
    run = Run(session, shop.id)
    counts = await run.on(0, _day(0, {CTOR: _fig(123_456_789)}))
    assert "123456789" not in repr(counts.as_json())
    assert set(counts.as_json()) >= {
        "created",
        "updated",
        "resolved",
        "expired",
        "skipped_running",
        "skipped_stale",
    }
