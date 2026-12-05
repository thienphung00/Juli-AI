"""The list price of a Connector order line, from the catalogue snapshot as of the order.

A line read by the Connector without the order file has ``original_price == deal_price`` (the
order page states no list price), so its programme discount (Ưu đãi, ``programme_discount``) comes
out 0: a measured-looking zero. Owner #314 / #316: join the line to the catalogue price history
(``platform_item_snapshots``) as of the order time and accept the snapshot ONLY by the strict rule
below; every other case is UNKNOWN (the line keeps its prices and is counted as unknown, never as
a 0 discount, never a guess).

Accept rule (all must hold):

- the snapshot is the latest one with ``captured_at <= ordered_at`` (no change was recorded since)
  and fresh: the order is no more than ``registry.OFFER_PRICE_STALE_DAYS`` after its freshness
  reference, ``max(captured_at, last_confirmed_at)``. An unchanged read updates
  ``last_confirmed_at`` instead of inserting, so a read AFTER the order that saw the same state
  keeps it valid (reads on both sides agree); a read before the order counts up to the limit. A
  change-and-revert between two daily reads cannot be seen by any snapshot rule;
- its ``current_price`` equals the paid unit price and its ``list_price`` is above it;
- when it carries campaign fields (``promotion_detail.ongoing_campaigns``): the campaign window
  holds the order time (``start <= ordered_at < end``), the campaign type is known and the
  campaign's promotion price equals the paid unit price. With 2 or more campaigns on the model only
  the lowest price is stored, so the paid price must be that one (else which campaign applied is
  unknown). A snapshot with no campaign fields is accepted on price equality alone (weak: the
  model's promotion price is also the selling price without a campaign; ``low_confidence``).

Campaign type meanings (3, 4, 8, 11) are unmapped: the type only proves "a known campaign".

Pure: no DB, no I/O, no clock. The DB side is ``as_of_store``.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from decimal import Decimal

from juli_backend.services.metrics.registry import OFFER_PRICE_STALE_DAYS

#: The line sources the join applies to; a file row keeps its own list price.
ELIGIBLE_SOURCE = "extension"
#: ``promo_kind`` values of a line whose programme price the order page did not state.
ELIGIBLE_PROMO_KINDS = frozenset({"none", "bundle"})
BUNDLE = "bundle"

UNKNOWN_REASONS = frozenset(
    {
        "no_snapshot",
        "stale_snapshot",
        "price_mismatch",
        "list_not_above_paid",
        "outside_campaign_window",
        "campaign_window_unknown",
        "campaign_type_unknown",
        "campaign_price_mismatch",
        "ambiguous_campaigns",
        "no_price_before_combo",
    }
)


@dataclass(frozen=True)
class Snapshot:
    """One ``platform_item_snapshots`` row (times timezone-aware; money in VND)."""

    captured_at: datetime
    list_price: Decimal | None
    current_price: Decimal | None
    campaign_type: int | None = None
    campaign_start: datetime | None = None
    campaign_end: datetime | None = None
    campaign_price: Decimal | None = None
    campaign_count: int | None = None
    #: The latest read that saw this state unchanged (migration 142); None = never re-read.
    last_confirmed_at: datetime | None = None

    @property
    def fresh_until(self) -> datetime:
        """The freshness reference: the latest read that saw the state, never before its capture."""
        confirmed = self.last_confirmed_at
        return (
            confirmed
            if confirmed is not None and confirmed > self.captured_at
            else self.captured_at
        )

    @property
    def has_campaign(self) -> bool:
        return any(
            value is not None
            for value in (
                self.campaign_type,
                self.campaign_start,
                self.campaign_end,
                self.campaign_price,
                self.campaign_count,
            )
        )


@dataclass(frozen=True)
class Resolution:
    """``list_price`` None = unknown, with the reason; never a 0 discount."""

    list_price: Decimal | None
    reason: str | None = None
    campaign_type: int | None = None
    #: accepted on price equality alone (no campaign fields to confirm it)
    low_confidence: bool = False

    @property
    def known(self) -> bool:
        return self.list_price is not None


def _unknown(reason: str) -> Resolution:
    return Resolution(None, reason)


def is_eligible(source: str, original_price: Decimal, deal_price: Decimal, promo_kind: str) -> bool:
    """The join applies ONLY to a Connector line that states no list price and no programme."""
    return (
        source == ELIGIBLE_SOURCE
        and original_price == deal_price
        and promo_kind in ELIGIBLE_PROMO_KINDS
    )


def paid_unit_price(
    promo_kind: str, deal_price: Decimal, bundle_discount: Decimal | None, qty: int
) -> Decimal | None:
    """The unit price the buyer paid before any combo. A Connector combo line's deal price already
    holds the combo, so it is the deal price plus the combo discount per unit
    (``OrderLine.price_before_combo``); a combo line without that amount has none (unknown)."""
    if promo_kind != BUNDLE:
        return deal_price
    if not bundle_discount or qty <= 0:
        return None
    return deal_price + bundle_discount / qty


def pick_snapshot(history: Sequence[Snapshot], ordered_at: datetime) -> Snapshot | None:
    """The latest snapshot with ``captured_at <= ordered_at``; a later read says nothing."""
    before = [s for s in history if s.captured_at <= ordered_at]
    return max(before, key=lambda s: s.captured_at) if before else None


def resolve_list_price(
    snapshot: Snapshot | None, ordered_at: datetime, paid: Decimal | None
) -> Resolution:
    """The list price this snapshot proves for a line paid at ``paid`` a unit, or the reason it
    proves none."""
    if paid is None:
        return _unknown("no_price_before_combo")
    if snapshot is None or snapshot.captured_at > ordered_at:
        return _unknown("no_snapshot")
    if ordered_at - snapshot.fresh_until > timedelta(days=OFFER_PRICE_STALE_DAYS):
        return _unknown("stale_snapshot")
    if snapshot.has_campaign:
        refused = _campaign_refusal(snapshot, ordered_at, paid)
        if refused is not None:
            return _unknown(refused)
    if snapshot.current_price is None or snapshot.current_price != paid:
        return _unknown("price_mismatch")
    if snapshot.list_price is None or snapshot.list_price <= paid:
        return _unknown("list_not_above_paid")
    return Resolution(
        snapshot.list_price,
        campaign_type=snapshot.campaign_type,
        low_confidence=not snapshot.has_campaign,
    )


def _campaign_refusal(snapshot: Snapshot, ordered_at: datetime, paid: Decimal) -> str | None:
    if snapshot.campaign_start is None or snapshot.campaign_end is None:
        return "campaign_window_unknown"
    if not snapshot.campaign_start <= ordered_at < snapshot.campaign_end:
        return "outside_campaign_window"
    if snapshot.campaign_type is None:
        return "campaign_type_unknown"
    if snapshot.campaign_price != paid:
        many = snapshot.campaign_count is not None and snapshot.campaign_count > 1
        return "ambiguous_campaigns" if many else "campaign_price_mismatch"
    return None
