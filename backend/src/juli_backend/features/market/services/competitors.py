"""The competitors of a product: the ONE place the market price pool is chosen (ETL-I2, D494).

Per keyword: the 10 best-ranked distinct product groups among the eligible page-1 cards
(D495), plus every pinned shop's / item's card, minus every removed one. A pinned card that is
not on today's page 1 enters from its newest earlier card of that keyword, if that card is at
most ``pin_max_age_days`` old (D735); an older one contributes nothing. Pure: the caller reads
the cards, the group keys (``gold_groups``) and the overrides (``competitor_pins``) once and
passes them in, and keeps the unit and similarity filters (they need ``unit_price``).

Rank of a group = the best ``pos`` of its cards on that capture; a card with no group key is
its own group. Removals apply before the cut (owner D739/D740): a removed card leaves the
candidates, so the next-ranked group takes its place and the list stays at N while N remain.
Pinned cards are added on top of the N and do not take one of its places. Narrower wins between
overrides: an item entry beats a whole-shop entry.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass
from datetime import date
from typing import Any

from juli_backend.features.market.models.market import COMPETITOR_PIN, COMPETITOR_REMOVE
from juli_backend.features.market.repositories.competitor_pins import CompetitorOverrides

TOP_N = 10
WHY_TOP = "top"
WHY_PIN = "pin"


@dataclass(frozen=True)
class Candidate:
    """One eligible card (already past the unit and similarity filters) of one capture."""

    keyword: str
    item_id: str
    shop_id: str | None
    pos: int
    collected_on: date
    payload: Mapping[str, Any]


@dataclass(frozen=True)
class Chosen:
    candidate: Candidate
    why: str
    today: bool


def stance(overrides: CompetitorOverrides, shop_id: str | None, item_id: str) -> str | None:
    """``pin`` / ``remove`` / ``None`` for a card: the item entry, else the shop entry."""
    item_hits: set[str] = set()
    shop_hits: set[str] = set()
    for rows in (overrides.pins, overrides.removals):
        for row in rows:
            if row.platform_item_id is not None:
                if row.platform_item_id == item_id and shop_id in (None, row.platform_shop_id):
                    item_hits.add(row.action)
            elif shop_id is not None and row.platform_shop_id == shop_id:
                shop_hits.add(row.action)
    for hits in (item_hits, shop_hits):
        if COMPETITOR_PIN in hits:
            return WHY_PIN
        if COMPETITOR_REMOVE in hits:
            return "remove"
    return None


def is_removed(overrides: CompetitorOverrides, shop_id: str | None, item_id: str) -> bool:
    return stance(overrides, shop_id, item_id) == "remove"


def _group(item_id: str, groups: Mapping[str, Collection[str]]) -> str:
    keys = sorted(groups.get(item_id, ()))
    return keys[0] if keys else f"item:{item_id}"


def _better(a: Chosen, b: Chosen) -> bool:
    """``a`` replaces ``b`` for one item: today's page first, then rank, then the newer day."""
    ka = (not a.today, a.candidate.pos if a.today else 0, -a.candidate.collected_on.toordinal())
    kb = (not b.today, b.candidate.pos if b.today else 0, -b.candidate.collected_on.toordinal())
    return ka < kb


def competitors_for(
    today_cards: Sequence[Candidate],
    earlier_cards: Sequence[Candidate] = (),
    *,
    groups: Mapping[str, Collection[str]],
    overrides: CompetitorOverrides,
    page_ids: Mapping[str, Collection[str]],
    today: date,
    pin_max_age_days: int,
    top_n: int = TOP_N,
) -> list[Chosen]:
    """The chosen cards, one per item, in a stable order (rank on today's page, then item id).

    ``today_cards``: the eligible cards of each keyword's newest capture. ``earlier_cards``:
    eligible cards of older captures (a pin's fallback only). ``page_ids``: keyword -> every
    item id on today's page 1, eligible or not: a pin on that page is never replaced by an
    older card."""
    by_keyword: dict[str, list[Candidate]] = defaultdict(list)
    for card in today_cards:
        by_keyword[card.keyword].append(card)
    picked: dict[str, Chosen] = {}

    def offer(chosen: Chosen) -> None:
        held = picked.get(chosen.candidate.item_id)
        if held is None or _better(chosen, held):
            picked[chosen.candidate.item_id] = chosen

    for cards in by_keyword.values():
        stances = {card.item_id: stance(overrides, card.shop_id, card.item_id) for card in cards}
        best: dict[str, int] = {}
        for card in cards:
            if stances[card.item_id] is not None:  # removed: out; pinned: on top of the N
                continue
            key = _group(card.item_id, groups)
            best[key] = min(card.pos, best.get(key, card.pos))
        kept = set(sorted(best, key=lambda g: (best[g], g))[:top_n])
        for card in cards:
            mine = stances[card.item_id]
            if mine == "remove":
                continue
            if mine == WHY_PIN:
                offer(Chosen(card, WHY_PIN, True))
            elif _group(card.item_id, groups) in kept:
                offer(Chosen(card, WHY_TOP, True))

    newest: dict[tuple[str, str], Candidate] = {}
    for card in earlier_cards:
        if card.item_id in page_ids.get(card.keyword, ()):
            continue
        if (today - card.collected_on).days > pin_max_age_days:
            continue
        if stance(overrides, card.shop_id, card.item_id) != WHY_PIN:
            continue
        held = newest.get((card.keyword, card.item_id))
        if held is None or card.collected_on > held.collected_on:
            newest[(card.keyword, card.item_id)] = card
    for card in newest.values():
        offer(Chosen(card, WHY_PIN, False))

    return sorted(
        picked.values(), key=lambda c: (not c.today, c.candidate.pos, c.candidate.item_id)
    )


CAUSE_CUT = "cut"
CAUSE_REMOVAL = "removal"


def loss_cause(*, before: int, after_cut: int, final: int, min_similar: int) -> str | None:
    """Why a product stopped being comparable (the A8 diff helper): it had ``min_similar`` cards
    before the top-N cut, and fewer after. ``cut`` = the cut alone left too few; ``removal`` =
    the cut left enough and the seller's removals took it below. ``None`` = still comparable (or
    never was)."""
    if before < min_similar or final >= min_similar:
        return None
    return CAUSE_CUT if after_cut < min_similar else CAUSE_REMOVAL


__all__ = [
    "CAUSE_CUT",
    "CAUSE_REMOVAL",
    "TOP_N",
    "WHY_PIN",
    "WHY_TOP",
    "Candidate",
    "Chosen",
    "competitors_for",
    "is_removed",
    "stance",
]
