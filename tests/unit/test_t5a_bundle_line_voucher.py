"""t5a item 1: a Shopee bundle-deal line and the order's shop voucher (Seller Centre Q183).

Rule pinned (client-neutral): on a bundle-deal line ``deal_price`` is per unit and ALREADY net of
the bundle; ``bundle_discount`` is the bundle's whole discount on the order, information only,
never subtracted again; the list price is unknown on such a line (the Connector posts the deal
as ``original_price``) and the backend never derives one. The order's shop voucher reaches the
line through the order_income split, before the order is settled and after.
"""

from __future__ import annotations

from decimal import Decimal

import tests.unit.test_ingest_order_discounts_1124a as _discounts
from juli_backend.models.shopee_profit import ShopeeOrderIncome
from tests.unit.test_g2_buyer_voucher_before_settlement import _buyer_only
from tests.unit.test_ingest_order_discounts_1124a import (
    REF,
    _ingest,
    _line,
    _lines,
    _lines_body,
)
from tests.unit.test_shopee_file_datasets import _rows, _shop

generous_gate = _discounts.generous_gate  # the module's autouse fixture, applied here too


def _bundle_pair():
    """Two units at a unit deal price of 95.000 (list 100.000 on the page, not posted)."""
    return _line(0, 95_000, qty=2, promo_kind="bundle", bundle_discount=10_000)


def _assert_rule(line):
    assert line.deal_price == Decimal(95_000)  # per unit, already net of the bundle
    assert line.bundle_discount == Decimal(10_000)  # the pair's whole discount, as posted
    assert line.original_price == Decimal(95_000)  # the posted value; no list price is invented


async def test_a_bundle_line_gets_the_shop_voucher_before_settlement_and_no_settlement_row(session):
    shop = await _shop(session)
    await _ingest(session, shop, "order_lines", _lines_body([_bundle_pair()]))
    await _ingest(session, shop, "order_income", _buyer_only(shop_voucher=5_000))
    (line,) = await _lines(session, shop)
    assert line.shop_voucher_share == Decimal(5_000)
    _assert_rule(line)
    assert await _rows(session, ShopeeOrderIncome, shop) == []


async def test_a_bundle_line_keeps_the_shop_voucher_after_settlement(session):
    shop = await _shop(session)
    await _ingest(session, shop, "order_lines", _lines_body([_bundle_pair()]))
    settled = _buyer_only(shop_voucher=5_000)
    settled["rows"] = [
        {"order_ref": REF, "payout": 128_000, "product_price": 190_000, "order_shop_voucher": 5_000}
    ]
    await _ingest(session, shop, "order_income", settled)
    (line,) = await _lines(session, shop)
    assert line.shop_voucher_share == Decimal(5_000)
    _assert_rule(line)
    (income,) = await _rows(session, ShopeeOrderIncome, shop)
    assert income.payout == Decimal(128_000)


async def test_a_bundle_line_posted_without_a_voucher_stays_zero_until_the_income_row(session):
    shop = await _shop(session)
    await _ingest(session, shop, "order_lines", _lines_body([_bundle_pair()]))
    (line,) = await _lines(session, shop)
    assert line.shop_voucher_share == Decimal(0)
    _assert_rule(line)
