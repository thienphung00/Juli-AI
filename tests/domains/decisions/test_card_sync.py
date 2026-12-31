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

from juli_backend.domains.decisions import card_sync, reader, states, writer
from juli_backend.models.decision_cards import DecisionCard
from juli_backend.services.shop_proposals import lifecycle
from juli_backend.services.shopee_recommendations import kinds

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

    async def on(
        self, n: int, day: card_sync.Day | None, *, window: int | None = None, shadow=False
    ):
        self.days[n] = day
        counts = await card_sync.sync(
            self.session,
            self.shop_id,
            platform=self.platform,
            window_days=window or self.window,
            today=day,
            previous=self.days.get(n - 1),
            now=NOW + timedelta(days=n),
            shadow=shadow,  # False: a switched-on shop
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


# -- D853 (4): shadow cards are invisible to every open-card reader (verify F2) ---------------


async def _shadow_card(session, shop_id) -> DecisionCard:
    """One hidden (shadow) engine card, open (``sent``), as card sync writes it on a shop that
    is not switched on."""
    run = Run(session, shop_id)
    counts = await run.on(0, _day(0, {CTOR: _fig()}), shadow=True)
    assert counts.created == 1 and counts.shadow == 1
    (card,) = await _cards(session, shop_id, CTOR)
    assert reader.is_shadow(card) and card.status == "sent"
    return card


async def test_f2_the_seller_list_never_lists_a_shadow_card(session, shop):
    await _shadow_card(session, shop.id)
    assert await reader.shopee_cards(session, shop.id) == []
    assert await reader.shopee_cards(session, shop.id, statuses=["sent"]) == []


async def test_f2_the_ops_cycle_view_leaves_shadow_cards_out(session, shop):
    card = await _shadow_card(session, shop.id)
    assert await reader.cycle_cards(session, shop.id) == []
    assert await reader.cycle_cards(session, shop.id, card.cycle) == []


async def test_f2_a_shadow_card_is_not_found_by_id(session, shop):
    card = await _shadow_card(session, shop.id)
    assert await reader.card(session, shop.id, card.id) is None


async def test_f2_a_shadow_card_is_not_found_by_code(session, shop):
    card = await _shadow_card(session, shop.id)
    assert card.code is None  # an engine card has no code: Chat's code lookup cannot reach it
    assert await reader.card_by_code(session, shop.id, "JC-0001") is None


async def test_f2_an_expired_shadow_card_is_not_in_the_expired_ids(session, shop):
    run = Run(session, shop.id, window=1)
    await run.on(0, _day(0, {CTOR: _fig()}), shadow=True)
    await run.on(1, _day(1, {CTOR: _fig()}), shadow=True)
    (card,) = await _cards(session, shop.id, CTOR)
    assert (card.status, card.withdrawn_reason) == ("withdrawn", "expired")
    assert await reader.expired_ids(session, shop.id) == set()


async def test_f2_the_card_source_of_a_mirrored_shop_never_returns_a_shadow_card(session, shop):
    """``card_source`` (the seller's Quyết định list, card detail and moves, the Sản phẩm page's
    open cards, Chat's ``open_card_for``) reads through the reader functions above."""
    from juli_backend.services.shopee_recommendations import card_source

    card = await _shadow_card(session, shop.id)
    src = card_source.Source(shop_id=shop.id, decisions=True)
    assert await src.list_cards(session) == []
    assert await src.row(session, card.id) is None
    assert await src.card_payload(session, card.id) is None
    assert await src.card_meta(session, card.id) == {}
    assert await src.expired_card_ids(session) == set()


async def test_f2_card_sync_itself_still_sees_its_shadow_cards(session, shop):
    card = await _shadow_card(session, shop.id)
    assert [c.id for c in await reader.open_keyed_cards(session, shop.id, "shopee")] == [card.id]


# -- D853 (4): F3, no reveal while an old open card holds the key -----------------------------


def _old_card(shop_id, *, metric: str | None, item: str | None = "item-1", origin="engine"):
    """An old generator's card (``origin`` engine, NOT key-enforced: ``writer.create_card``) or a
    manual one, on ``metric`` as its payload names it."""
    return writer.NewCard(
        id=uuid.uuid4(),
        shop_id=shop_id,
        cycle="daily-2026-12-01",
        kind="price",
        subject_type="item" if item else "shop",
        item_id=item,
        subject_label="Synthetic product",
        change_after={},
        reason="synthetic",
        metric=metric,
        origin=origin,
        now=NOW,
    )


async def test_f3_a_shadow_card_is_not_revealed_while_an_old_card_holds_its_key(session, shop):
    """Hidden engine card on K; later that day the old bottleneck pass makes an old card on K
    (an engine card does not lock the product for it); then the shop is switched on: exactly
    one visible open card on K. The engine card is revealed once the old card has closed."""
    run = Run(session, shop.id)
    engine_card = await _shadow_card(session, shop.id)
    old = await writer.create_card(session, _old_card(shop.id, metric="ctor"))
    await session.flush()
    counts = await run.on(1, _day(1, {CTOR: _fig()}))  # switched on
    assert counts.revealed == 0 and counts.kept_hidden == 1
    open_ = _open(await _cards(session, shop.id, CTOR))
    assert sorted(c.id for c in open_) == sorted([engine_card.id, old.id])
    visible = [c for c in open_ if not reader.is_shadow(c)]
    assert [c.id for c in visible] == [old.id]

    old.status, old.closed_at = "withdrawn", NOW + timedelta(2)  # the old card runs out
    await session.flush()
    counts = await run.on(2, _day(2, {CTOR: _fig()}))
    await session.refresh(engine_card)
    assert counts.revealed == 1 and not reader.is_shadow(engine_card)


# -- round 4 / D690 (C): an old bottleneck card holds the key of the bottleneck it ANSWERED --


ITEM = "item-1"


def _engine_day(item: str = ITEM) -> card_sync.Day:
    """A signal on every engine metric of one product."""
    keys = {
        ("product", item, m): _fig(rank=n) for n, m in enumerate(sorted(card_sync.ENGINE_METRICS))
    }
    return _day(0, keys)


async def _old(session, shop_id, kind: str, *, payload, item: str | None = ITEM, metric="views"):
    """An old generator's open card (origin engine, unenforced) and its frozen ``proposed``
    payload as ``store.save_card`` writes it (``None`` = no payload event)."""
    from juli_backend.models.card_events import ACTOR_JULI, EVENT_PROPOSED
    from juli_backend.services.card_events.writer import EventSpec, insert_event

    card = await writer.create_card(
        session,
        writer.NewCard(
            id=uuid.uuid4(),
            shop_id=shop_id,
            cycle="daily-2026-12-01",
            kind=kind,
            subject_type="item" if item else "shop",
            item_id=item,
            subject_label="Synthetic product",
            change_after={"change_kind": kind},
            reason="synthetic",
            metric=metric,
            origin="engine",
            now=NOW,
        ),
    )
    if payload is not None:
        await insert_event(
            session,
            EventSpec(
                shop_id=shop_id,
                card_id=card.id,
                event_type=EVENT_PROPOSED,
                actor=ACTOR_JULI,
                occurred_at=NOW,
                workflow_key=f"shopee_reco:{kind}",
                subject_type="item",
                subject_id=item or "",
                dedup_key=f"proposed:{card.id}",
                model_version="test",
                payload=payload,
            ),
        )
    await session.flush()
    return card


def _bottleneck_payload(kind: str, answered: str | None) -> dict:
    """A card of the critical-metric loop (``cand.critical`` set) answering ``answered``."""
    target = kinds.KINDS[kind].target_metric
    return {
        "change_kind": kind,
        "metric": {
            "key": target,
            "critical_id": f"product:{ITEM}:{answered}",
            "critical_kpi": answered,
        },
        "wiring": {"critical_metric": answered},
        "wiring_key": answered,
    }


def _opportunity_payload(kind: str, wiring: str | None = None) -> dict:
    """A card of a pass that needs no critical metric (opportunity, listing, KOL, mega)."""
    target = kinds.KINDS[kind].target_metric
    return {
        "change_kind": kind,
        "metric": {"key": target, "critical_id": None, "critical_kpi": None},
        "wiring": {"critical_metric": wiring},
        "wiring_key": wiring,
    }


async def _made(session, shop_id) -> set[str]:
    return {c.metric for c in await _cards(session, shop_id) if c.key_enforced}


WIRING_PAIRS = [(m, k) for m, ks in kinds.WIRING.items() for k in ks]


@pytest.mark.parametrize(("answered", "kind"), WIRING_PAIRS)
async def test_c_an_old_bottleneck_card_holds_the_key_it_answered(session, shop, answered, kind):
    """Every Section 8 pair: the old card holds exactly the engine metrics of the bottleneck it
    answered (``ANSWERED_TO_ENGINE``), whatever its kind's own target metric."""
    target = kinds.KINDS[kind].target_metric
    await _old(session, shop.id, kind, payload=_bottleneck_payload(kind, answered), metric=target)
    counts = await Run(session, shop.id).on(0, _engine_day())
    held = card_sync.ANSWERED_TO_ENGINE[answered]
    assert await _made(session, shop.id) == card_sync.ENGINE_METRICS - held
    assert counts.skipped_manual == len(held)


@pytest.mark.parametrize(
    ("kind", "answered", "engine_metric"),
    [
        ("ads_budget", "views", "views"),
        ("title", "ctr", "ctr"),
        ("min_spend_voucher", "ctor", "ctor"),
    ],
)
async def test_c_the_answered_bottleneck_not_the_kind_target_holds(
    session, shop, kind, answered, engine_metric
):
    """The verifier's pairs: the kind's target metric (ads_gmv, views, aov) is NOT what holds."""
    target = kinds.KINDS[kind].target_metric
    assert target != engine_metric
    await _old(session, shop.id, kind, payload=_bottleneck_payload(kind, answered), metric=target)
    await Run(session, shop.id).on(0, _engine_day())
    made = await _made(session, shop.id)
    assert engine_metric not in made


@pytest.mark.parametrize(
    "kind", ["flash_sale", "program_registration", "affiliate_sample", "title", "mega_sale"]
)
async def test_c_an_old_card_not_from_the_bottleneck_pass_holds_nothing(session, shop, kind):
    """Opportunity, listing, KOL, affiliate and mega cards (no critical metric) hold no key,
    ``orders`` target included (verify F2)."""
    target = kinds.KINDS[kind].target_metric
    await _old(session, shop.id, kind, payload=_opportunity_payload(kind, "views"), metric=target)
    counts = await Run(session, shop.id).on(0, _engine_day())
    assert await _made(session, shop.id) == set(card_sync.ENGINE_METRICS)
    assert counts.skipped_manual == 0


async def test_c_an_ops_manual_card_with_no_metric_holds_nothing(session, shop):
    """``writer.mirror_new``'s shape (Ops ``cycle.create``): origin manual, no metric, no
    payload (verify F5)."""
    await writer.create_card(session, _old_card(shop.id, metric=None, origin="manual"))
    await session.flush()
    await Run(session, shop.id).on(0, _engine_day())
    assert await _made(session, shop.id) == set(card_sync.ENGINE_METRICS)


@pytest.mark.parametrize(
    "payload",
    [
        None,  # no proposed event: provenance unknown
        {"change_kind": "price", "metric": {"key": "ctor"}},  # no critical fields at all
        {
            "change_kind": "price",
            "metric": {"key": "ctor", "critical_id": "c", "critical_kpi": None},
        },
        {
            "change_kind": "price",
            "metric": {"key": "ctor", "critical_id": "c", "critical_kpi": "x"},
            "wiring_key": "not_a_section8_metric",
        },
    ],
)
async def test_c_an_unreadable_bottleneck_card_holds_every_key_of_its_product(
    session, shop, payload
):
    await _old(session, shop.id, "price", payload=payload, metric="ctor")
    await _old(session, shop.id, "price", payload=None, item="item-9", metric="ctor")
    await Run(session, shop.id).on(0, _engine_day())
    assert await _made(session, shop.id) == set()  # item-9's card holds only item-9


# -- round 5 / verify round 4: the answered KPI and the answered key's level and item ----------

ITEM2 = "item-2"


def _wide_day() -> card_sync.Day:
    """Every engine metric on ITEM, on ITEM2 and on the shop."""
    keys = {
        (level, item, m): _fig(rank=n)
        for n, (level, item, m) in enumerate(
            (level, item, m)
            for level, item in (("product", ITEM), ("product", ITEM2), ("shop", ""))
            for m in sorted(card_sync.ENGINE_METRICS)
        )
    }
    return _day(0, keys)


async def _made_keys(session, shop_id) -> set[tuple[str, str, str]]:
    return {
        (c.level, c.item_id or "", c.metric)
        for c in await _cards(session, shop_id)
        if c.key_enforced
    }


def _all_keys(level: str, item: str, metrics=card_sync.ENGINE_METRICS) -> set:
    return {(level, item, m) for m in metrics}


def _answer(kind: str, *, wiring: str, kpi: str, critical_id: str) -> dict:
    return {
        "change_kind": kind,
        "metric": {
            "key": kinds.KINDS[kind].target_metric,
            "critical_id": critical_id,
            "critical_kpi": kpi,
        },
        "wiring": {"critical_metric": wiring},
        "wiring_key": wiring,
    }


@pytest.mark.parametrize(
    ("kind", "wiring", "kpi", "must_hold"),
    [
        ("ads_pause", "bien", "roas", "ads_roas"),  # ads_pause is wired bien, called for roas
        ("ads_roas_target", "roas", "bien", "margin"),  # wired roas, called for bien
    ],
)
async def test_r5_the_answered_kpi_holds_as_well_as_the_wiring(
    session, shop, kind, wiring, kpi, must_hold
):
    """A generator's ``wiring_key`` is fixed per kind; the critical item it was called for
    (``critical_kpi``) is the bottleneck it answered: the card holds the union."""
    payload = _answer(kind, wiring=wiring, kpi=kpi, critical_id=f"product:{ITEM}:{kpi}")
    await _old(session, shop.id, kind, payload=payload, metric=kinds.KINDS[kind].target_metric)
    await Run(session, shop.id).on(0, _engine_day())
    union = card_sync.ANSWERED_TO_ENGINE[wiring] | card_sync.ANSWERED_TO_ENGINE[kpi]
    made = await _made(session, shop.id)
    assert must_hold not in made
    assert made == card_sync.ENGINE_METRICS - union


async def test_r5_a_campaign_card_answering_a_product_bottleneck_holds_that_product(session, shop):
    """``ads_roas_target`` is a campaign card (shop level, no item) answering
    ``product:<pid>:roas``: it holds that product's roas keys, not the shop's."""
    payload = _answer(
        "ads_roas_target", wiring="roas", kpi="roas", critical_id=f"product:{ITEM}:roas"
    )
    await _old(session, shop.id, "ads_roas_target", payload=payload, item=None, metric="roas")
    await Run(session, shop.id).on(0, _wide_day())
    held = _all_keys("product", ITEM, card_sync.ANSWERED_TO_ENGINE["roas"])
    everything = _all_keys("product", ITEM) | _all_keys("product", ITEM2) | _all_keys("shop", "")
    own = _all_keys("shop", "", card_sync.ANSWERED_TO_ENGINE["roas"])  # its own key too (round 6)
    assert await _made_keys(session, shop.id) == everything - held - own


async def test_r5_a_product_card_answering_a_shop_flow_bottleneck_holds_the_shop_key(session, shop):
    payload = _answer("cover_image", wiring="ctr", kpi="ctr", critical_id="flow:search:ctr")
    await _old(session, shop.id, "cover_image", payload=payload, metric="ctr")
    await Run(session, shop.id).on(0, _wide_day())
    everything = _all_keys("product", ITEM) | _all_keys("product", ITEM2) | _all_keys("shop", "")
    held = {("shop", "", "ctr"), ("product", ITEM, "ctr")}  # the answered key AND its own (round 6)
    assert await _made_keys(session, shop.id) == everything - held


async def test_r6_an_old_card_answering_its_own_product_holds_the_merged_set(session, shop):
    """``critical_id`` names the card's own product: the own set and the answered set merge
    (union of wiring ``bien`` and kpi ``roas``), neither overwrites the other."""
    payload = _answer("ads_pause", wiring="bien", kpi="roas", critical_id=f"product:{ITEM}:roas")
    await _old(session, shop.id, "ads_pause", payload=payload, metric="ads_gmv")
    await Run(session, shop.id).on(0, _wide_day())
    union = card_sync.ANSWERED_TO_ENGINE["bien"] | card_sync.ANSWERED_TO_ENGINE["roas"]
    everything = _all_keys("product", ITEM) | _all_keys("product", ITEM2) | _all_keys("shop", "")
    assert await _made_keys(session, shop.id) == everything - _all_keys("product", ITEM, union)


def test_r6_holds_never_drops_the_own_key():
    """Unit view of ``holds``: an old bottleneck card on product ITEM answering the shop flow
    holds at both places; answering its own product, one merged entry."""
    card = DecisionCard(
        shop_id=uuid.uuid4(), origin="engine", level="product", item_id=ITEM, metric="ctr"
    )
    flow = _answer("cover_image", wiring="ctr", kpi="ctr", critical_id="flow:search:ctr")
    assert card_sync.holds(card, flow) == {
        ("shop", ""): frozenset({"ctr"}),
        ("product", ITEM): frozenset({"ctr"}),
    }
    mine = _answer("ads_pause", wiring="bien", kpi="roas", critical_id=f"product:{ITEM}:roas")
    union = card_sync.ANSWERED_TO_ENGINE["bien"] | card_sync.ANSWERED_TO_ENGINE["roas"]
    assert card_sync.holds(card, mine) == {("product", ITEM): union}


@pytest.mark.parametrize("critical_id", ["crit-1", "product::roas", "", 42])
async def test_r5_an_unparseable_critical_id_holds_every_key_of_its_own_item_and_the_shop(
    session, shop, critical_id
):
    payload = _answer("price", wiring="ctor", kpi="ctor", critical_id=critical_id)
    await _old(session, shop.id, "price", payload=payload, metric="ctor")
    await Run(session, shop.id).on(0, _wide_day())
    assert await _made_keys(session, shop.id) == _all_keys("product", ITEM2)


def test_r5_the_critical_id_parser():
    parse = card_sync.answered_at
    assert parse("product:p1:roas") == ("product", "p1")
    assert parse("product:p1:floor:sku-1") == ("product", "p1")
    assert parse("trigger:p1:views") == ("product", "p1")
    assert parse("flow:search:ctr") == ("shop", "")
    assert parse("shop:gmv:target") == ("shop", "")
    for bad in ("crit-1", "product::roas", "", None, 42, "item:p1:roas"):
        assert parse(bad) is None


def test_c_every_section8_metric_is_mapped_and_every_engine_metric_is_known():
    from juli_backend.services.bottleneck_engine import floors

    assert set(kinds.WIRING) == set(card_sync.ANSWERED_TO_ENGINE)
    engine = {*floors.FUNNEL, *floors.COST_CEILING, "ads_roas", "margin", "affiliate_rate"}
    assert engine | {"price_floor"} == set(card_sync.ENGINE_METRICS)
    assert all(m <= card_sync.ENGINE_METRICS for m in card_sync.ANSWERED_TO_ENGINE.values())


@pytest.mark.parametrize(
    ("old", "engine", "held"),
    [
        ("ctor", "ctor", True),
        ("ctor", "views", False),
        ("ads_gmv", "ads_roas", True),
        ("roas", "ads_ratio", True),
        ("margin", "margin", True),
        ("orders", "views", True),  # rule 9: a manual card's unmapped metric holds every key
    ],
)
def test_rule9_a_manual_card_holds_by_its_metric(old, engine, held):
    """Rule 9 (manual / Chat cards, no answered bottleneck in their payload): their own metric,
    through ``old_holds`` (unchanged from round 2)."""
    assert card_sync.old_holds(old, engine) is held


# -- round 4 / verify F3: an unchanged run writes nothing -------------------------------------


async def test_f3_a_rerun_of_the_same_end_day_rewrites_no_card(session, shop, monkeypatch):
    run = Run(session, shop.id)
    await run.on(0, _day(0, {CTOR: _fig()}))
    await run.on(1, _day(1, {CTOR: _fig()}))
    (card,) = await _cards(session, shop.id, CTOR)
    stamped = card.updated_at
    writes: list[str] = []
    real = writer.refresh_bottleneck_card

    async def counted(*a, **k):
        writes.append("refresh")
        return await real(*a, **k)

    monkeypatch.setattr(writer, "refresh_bottleneck_card", counted)
    for _ in range(2):
        await run.on(1, _day(1, {CTOR: _fig()}))
    await session.refresh(card)
    assert writes == [] and card.updated_at == stamped
    await run.on(2, _day(2, {CTOR: _fig()}))  # a new end day still writes
    assert writes == ["refresh"]
