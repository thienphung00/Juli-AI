"""Order-status rule: ONE place that says what an order status means (R1.F1-F4, D461, D484 Q1).

Two vocabularies, kept apart on purpose:

- the STORED lower-case ``OrderStatus`` (Shopee order lines, ``order_lines.status``): which
  statuses carry profit, count in sales, settle by payout;
- the PLATFORM upper-case statuses of TikTok silver orders (``CANCELLED``, ``CANCELED`` and the
  webhook's ``CANCEL``): one cancelled rule, :func:`is_cancelled`, any case (P70).

The names below were defined in ``services.shopee_profit.order_profit``; that module re-exports
the same objects (``tests/unit/test_facts_order_status.py`` proves it). The writer vocabulary and
its spelling set stay in ``models.order_status`` (L0); this module imports them.
"""

from __future__ import annotations

from enum import StrEnum

from juli_backend.models.order_status import CANCELLED_SPELLINGS, is_cancelled_status
from juli_backend.models.shopee_profit import ORDER_LINE_STATUSES

#: Any spelling of a cancelled order, any case (P70: ``CANCEL``, ``CANCELED``, ``CANCELLED``).
is_cancelled = is_cancelled_status

#: The upper-case platform spellings, sorted: the list an SQL ``upper(status) IN (...)`` binds.
CANCELLED_PLATFORM_STATUSES: tuple[str, ...] = tuple(sorted(CANCELLED_SPELLINGS))
#: The one upper-case value TikTok's Order Search returns for a cancellation (raw order dicts).
CANCELLED_PLATFORM_STATUS = "CANCELLED"
#: Unpaid / not yet paid platform statuses (upper case): the price read skips them too.
UNPAID_PLATFORM_STATUSES: tuple[str, ...] = ("PENDING", "UNPAID")


class OrderStatus(StrEnum):
    """Where a confirmed order ended up (contract 10). Every status is a "confirmed" order
    (GMV counts in confirmed views); only some carry fees and profit.

    - ``delivered``: fees and profit.
    - ``in_transit`` (not yet delivered), ``cancelled``: no fee and no profit; outside the profit
      and coverage base.
    - The refund statuses (owner, 2026-11-18; Shopee = TikTok, one code path):
      ``refunded_accepted`` (the refund window is still open), ``refunded_not_received`` (the
      return parcel is on its way back) and ``returned`` (T5, D2: goods back with the seller,
      buyer refunded). Revenue 0, goods cost 0, no commission. Their cost is what the settlement
      deducted from the seller, ``max(0, -payout)`` of the order's settlement row, counted as
      soon as a settlement row exists whatever the status says; no settlement row = no cost yet.
      The fee / shipping / return-shipping columns are never summed for them (the payout already
      nets them). A ``returned`` line also costs its packaging (it shipped); the other two do not.
      None of the three is a sale: all are outside đơn / GMV / AOV (``counts_in_sales``).
    """

    DELIVERED = "delivered"
    REFUNDED_ACCEPTED = "refunded_accepted"
    IN_TRANSIT = "in_transit"
    CANCELLED = "cancelled"
    REFUNDED_NOT_RECEIVED = "refunded_not_received"
    RETURNED = "returned"
    #: Read time only, never stored (owner #323, no migration): a line whose stored status is
    #: NULL (a status text no mapping knows). Counted in đơn and GMV, no fee, no profit, shown
    #: "-"; not in_transit, not a sale outcome.
    UNKNOWN = "unknown"

    @property
    def carries_profit(self) -> bool:
        return self is OrderStatus.DELIVERED

    @property
    def charges_fees(self) -> bool:
        """The fee formula / reported fees are a cost of this line: a sale only. A refund status
        costs its settlement deduction instead (``settles_by_payout``)."""
        return self.carries_profit

    @property
    def settles_by_payout(self) -> bool:
        """A refund status: its cost is the settlement's deduction, ``max(0, -payout)``."""
        return self in REFUND_STATUSES

    @property
    def counts_in_sales(self) -> bool:
        """The line is in đơn / GMV / AOV. No refund status is (owner 2026-11-18: returned,
        refunded_accepted and refunded_not_received are not sales)."""
        return self not in REFUND_STATUSES


#: The statuses whose cost is the settlement deduction (owner 2026-11-18).
REFUND_STATUSES = frozenset(
    {OrderStatus.REFUNDED_ACCEPTED, OrderStatus.REFUNDED_NOT_RECEIVED, OrderStatus.RETURNED}
)


def status_from_stored(value: str | None) -> OrderStatus:
    """The ``OrderStatus`` of a stored ``order_lines.status`` (batch-1204 T8-5). A status the
    engine has no member for (pending, confirmed, on_hold) is an order not delivered yet:
    ``in_transit``. NULL or a value outside the vocabulary is ``UNKNOWN`` (counted, shown "-"),
    never ``in_transit`` and never silently ``delivered``."""
    if value is None or value not in ORDER_LINE_STATUSES:
        return OrderStatus.UNKNOWN
    return _KNOWN_STATUS.get(value, OrderStatus.IN_TRANSIT)


_KNOWN_STATUS = {s.value: s for s in OrderStatus if s is not OrderStatus.UNKNOWN}


def counts_in_sales(line: object) -> bool:
    """``line`` counts in đơn / GMV / AOV: every status but the refund statuses
    (``REFUND_STATUSES``, owner 2026-11-18). Any line-like object: an :class:`OrderLine`, or a
    stored order-line row whose ``status`` is the canonical string. Without a status (a what-if
    or synthetic line) it counts."""
    status = getattr(line, "status", None)
    return status is None or status not in REFUND_STATUSES


def counts_in_product_sales(line: object) -> bool:
    """``line`` counts in a PRODUCT's đơn / GMV / AOV (owner #99, 26/11): a sale line that is not
    cancelled. Shopee's product rows leave cancelled orders out, so a product built from order
    lines must too. The SHOP day GMV ("Doanh số") holds them (M224): the shop's line fallback is
    :func:`counts_in_sales` (``metrics.gmv_window``)."""
    return counts_in_sales(line) and getattr(line, "status", None) is not OrderStatus.CANCELLED


#: Orders on the way (or of unknown status): a day holding one is still moving (shop profit).
NOT_FINISHED_STATUSES = frozenset({OrderStatus.IN_TRANSIT, OrderStatus.UNKNOWN})
#: Statuses whose GMV is lost before the profit bridge (cancelled).
LOST_STATUSES = frozenset({OrderStatus.CANCELLED})
#: Statuses that are still in transit in the profit bridge.
PENDING_STATUSES = frozenset({OrderStatus.IN_TRANSIT})

#: Stored TikTok silver statuses (lower case) that take an order out of a diagnosis day: every
#: cancellation spelling, returned and refunded.
REVERSED_STORED_STATUSES: frozenset[str] = frozenset(
    {s.lower() for s in CANCELLED_SPELLINGS} | {"returned", "refunded"}
)
#: Stored TikTok silver statuses (lower case) that are paid and neither cancelled nor returned.
PAID_STORED_STATUSES: frozenset[str] = frozenset(
    {
        # canonical (etl.transform)
        "confirmed",
        "shipped",
        "delivered",
        # TikTok's own, for rows written before the canonical map
        "on_hold",
        "awaiting_shipment",
        "partially_shipping",
        "awaiting_collection",
        "in_transit",
        "completed",
    }
)
