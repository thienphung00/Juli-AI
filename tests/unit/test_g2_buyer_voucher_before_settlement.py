"""batch-1220-w3 ETL-G2 gap 8: the shop voucher of an order lands BEFORE its settlement.

The order page shows "Thanh toán của Người Mua › Mã giảm giá của Shop" while the order is still in
transit (capture 2026-12-21, view only), long before Shopee settles it. The Connector posts that
block as an ``order_income`` row carrying ONLY the buyer vouchers (no payout, no fee): the voucher
is split onto the order's lines as today (``split_order_vouchers`` unchanged), but the row is not
a settlement, so no ``order_settlements`` row is written. A settlement row would hide the order
from the unsettled list (``read_days._unsettled_condition``) and read as a payout of NULL.

Synthetic orders only.
"""

from __future__ import annotations

from decimal import Decimal

import pytest

from juli_backend.models.shopee_profit import ShopeeOrderIncome
from juli_backend.services.ingest.rate_limit import InMemoryRateGate, set_ingest_rate_gate
from tests.unit.test_ingest_order_discounts_1124a import (
    _contract,
    _ingest,
    _line,
    _lines,
    _lines_body,
)
from tests.unit.test_shopee_file_datasets import _rows, _shop


@pytest.fixture(autouse=True)
def generous_gate():
    set_ingest_rate_gate(InMemoryRateGate())
    yield
    set_ingest_rate_gate(None)


REF = "0123456789abcdef0123456789abcdef"


def _buyer_only(shop_voucher: int | None = None, platform_voucher: int | None = None):
    body = _contract("order_income.body.json")
    row: dict[str, object] = {"order_ref": REF}
    if shop_voucher is not None:
        row["order_shop_voucher"] = shop_voucher
    if platform_voucher is not None:
        row["order_platform_voucher"] = platform_voucher
    body["rows"] = [row]
    return body


async def test_an_in_transit_shop_voucher_is_split_without_a_settlement_row(session):
    shop = await _shop(session)
    in_transit = [_line(0, 60_000, status="in_transit"), _line(1, 40_000, status="in_transit")]
    await _ingest(session, shop, "order_lines", _lines_body(in_transit))
    await _ingest(session, shop, "order_income", _buyer_only(shop_voucher=10_000))
    first, second = await _lines(session, shop)
    assert (first.shop_voucher_share, second.shop_voucher_share) == (
        Decimal(6_000),
        Decimal(4_000),
    )
    assert await _rows(session, ShopeeOrderIncome, shop) == []


async def test_the_later_settlement_writes_its_row_and_keeps_the_split(session):
    shop = await _shop(session)
    await _ingest(session, shop, "order_lines", _lines_body([_line(0, 100_000)]))
    await _ingest(session, shop, "order_income", _buyer_only(shop_voucher=10_000))
    settled = _contract("order_income.body.json")
    settled["rows"] = [
        {"order_ref": REF, "payout": 80_000, "product_price": 100_000, "order_shop_voucher": 10_000}
    ]
    await _ingest(session, shop, "order_income", settled)
    (line,) = await _lines(session, shop)
    assert line.shop_voucher_share == Decimal(10_000)
    (settlement,) = await _rows(session, ShopeeOrderIncome, shop)
    assert settlement.payout == Decimal(80_000)
