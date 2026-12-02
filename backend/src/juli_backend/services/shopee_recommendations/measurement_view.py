"""What of a card's measurement may be shown, on every surface (b1201d-fix1 D2 / D4).

``service.measurement_states`` returns the stored state of each executed card's change set (its
label, running Thực tế, group, closed window). Those are the SET's: a card with no confirmed start
(:mod:`.verification`), a reverted card, or a card whose set was read from another card's start
must not carry them. This module is the one filter, used by Đo lường
(``execution_state.measurement_states``), Thực hiện, the card list and the card page
(``service.list_cards`` / ``service.card_detail``):

- unconfirmed or reverted: no label, no Thực tế, no group, no ads figure, the window is not
  closed (the card never reads "Đã đo xong") and no stored reading;
- confirmed: only figures and readings read from a start day of a confirmed card it is measured
  with (its change set and group), and a running figure holding a day on or after its own start;
  a set closed on readings of another start day is open again for this card.

Pure apart from the reads; nothing is written.
"""

from __future__ import annotations

import uuid
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import date, datetime
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from juli_backend.models.card_events import (
    EVENT_IMPACT_FINAL,
    EVENT_IMPACT_PRELIMINARY,
    CardEvent,
)
from juli_backend.models.shopee_plans import ShopRecoChangeSet
from juli_backend.services.shopee_recommendations import change_sets, running, store
from juli_backend.services.shopee_recommendations import verification as card_clock

IMPACT_EVENTS = (EVENT_IMPACT_PRELIMINARY, EVENT_IMPACT_FINAL)

#: the set's figures a card does not carry when it has none of its own
_BLANK: dict[str, Any] = {
    "label": None,
    "actual": None,
    "group": None,
    "measured_with": [],
    "clean": None,
    "ads_actual": None,
    "window_closed": False,
}


@dataclass(frozen=True)
class CardView:
    """One card's measurement as it may be shown."""

    #: ``service.measurement_states``'s fields, filtered (``None``: the card has no change set)
    meta: dict[str, Any] | None
    #: the confirmed start (naive UTC); ``None`` = unconfirmed or reverted
    started: datetime | None
    reverted: bool = False
    #: the newest stored reading it may show (payload), and whether a final one exists
    reading: Mapping[str, Any] | None = None
    final: bool = False
    #: the start days its stored readings may come from
    days: frozenset[date] = field(default_factory=frozenset)

    @property
    def window_closed(self) -> bool:
        return bool((self.meta or {}).get("window_closed"))

    def shows_reading(self, occurred_at: datetime, payload: Mapping[str, Any] | None) -> bool:
        """May a stored ``impact_*`` event of this card be shown (journey, rows)?"""
        if self.started is None:
            return False
        return card_clock.reading_day(occurred_at, payload) in (None, *self.days)


@dataclass(frozen=True)
class _Shown:
    """What of a card's change set may be shown: the start days it covers, the confirmed cards."""

    days: frozenset[date]
    cards: frozenset[str]


def _covering(
    card_id: str,
    meta: Mapping[str, Any],
    set_cards: Mapping[str, Sequence[str]],
    clocks: Mapping[uuid.UUID, card_clock.Clock],
) -> _Shown:
    """The confirmed cards measured with ``card_id`` (its change set and group) and their start
    days: a stored figure or reading is theirs only when read from one of those days."""
    together = _together(card_id, meta, set_cards)
    days: set[date] = set()
    confirmed: set[str] = set()
    for c in together:
        got = clocks.get(uuid.UUID(c))
        if got is not None and got.day is not None:
            days.add(got.day)
            confirmed.add(c)
    return _Shown(frozenset(days), frozenset(confirmed))


def _together(
    card_id: str, meta: Mapping[str, Any], set_cards: Mapping[str, Sequence[str]]
) -> set[str]:
    members = {str(m.get("card_id")) for m in (meta.get("group") or {}).get("members", [])}
    own_set = meta.get("change_set")
    return {card_id, *members, *(set_cards.get(str(own_set), ()) if own_set else ())}


def _own_figures(
    m: Mapping[str, Any], start: date, shown: _Shown, *, grouped: bool
) -> dict[str, Any]:
    """The stored running figures of the card's set, only those read from a covered start and
    holding a day on or after the card's own; a set's own figure (not a group's) read from before
    the card's start is a sibling's."""
    actual = m.get("actual")
    ran_from = running.actual_start(actual)
    if actual is not None and ran_from is not None:
        if (
            ran_from not in shown.days
            or str(actual.get("to") or start.isoformat()) < start.isoformat()
            or (not grouped and ran_from < start)
        ):
            actual = None
    ads = m.get("ads_actual")
    if ads is not None and shown.days:
        first = min(shown.days).isoformat()
        if str(ads.get("from") or first) < first:
            ads = None
    return {"actual": actual, "ads_actual": ads}


def _current_final(
    final: Sequence[CardEvent], own_set: ShopRecoChangeSet | None
) -> CardEvent | None:
    """The final reading that matches the set's current result (its window and impact), the last
    one written among equals. A set read again over a shorter window (a late confirmation split
    its group) or over restated days holds that reading, not the newest by end day (verify-d2
    findings 1, 2). ``None``: no set result to match; the caller keeps the newest."""
    result = (own_set.result or {}) if own_set is not None else {}
    if not final or result.get("impact_pct") is None:
        return None
    days, impact = result.get("post_days"), result.get("impact_pct")
    same = [
        e
        for e in final
        if (e.payload or {}).get("post_days") == days
        and (e.payload or {}).get("impact_pct") == impact
    ]
    return same[-1] if same else None


async def events_by_card(
    session: AsyncSession, shop_id: uuid.UUID, card_ids: Sequence[uuid.UUID], types: Sequence[str]
) -> dict[uuid.UUID, list[CardEvent]]:
    """The cards' events of ``types``, oldest first."""
    out: dict[uuid.UUID, list[CardEvent]] = {}
    if not card_ids:
        return out
    rows = await session.scalars(
        select(CardEvent)
        .where(
            CardEvent.shop_id == shop_id,
            CardEvent.card_id.in_(list(card_ids)),
            CardEvent.event_type.in_(list(types)),
        )
        .order_by(CardEvent.occurred_at)
    )
    for e in rows:
        if e.card_id is not None:
            out.setdefault(e.card_id, []).append(e)
    return out


async def views(
    session: AsyncSession,
    shop_id: uuid.UUID,
    card_ids: Sequence[uuid.UUID],
    meta: Mapping[str, Mapping[str, Any]],
) -> dict[uuid.UUID, CardView]:
    """Each card's :class:`CardView`. ``meta`` is ``service.measurement_states`` for (at least)
    these cards and the cards measured with them."""
    ids = list(card_ids)
    if not ids:
        return {}
    sets = {str(cs.id): cs for cs in await change_sets.sets_for(session, shop_id)}
    set_cards = {i: [str(c) for c in cs.card_ids or []] for i, cs in sets.items()}
    wanted = {str(c) for c in ids}
    for cid in ids:  # the cards measured with these ones: their starts count too
        wanted |= _together(str(cid), meta.get(str(cid)) or {}, set_cards)
    clocks = await card_clock.clocks(session, shop_id, sorted(uuid.UUID(c) for c in wanted))
    events = await events_by_card(session, shop_id, ids, IMPACT_EVENTS)
    reverted = await store.reverted_card_ids(session, shop_id)
    out: dict[uuid.UUID, CardView] = {}
    for cid in ids:
        m = meta.get(str(cid))
        clock = clocks[cid]
        gone = str(cid) in reverted
        if clock.start is None or gone:
            blank = None if m is None else {**m, **_BLANK, "state": None}
            out[cid] = CardView(blank, None, reverted=gone)
            continue
        shown = _covering(str(cid), m or {}, set_cards, clocks)
        stored = events.get(cid, [])
        ev = [
            e
            for e in stored
            if card_clock.reading_day(e.occurred_at, e.payload) in (None, *shown.days)
        ]
        final = [e for e in ev if e.event_type == EVENT_IMPACT_FINAL]
        prelim = [e for e in ev if e.event_type == EVENT_IMPACT_PRELIMINARY]
        newest = (final or prelim)[-1] if (final or prelim) else None
        current = _current_final(final, sets.get(str((m or {}).get("change_set"))))
        if current is not None:
            newest = current
        if m is None:
            reading = None if newest is None else newest.payload
            out[cid] = CardView(
                None, clock.start, reading=reading, final=bool(final), days=shown.days
            )
            continue
        own_set = sets.get(str(m.get("change_set")))
        figures = _own_figures(m, clock.start.date(), shown, grouped=m.get("group") is not None)
        # a set closed on readings of another start day is open again for this card, and so is
        # one read before this card was confirmed (the daily run reads it again: ``running``)
        late = own_set is not None and running.lacks_a_card(own_set, {str(cid): clock.start.date()})
        outdated = (bool(stored) and not ev) or late
        if late:  # what the set shows was read without this card
            figures = {"actual": None, "ads_actual": None}
            newest, final = None, []
        closed = bool(m.get("window_closed")) and not outdated
        hidden = outdated or (m.get("actual") is not None and figures["actual"] is None)
        group = m.get("group")
        members = [
            x for x in (group or {}).get("members", []) if str(x.get("card_id")) in shown.cards
        ]
        if group is not None:
            group = None if len(members) < 2 else {**group, "members": members}
        out[cid] = CardView(
            {
                **m,
                "state": m.get("state") if closed else change_sets.SET_MEASURING,
                # the set's label counts the days of the figure: gone with a hidden one
                "label": None if hidden else m.get("label"),
                "actual": figures["actual"],
                "ads_actual": figures["ads_actual"],
                "group": group,
                "measured_with": [
                    str(x["code"])
                    for x in members
                    if x.get("code") and str(x.get("card_id")) != str(cid)
                ],
                "window_closed": closed,
            },
            clock.start,
            reading=None if newest is None else newest.payload,
            final=bool(final),
            days=shown.days,
        )
    return out


__all__ = ["IMPACT_EVENTS", "CardView", "events_by_card", "views"]
