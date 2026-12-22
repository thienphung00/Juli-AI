"""``payment.get_escrow_detail_batch`` -> the gateway's ``order_income`` rows (spec v3 §6.5
row 2, ``order_settlements``).

Each escrow line fills the ``order_income`` field that the same Seller Centre income line fills
on the Connector's read (``orders-map.ts`` ``INCOME_LABELS``) and on the income export
(``scripts/shopee_exports/income.py``); costs are the positive amounts Shopee states,
``payout`` is the escrow amount:

=========================  ===========================================  ====================
Shopee ``order_income``    Seller Centre line / income export column    ``order_income``
=========================  ===========================================  ====================
escrow_amount              Số tiền cuối cùng / Tổng tiền đã thanh toán  payout
commission_fee             Phí cố định                                  fee_fixed
service_fee                Phí Dịch Vụ                                  fee_service
seller_transaction_fee     Phí xử lý giao dịch / Phí thanh toán         fee_payment
order_ams_commission_fee   Phí hoa hồng Tiếp thị liên kết               affiliate_commission
actual_shipping_fee        Phí vận chuyển thực tế                       ship_actual_cost
shopee_shipping_rebate     Phí vận chuyển được trợ giá từ Shopee        ship_shopee_subsidy
buyer_paid_shipping_fee    Phí vận chuyển Người mua trả                 ship_buyer_paid
voucher_from_seller        Mã giảm giá của Shop                         seller_voucher_borne
seller_coin_cash_back      Mã hoàn xu do Người Bán chịu                 seller_coin_borne
seller_lost_compensation   Đền bù đơn mất hàng                          lost_compensation
withholding_vat_tax        Thuế GTGT                                    vat_withheld
withholding_pit_tax        Thuế TNCN                                    pit_withheld
=========================  ===========================================  ====================

The order's buyer-side vouchers (Q204, verifier R2): ``voucher_from_seller`` /
``voucher_from_shopee`` ("final value of voucher provided by Seller / Shopee for the order",
API reference) also fill ``order_shop_voucher`` / ``order_platform_voucher``, which the gateway
splits onto the order's lines that still hold 0 (rule B, api like the Connector).
``buyer_payment_info`` states the same pair at checkout, but it is a buyer object (payment
method) and stays outside the allowlist.

Not mapped (no field of this answer states them): ``fee_infra`` / ``fee_voucher_xtra`` (parts
of Phí Dịch Vụ), ``fee_piship``, ``fee_nttd``, ``product_price``, ``refund_amount``,
``net_shipping_cost``. Absent stays absent: the gateway keeps the stored value (a NULL never
clears).
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field
from typing import Any

from juli_backend.ingest.adapters.shopee_api.fields import amount, put, text

INCOME_FIELDS: dict[str, str] = {
    "commission_fee": "fee_fixed",
    "service_fee": "fee_service",
    "seller_transaction_fee": "fee_payment",
    "order_ams_commission_fee": "affiliate_commission",
    "actual_shipping_fee": "ship_actual_cost",
    "shopee_shipping_rebate": "ship_shopee_subsidy",
    "buyer_paid_shipping_fee": "ship_buyer_paid",
    "voucher_from_seller": "seller_voucher_borne",
    "seller_coin_cash_back": "seller_coin_borne",
    "seller_lost_compensation": "lost_compensation",
    "withholding_vat_tax": "vat_withheld",
    "withholding_pit_tax": "pit_withheld",
}
#: the order's buyer-side vouchers (split onto the lines by the gateway, rule B)
ORDER_VOUCHER_FIELDS: dict[str, str] = {
    "voucher_from_seller": "order_shop_voucher",
    "voucher_from_shopee": "order_platform_voucher",
}


@dataclass
class MappedIncome:
    rows: list[dict[str, Any]] = field(default_factory=list)
    incomplete: int = 0


def map_order_income(
    escrows: Iterable[Mapping[str, Any]], order_ref: Callable[[str], str]
) -> MappedIncome:
    """``escrows``: the ``escrow_detail`` objects of the batch answer."""
    out = MappedIncome()
    seen: set[str] = set()
    for detail in escrows:
        order_sn = text(detail.get("order_sn"), 64)
        income = detail.get("order_income")
        if order_sn is None or not isinstance(income, Mapping):
            out.incomplete += 1
            continue
        ref = order_ref(order_sn)
        if ref in seen:
            continue
        seen.add(ref)
        row: dict[str, Any] = {"order_ref": ref}
        put(row, "payout", amount(income.get("escrow_amount"), signed=True))
        for source, target in (*INCOME_FIELDS.items(), *ORDER_VOUCHER_FIELDS.items()):
            put(row, target, amount(income.get(source)))
        out.rows.append(row)
    return out
