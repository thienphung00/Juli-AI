"""The platform-neutral canonical rows of P101 layer 3 (T5), and the writer contract.

P101 has four layers: raw landing -> one mapper per platform -> canonical tables -> computed
tables. This module is layer 3's SHAPE only: two frozen dataclasses (:class:`OrderLine`,
:class:`OrderSettlement`), the :class:`CanonicalWriter` protocol a DB writer implements, the
precedence rule every writer applies, and :func:`profit_order_lines`, which turns canonical rows
into the one compute input (:class:`~juli_backend.services.shopee_profit.order_profit.OrderLine`).

Pure: stdlib, ``Decimal`` and the pure ``shopee_profit`` value types. No SQLAlchemy, no session,
no I/O (a unit test parses this file's imports and fails on any ORM import). The DB writer is
:class:`~juli_backend.services.ingest.canonical_writer.DbCanonicalWriter`; the canonical tables
``order_lines`` / ``order_settlements`` (migration 134, T5) hold these fields column for column.

Field -> column (migration 134 renamed the tables and the two subsidy columns; every field is the
column of the same name):

``OrderLine`` -> ``order_lines`` (was ``shopee_order_lines``)

=========================  ===============================  =====================================
canonical field            current column                   note
=========================  ===============================  =====================================
shop_id, platform,         same                             key (unique with line_no)
order_ref, line_no
ordered_at, status,        same                             status = ``OrderStatus`` vocabulary
paid_at, completed_at                                       (unknown values kept raw, see mapper)
item_id, variation_id,     same
variation_name, sku,
variation_sku
qty, returned_qty          same
original_price,            same                             per unit
deal_price
shop_voucher_share,        same                             line totals (x qty)
platform_voucher_share,
bundle_discount,
seller_subsidy
platform_subsidy           same                             (was shopee_subsidy before 134)
promo_kind, voucher_code,  same
buyer_shipping_fee,
bank_promo
traffic_source,            same
ad_attributed, affiliate,
commission, kol_key,
kol_handle,
affiliate_channel,
affiliate_campaign_type,
affiliate_mcn
fee_fixed, fee_service,    same                             NULL = not stated, never 0
fee_payment, fee_other,
payout
source, source_version,    same                             a line's ``source_rank`` column is
raw_payload_id                                              ``SOURCE_RANK[source]``; the writer also
                                                            sets ``day`` (VN date of ``ordered_at``)
=========================  ===============================  =====================================

``OrderSettlement`` -> ``order_settlements`` (was ``shopee_order_income``)

=========================  ===============================  =====================================
canonical field            current column                   note
=========================  ===============================  =====================================
shop_id, platform,         same                             key
order_ref
ordered_on, paid_on        same                             platform calendar day (VN)
payout, product_price,     same                             payout signed; costs positive
refund_amount
fee_fixed, fee_service,    same                             Shopee: fee_service INCLUDES fee_infra
fee_infra,                                                  and fee_voucher_xtra (never add them)
fee_voucher_xtra,
fee_payment, fee_piship,
fee_nttd,
affiliate_commission,
transaction_fee_rate
fee_other                  same                             Migration 134: fees with no column
                                                            (TikTok SFP, affiliate ads ...); the
                                                            per-fee split stays in the raw payload
ship_actual_cost           same
ship_platform_subsidy      same                             (was ship_shopee_subsidy before 134)
ship_buyer_paid,           same
ship_piship_refund,
ship_seller_support,
net_shipping_cost,
return_ship_refund,
return_ship_failed,
lost_compensation
seller_voucher_borne,      same
seller_coin_borne,
trade_in_bonus_seller
vat_withheld, pit_withheld same                             stored as reported; never a cost
source, source_rank,       same
source_version,
raw_payload_id
=========================  ===============================  =====================================
"""

from __future__ import annotations

import uuid
from collections.abc import Sequence
from dataclasses import dataclass, fields, replace
from datetime import date, datetime
from decimal import Decimal
from typing import Any, Protocol
from zoneinfo import ZoneInfo

from juli_backend.services.shopee_profit.income import IncomeOrder, split_amount, split_income
from juli_backend.services.shopee_profit.order_profit import OrderLine as ProfitLine
from juli_backend.services.shopee_profit.order_profit import (
    OrderStatus,
    PromoKind,
    status_from_stored,
)

ZERO = Decimal(0)
#: The day boundary of every metric (P101 T6): midnight Asia/Ho_Chi_Minh.
DAY_ZONE = ZoneInfo("Asia/Ho_Chi_Minh")
#: Fee code of ``fee_other`` in a line's income fees (beside ``income.FEE_CODES``).
FEE_OTHER = "phi_khac"

LINE_KEY: tuple[str, ...] = ("shop_id", "platform", "order_ref", "line_no")
SETTLEMENT_KEY: tuple[str, ...] = ("shop_id", "platform", "order_ref")
#: The line fee fields whose sum is the compute input's ``actual_fees``.
LINE_FEE_FIELDS: tuple[str, ...] = ("fee_fixed", "fee_service", "fee_payment", "fee_other")

_PROMO_KIND: dict[str, PromoKind] = {
    "discount": PromoKind.PROMOTION,
    "flash_sale": PromoKind.FLASH_SALE,
}


@dataclass(frozen=True, kw_only=True)
class OrderLine:
    """One order line, any platform. Money is VND; NULL (``None``) = the source did not state it,
    never 0. No buyer field exists, by design."""

    shop_id: uuid.UUID
    platform: str
    order_ref: str
    line_no: int
    ordered_at: datetime
    #: ``ORDER_LINE_STATUSES`` value; ``None`` = unknown (stored NULL, migration 143, owner #327).
    status: str | None
    paid_at: datetime | None = None
    completed_at: datetime | None = None
    item_id: str
    variation_id: str
    variation_name: str | None = None
    sku: str | None = None
    variation_sku: str | None = None
    qty: int
    returned_qty: int = 0
    original_price: Decimal
    deal_price: Decimal
    shop_voucher_share: Decimal = ZERO
    platform_voucher_share: Decimal = ZERO
    bundle_discount: Decimal = ZERO
    seller_subsidy: Decimal = ZERO
    platform_subsidy: Decimal = ZERO
    promo_kind: str = "none"
    #: migration 142: ``as_of_snapshot`` on a line whose list price Juli derived; a posted line
    #: states its own price, so it is None here (a re-read overwrite clears a derived mark)
    price_source: str | None = None
    voucher_code: str | None = None
    buyer_shipping_fee: Decimal | None = None
    bank_promo: Decimal | None = None
    traffic_source: str | None = None
    ad_attributed: bool | None = None
    affiliate: bool = False
    commission: Decimal | None = None
    kol_key: str | None = None
    kol_handle: str | None = None
    affiliate_channel: str | None = None
    affiliate_campaign_type: str | None = None
    affiliate_mcn: bool | None = None
    fee_fixed: Decimal | None = None
    fee_service: Decimal | None = None
    fee_payment: Decimal | None = None
    fee_other: Decimal | None = None
    payout: Decimal | None = None
    source: str
    source_version: str
    raw_payload_id: uuid.UUID | None = None

    @property
    def key(self) -> tuple[object, ...]:
        return (self.shop_id, self.platform, self.order_ref, self.line_no)

    @property
    def buyer_paid(self) -> Decimal:
        """``deal_price * qty - shop voucher - combo``: the value an order's amounts split by."""
        combo = ZERO if self.combo_in_price else self.bundle_discount
        return self.deal_price * self.qty - self.shop_voucher_share - combo

    @property
    def combo_in_price(self) -> bool:
        """Owner #102: a Connector combo line's deal price already holds its combo discount."""
        return self.promo_kind == "bundle" and self.source == "extension"


@dataclass(frozen=True, kw_only=True)
class OrderSettlement:
    """What the platform actually charged and paid for one order. Every cost is a POSITIVE amount
    the seller bore (a reversal is negative); ``payout`` is signed. ``None`` = not stated.

    ``vat_withheld`` / ``pit_withheld`` are the tax the platform's own settlement data REPORTS as
    withheld, stored exactly as reported and never a cost: Juli does not calculate tax (owner
    2026-11-15), so :func:`profit_order_lines` does not pass them to the profit compute."""

    shop_id: uuid.UUID
    platform: str
    order_ref: str
    ordered_on: date | None = None
    paid_on: date | None = None
    payout: Decimal | None = None
    product_price: Decimal | None = None
    refund_amount: Decimal | None = None
    fee_fixed: Decimal | None = None
    fee_service: Decimal | None = None
    fee_infra: Decimal | None = None
    fee_voucher_xtra: Decimal | None = None
    fee_payment: Decimal | None = None
    fee_piship: Decimal | None = None
    fee_nttd: Decimal | None = None
    affiliate_commission: Decimal | None = None
    transaction_fee_rate: Decimal | None = None
    fee_other: Decimal | None = None
    ship_actual_cost: Decimal | None = None
    ship_platform_subsidy: Decimal | None = None
    ship_buyer_paid: Decimal | None = None
    ship_piship_refund: Decimal | None = None
    ship_seller_support: Decimal | None = None
    net_shipping_cost: Decimal | None = None
    return_ship_refund: Decimal | None = None
    return_ship_failed: Decimal | None = None
    lost_compensation: Decimal | None = None
    seller_voucher_borne: Decimal | None = None
    seller_coin_borne: Decimal | None = None
    trade_in_bonus_seller: Decimal | None = None
    # Stored as reported; never an input of profit (see the class docstring).
    vat_withheld: Decimal | None = None
    pit_withheld: Decimal | None = None
    source: str
    source_rank: int
    source_version: str
    raw_payload_id: uuid.UUID | None = None

    @property
    def key(self) -> tuple[object, ...]:
        return (self.shop_id, self.platform, self.order_ref)


class CanonicalWriter(Protocol):
    """Writes canonical rows (layer 3). The DB implementation is ``DbCanonicalWriter``.

    Contract, for both methods:

    - idempotent on the key (lines: ``LINE_KEY``; settlements: ``SETTLEMENT_KEY``): writing the
      same rows twice stores the same state and returns the same count;
    - precedence (API > Connector > file, owner 2026-11-18; ``SOURCE_RANK[source]``): a row of
      the same or a higher rank replaces the stored one with its non-null values (:func:`replaces`;
      equal rank = the latest write wins); a LOWER rank only fills the stored row's NULL columns
      and the provenance stays with the higher writer (:func:`fill_line_gaps`,
      :func:`fill_settlement_gaps`);
    - a NULL never clears a stored value, whatever the rank (:func:`merge_line`,
      :func:`merge_settlement`);
    - every row's ``shop_id`` / ``platform`` must equal the call's (else ``ValueError``);
    - returns the number of rows inserted, replaced or gap-filled (a row that changed nothing is
      not counted).
    """

    async def upsert_order_lines(
        self, shop_id: uuid.UUID, platform: str, lines: Sequence[OrderLine]
    ) -> int: ...

    async def upsert_settlements(
        self, shop_id: uuid.UUID, platform: str, rows: Sequence[OrderSettlement]
    ) -> int: ...


def replaces(stored_rank: int, incoming_rank: int) -> bool:
    """Whether a row of ``incoming_rank`` replaces a stored row of ``stored_rank``: same or
    higher wins (equal = latest), lower never overwrites. The SQL writers apply the full rule,
    with the equal-rank capture check this rank-only test cannot see (``rank_guard.ranked_set``)."""
    return incoming_rank >= stored_rank


def _nullable(row_type: type) -> tuple[str, ...]:
    return tuple(f.name for f in fields(row_type) if "None" in str(f.type))


_LINE_NULLABLE = _nullable(OrderLine)
_SETTLEMENT_NULLABLE = _nullable(OrderSettlement)
_LINE_PROVENANCE = ("source", "source_version", "raw_payload_id")
_SETTLEMENT_PROVENANCE = ("source", "source_rank", "source_version", "raw_payload_id")


def _merge(
    stored: Any, incoming: Any, nullable: tuple[str, ...], provenance: tuple[str, ...]
) -> Any:
    keep = {
        name: getattr(stored, name)
        for name in nullable
        if name not in provenance and getattr(incoming, name) is None
    }
    return replace(incoming, **keep)


def _fill(
    stored: Any, incoming: Any, nullable: tuple[str, ...], provenance: tuple[str, ...]
) -> Any:
    fills = {
        name: getattr(incoming, name)
        for name in nullable
        if name not in provenance
        and getattr(stored, name) is None
        and getattr(incoming, name) is not None
    }
    return replace(stored, **fills)


def merge_line(stored: OrderLine, incoming: OrderLine) -> OrderLine:
    """``incoming`` over ``stored`` (same key; the caller has checked :func:`replaces`): its
    non-null values win, its NULLs keep the stored value."""
    return _merge(stored, incoming, _LINE_NULLABLE, _LINE_PROVENANCE)


def merge_settlement(stored: OrderSettlement, incoming: OrderSettlement) -> OrderSettlement:
    """As :func:`merge_line` for a settlement."""
    return _merge(stored, incoming, _SETTLEMENT_NULLABLE, _SETTLEMENT_PROVENANCE)


def fill_line_gaps(stored: OrderLine, incoming: OrderLine) -> OrderLine:
    """A LOWER-ranked ``incoming``: only the stored line's NULL columns are filled; the source,
    version and payload stay with the higher writer."""
    return _fill(stored, incoming, _LINE_NULLABLE, _LINE_PROVENANCE)


def fill_settlement_gaps(stored: OrderSettlement, incoming: OrderSettlement) -> OrderSettlement:
    """As :func:`fill_line_gaps` for a settlement."""
    return _fill(stored, incoming, _SETTLEMENT_NULLABLE, _SETTLEMENT_PROVENANCE)


def check_scope(
    shop_id: uuid.UUID, platform: str, rows: Sequence[OrderLine | OrderSettlement]
) -> None:
    """``ValueError`` when a row belongs to another shop or platform than the call's."""
    for row in rows:
        if row.shop_id != shop_id or row.platform != platform:
            raise ValueError("canonical row outside the call's shop / platform")


# -- canonical -> compute input -------------------------------------------------------------


def day_of(moment: datetime) -> date:
    """The VN calendar day of a timestamp (naive = Vietnam local, as the writers read it)."""
    aware = moment if moment.tzinfo is not None else moment.replace(tzinfo=DAY_ZONE)
    return aware.astimezone(DAY_ZONE).date()


def compute_status(value: str | None) -> OrderStatus:
    """The ``OrderStatus`` of a stored status. A NULL or a value outside the vocabulary counts
    as ``OrderStatus.UNKNOWN`` (batch-1204 T8-5): no fee and no profit, counted and shown as
    unknown; never ``in_transit`` and never silently ``delivered``. A stored status the profit
    engine has no member for (pending, confirmed, on_hold) is an order not delivered yet."""
    return status_from_stored(value)


def _cost_key(line: OrderLine) -> str:
    return line.variation_sku or line.sku or line.variation_id or line.item_id


def _actual_fees(line: OrderLine) -> Decimal | None:
    stated = [v for v in (getattr(line, n) for n in LINE_FEE_FIELDS) if v is not None]
    return sum(stated, ZERO) if stated else None


def _income_order(settlement: OrderSettlement) -> IncomeOrder:
    # No tax calculation (owner 2026-11-15): the reported VAT / PIT stay stored, never a cost.
    return IncomeOrder(
        order_ref=settlement.order_ref,
        fee_fixed=settlement.fee_fixed,
        fee_service=settlement.fee_service,
        fee_payment=settlement.fee_payment,
        fee_piship=settlement.fee_piship,
        fee_nttd=settlement.fee_nttd,
        affiliate_commission=settlement.affiliate_commission,
        net_shipping_cost=settlement.net_shipping_cost,
        return_ship_refund=settlement.return_ship_refund,
        return_ship_failed=settlement.return_ship_failed,
        refund_amount=settlement.refund_amount,
        lost_compensation=settlement.lost_compensation,
        seller_coin_borne=settlement.seller_coin_borne,
        trade_in_bonus_seller=settlement.trade_in_bonus_seller,
        payout=settlement.payout,
    )


def profit_order_lines(
    lines: Sequence[OrderLine], settlement: OrderSettlement | None = None
) -> list[ProfitLine]:
    """The compute input for ONE order: its canonical lines (+ its settlement, when settled).

    - ``actual_fees`` = the sum of the line's stated ``fee_*`` fields, ``None`` when none is;
    - a settlement is split over the lines by ``buyer_paid`` (``income.split_income``, whole
      cents, shares add up) and wins over ``actual_fees`` in ``line_profit``; its ``fee_other``
      is split the same way and charged as fee ``FEE_OTHER``; VAT / PIT are never passed (no tax
      calculation, owner 2026-11-15);
    - ``order_date`` is the VN calendar day of ``ordered_at``; the cost key is the variation SKU,
      else the SKU, else the variation / item id (the analytics loader's pack and BOM keys stay
      there);
    - lines with ``qty <= 0`` (fully returned before shipping) are left out: the compute input
      requires a positive quantity.
    """
    refs = {line.order_ref for line in lines}
    if len(refs) > 1:
        raise ValueError("profit_order_lines takes the lines of one order")
    if settlement is not None and refs and settlement.order_ref not in refs:
        raise ValueError("settlement belongs to another order")
    out = [
        ProfitLine(
            order_id=line.order_ref,
            sku=_cost_key(line),
            product_id=line.item_id,
            order_date=day_of(line.ordered_at),
            qty=line.qty,
            original_price=line.original_price,
            deal_price=line.deal_price,
            shop_voucher_share=line.shop_voucher_share,
            bundle_discount=line.bundle_discount,
            combo_in_price=line.combo_in_price,
            promo_kind=_PROMO_KIND.get(line.promo_kind, PromoKind.NONE),
            ad_attributed=bool(line.ad_attributed),
            affiliate=line.affiliate,
            commission=line.commission if line.affiliate else None,
            actual_fees=_actual_fees(line),
            buyer_shipping_fee=line.buyer_shipping_fee,
            bank_promo=line.bank_promo,
            status=compute_status(line.status),
        )
        for line in sorted(lines, key=lambda ln: ln.line_no)
        if line.qty > 0
    ]
    if settlement is None or not out:
        return out
    weights = [ln.buyer_paid for ln in out]
    shares = split_income(_income_order(settlement), weights)
    other = (
        split_amount(settlement.fee_other, weights) if settlement.fee_other is not None else None
    )
    result: list[ProfitLine] = []
    for i, (line, share) in enumerate(zip(out, shares, strict=True)):
        if other is not None:
            share = replace(share, fees=(*share.fees, (FEE_OTHER, other[i])))
        result.append(replace(line, income=share))
    return result
