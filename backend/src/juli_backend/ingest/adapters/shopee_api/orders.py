"""``order.get_order_detail`` -> the gateway's ``order_lines`` rows (spec v3 §6.5 row 1).

The same row the Connector sends for the same order (``apps/connector/.../orders-map.ts``), so
the gateway's rank (API > Connector, a NULL never clears) replaces field by field:

- ``order_ref``: the shop's keyed hash of ``order_sn`` (``services/ingest/order_ref``), the
  Connector's and the file import's function; the order number itself is never posted;
- ``line_no``: the line's place in ``item_list``; ``ordered_at`` / ``paid_at``: Vietnam wall
  clock; an order past payment with no ``pay_time`` (COD) is paid at its creation, an UNPAID one
  carries none (the Connector's rule);
- ``status``: Shopee's order status as Juli's canonical status, the Connector's reading of the
  same Seller Centre states (``Chờ thanh toán`` .. ``Đang giao`` in transit, ``Đã giao`` /
  ``Hoàn thành`` delivered, ``Đã hủy`` cancelled, ``Trả hàng/Hoàn tiền`` refunded_not_received);
  an unknown status is posted as ``unknown`` and stored NULL (never guessed);
- prices per unit as listed; ``seller_subsidy`` = (original - deal) x qty, the Connector's own
  line field; an add-on deal line is ``promo_kind = add_on``.

A combo (``bundle_deal``) line has no deal price in this answer (Shopee returns 0 by design), so
an order holding one is left to the Connector whole (counted, never posted with a 0 price).
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field
from decimal import Decimal
from typing import Any

from juli_backend.ingest.adapters.shopee_api.fields import (
    amount,
    count,
    id_text,
    put,
    records,
    text,
)
from juli_backend.ingest.adapters.shopee_api.windows import wall_clock

#: Shopee ``order_status`` -> Juli's canonical order-line status (``ORDER_STATUSES``)
ORDER_STATUS: dict[str, str] = {
    "UNPAID": "in_transit",
    "PENDING": "in_transit",
    "READY_TO_SHIP": "in_transit",
    "PROCESSED": "in_transit",
    "RETRY_SHIP": "in_transit",
    "SHIPPED": "in_transit",
    "INVOICE_PENDING": "in_transit",
    "TO_CONFIRM_RECEIVE": "delivered",
    "COMPLETED": "delivered",
    "IN_CANCEL": "cancelled",
    "CANCELLED": "cancelled",
    "TO_RETURN": "refunded_not_received",
}
UNKNOWN_STATUS = "unknown"
BUNDLE_DEAL = "bundle_deal"
MAX_LINES = 999


@dataclass
class MappedOrders:
    rows: list[dict[str, Any]] = field(default_factory=list)
    #: orders left to the Connector because a combo line has no price here
    combo_orders: int = 0
    #: orders or lines missing a field the row needs (counted, never guessed)
    incomplete: int = 0


def _line(item: Mapping[str, Any], index: int, base: dict[str, Any]) -> dict[str, Any] | None:
    qty = count(item.get("model_quantity_purchased"))
    original = amount(item.get("model_original_price"))
    deal = amount(item.get("model_discounted_price"))
    if qty is None or original is None or deal is None:
        return None
    row: dict[str, Any] = {
        **base,
        "line_no": min(index, MAX_LINES),
        "qty": qty,
        "original_price": original,
        "deal_price": deal,
        "seller_subsidy": amount(max(Decimal(0), (Decimal(original) - Decimal(deal)) * qty)),
    }
    put(row, "sku", text(item.get("item_sku"), 120))
    put(row, "variation_sku", text(item.get("model_sku"), 120))
    put(row, "variation_name", text(item.get("model_name"), 120))
    put(row, "returned_qty", count(item.get("returned_qty")))
    if id_text(item.get("add_on_deal_id")):
        row["promo_kind"] = "add_on"
    extra: dict[str, Any] = {}
    for key in ("item_id", "model_id"):
        value = id_text(item.get(key))
        if value is not None:
            extra[key] = int(value)
    if extra:
        row["extra"] = extra
    return row


def map_order_lines(
    orders: Iterable[Mapping[str, Any]], order_ref: Callable[[str], str]
) -> MappedOrders:
    out = MappedOrders()
    for order in orders:
        order_sn = text(order.get("order_sn"), 64)
        ordered_at = wall_clock(order.get("create_time"))
        items = records(order.get("item_list"))
        if order_sn is None or ordered_at is None or not items:
            out.incomplete += 1
            continue
        if any(item.get("promotion_type") == BUNDLE_DEAL for item in items):
            out.combo_orders += 1
            continue
        raw_status = str(order.get("order_status") or "")
        status = ORDER_STATUS.get(raw_status, UNKNOWN_STATUS)
        base: dict[str, Any] = {
            "order_ref": order_ref(order_sn),
            "ordered_at": ordered_at,
            "status": status,
        }
        paid_at = wall_clock(order.get("pay_time"))
        if paid_at is None and raw_status not in ("UNPAID", "PENDING"):
            paid_at = ordered_at
        put(base, "paid_at", paid_at)
        lines = [_line(item, index, base) for index, item in enumerate(items)]
        if any(line is None for line in lines):
            out.incomplete += 1
            continue
        out.rows.extend(line for line in lines if line is not None)
    return out
