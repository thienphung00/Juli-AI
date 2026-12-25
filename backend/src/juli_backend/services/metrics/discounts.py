"""ETL-G1 gap 21 (Q219, D609): the discount types a channel's profit is shown before and after.

``channel_profit_before_discount_<ch>`` (registry) = ``channel_profit_<ch>`` + the discount's
amount × the channel's GMV share: the profit the channel would have had without that one discount
(the "after" figure is ``channel_profit_<ch>`` itself, every discount already out of doanh thu
thực). The discount type is a dimension: :data:`DISCOUNT_TYPES`, its amount handed in as the
``discount_amount`` component by :func:`discount_amounts`.

What the stored data can say today (D609), with 0 new queries (only components a window view
already holds):

- combo: the known-order lines' combo discount (``offer_combo``);
- shop voucher / product voucher: ``None`` -- the order lines carry no voucher code
  (``voucher_code`` is empty on every Shopee line, gap 7) and the seller-voucher share mixes
  voucher types with other seller-funded discounts (gap 8), so the two cannot be told apart;
- smart voucher (DVHT, ads-funded): ``None`` -- no window view reads ``voucher_daily`` (gap 9).

``None`` is "—" on a dashboard cell (D98, D99, D164) and "chưa đủ dữ liệu" on a card or in Chat
(those surfaces word it, w4-r4); never 0. Pure: no database, no clock.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from decimal import Decimal

from juli_backend.services.metrics.components import Components

SHOP_VOUCHER = "shop_voucher"
PRODUCT_VOUCHER = "product_voucher"
SMART_VOUCHER = "smart_voucher"
COMBO = "combo"
#: the discount-type dimension of ``channel_profit_before_discount_<ch>``
DISCOUNT_TYPES: tuple[str, ...] = (SHOP_VOUCHER, PRODUCT_VOUCHER, SMART_VOUCHER, COMBO)

#: reason codes of an unknown amount (the screens map a code to its words)
REASON_VOUCHER_TYPE_UNKNOWN = "voucher_type_unknown"
REASON_SMART_VOUCHER_NOT_READ = "smart_voucher_not_read"
#: a readable type whose component is unknown for the window (no known-cost order)
REASON_AMOUNT_UNKNOWN = "amount_unknown"
#: the shop's profit is "—" (D98 / R1), so its before-discount figures are too
REASON_PROFIT_WITHHELD = "profit_withheld"
#: the reasons that hold whatever the window: the stored data cannot give the type at all
STRUCTURAL_REASONS = frozenset({REASON_VOUCHER_TYPE_UNKNOWN, REASON_SMART_VOUCHER_NOT_READ})

#: the discount types' labels (owner-approved addendum, D612)
DISCOUNT_TYPE_LABELS_VI: Mapping[str, str] = {
    SHOP_VOUCHER: "Voucher shop",
    PRODUCT_VOUCHER: "Voucher sản phẩm",
    SMART_VOUCHER: "Voucher thông minh (DVHT)",
    COMBO: "Combo",
}
#: the note beside a "—" cell, per reason code (owner-approved addendum, D612); a card or Chat
#: says "chưa đủ dữ liệu" plus the same note (those surfaces' wording is w4-r4's)
REASON_TEXT_VI: Mapping[str, str] = {
    REASON_VOUCHER_TYPE_UNKNOWN: (
        "Chưa tách được loại voucher: dữ liệu đơn hàng chưa cho biết voucher nào là voucher "
        "shop, voucher nào là voucher sản phẩm."
    ),
    REASON_SMART_VOUCHER_NOT_READ: ("Chưa đọc được chi phí voucher thông minh (DVHT) cho kỳ này."),
    REASON_AMOUNT_UNKNOWN: (
        "Chưa đủ dữ liệu: kỳ này chưa có đơn nào đủ chi phí để tính số tiền combo."
    ),
    REASON_PROFIT_WITHHELD: (
        "Lợi nhuận kỳ này chưa hiện vì chưa đủ giá vốn, nên lợi nhuận trước ưu đãi cũng chưa hiện."
    ),
}

#: the component each type reads; ``None`` = the stored data cannot give it (with the reason)
_SOURCE: Mapping[str, tuple[str | None, str | None]] = {
    SHOP_VOUCHER: (None, REASON_VOUCHER_TYPE_UNKNOWN),
    PRODUCT_VOUCHER: (None, REASON_VOUCHER_TYPE_UNKNOWN),
    SMART_VOUCHER: (None, REASON_SMART_VOUCHER_NOT_READ),
    COMBO: ("offer_combo", None),
}


@dataclass(frozen=True)
class DiscountAmount:
    """One discount type's amount in a scope's window: ``value`` ``None`` = unknown (``reason``)."""

    kind: str
    value: Decimal | None
    reason: str | None = None


def discount_amounts(components: Components) -> dict[str, DiscountAmount]:
    """Each discount type's amount from components the caller already holds (no read)."""
    out: dict[str, DiscountAmount] = {}
    for kind in DISCOUNT_TYPES:
        component, reason = _SOURCE[kind]
        value = None if component is None else components.get(component)
        if value is None:
            out[kind] = DiscountAmount(kind, None, reason or REASON_AMOUNT_UNKNOWN)
        else:
            out[kind] = DiscountAmount(kind, value)
    return out


__all__ = [
    "COMBO",
    "DISCOUNT_TYPES",
    "DISCOUNT_TYPE_LABELS_VI",
    "PRODUCT_VOUCHER",
    "REASON_AMOUNT_UNKNOWN",
    "REASON_PROFIT_WITHHELD",
    "REASON_TEXT_VI",
    "REASON_SMART_VOUCHER_NOT_READ",
    "REASON_VOUCHER_TYPE_UNKNOWN",
    "SHOP_VOUCHER",
    "SMART_VOUCHER",
    "STRUCTURAL_REASONS",
    "DiscountAmount",
    "discount_amounts",
]
