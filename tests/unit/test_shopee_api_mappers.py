"""SAPI-R1 (spec G-1218-shopee-api v3 §6.5): the ``shopee_api`` adapter maps Shopee's answers to
the gateway's existing Shopee row models, field by field, with no formula and no new column.

Inputs are the saved sandbox answers (``tests/fixtures/shopee_api``: field paths of the SAPI-V0
captures, or Shopee's API reference where the sandbox list was empty) passed through their
payload allowlist, with the values a test needs set on top. Every row is validated by the real
row model the gateway uses.
"""

from __future__ import annotations

import copy
import json
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest

from juli_backend.ingest.adapters.shopee_api import windows
from juli_backend.ingest.adapters.shopee_api.income import map_order_income
from juli_backend.ingest.adapters.shopee_api.orders import ORDER_STATUS, map_order_lines
from juli_backend.ingest.adapters.shopee_api.products import map_catalog
from juli_backend.ingest.adapters.shopee_api.promotions import map_programmes, map_vouchers
from juli_backend.ingest.adapters.shopee_api.returns import map_returns
from juli_backend.services.ingest.schemas import (
    ORDER_STATUSES,
    ShopeeItemCatalogRow,
    ShopeeOrderIncomeRow,
    ShopeeOrderLineRow,
    ShopeeOrderReturnRow,
    ShopeePromotionRow,
    ShopeeVoucherSettingRow,
)
from juli_backend.services.privacy.payload_allowlist import (
    SHOPEE,
    allowlist_payload,
    shopee_api_endpoint,
)

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures" / "shopee_api"
#: 2026-12-20 09:30:00 Vietnam = 02:30 UTC
CREATED = 1_797_733_800
PAID = CREATED + 600


def ref(order_sn: str) -> str:
    return f"{abs(hash(order_sn)) % 16**32:032x}"


def answer(name: str, path: str) -> dict[str, Any]:
    raw = json.loads((FIXTURES / name).read_text("utf-8"))
    return allowlist_payload(SHOPEE, shopee_api_endpoint(path), raw)


def order(**over: Any) -> dict[str, Any]:
    detail = answer("order.get_order_detail.json", "/api/v2/order/get_order_detail")
    found = copy.deepcopy(detail["response"]["order_list"][0])
    item = found["item_list"][0]
    item.update(
        item_id=1001,
        model_id=2002,
        item_sku="SKU-A",
        model_sku="SKU-A-RED",
        model_name="Đỏ",
        model_original_price=100000.0,
        model_discounted_price=80000.0,
        model_quantity_purchased=2,
        returned_qty=0,
        add_on_deal_id=0,
        promotion_type="product_promotion",
    )
    found.update(
        order_sn="2612200001ABCD",
        order_status="COMPLETED",
        create_time=CREATED,
        pay_time=PAID,
        update_time=PAID,
    )
    found.update(over)
    return found


# -- windows ------------------------------------------------------------------------------------


def test_wall_clock_is_vietnam_time_without_offset():
    assert windows.wall_clock(CREATED) == "2026-12-20T09:30:00"
    assert windows.wall_clock(0) is None
    assert windows.wall_clock(None) is None


def test_the_window_starts_15_minutes_before_the_last_post_and_never_spans_15_days():
    now = datetime(2026, 12, 21, 3, 0, tzinfo=UTC)
    last = datetime(2026, 12, 21, 2, 45, tzinfo=UTC)
    window = windows.update_window(last, now)
    assert (window.end - window.start, window.first) == (30 * 60, False)
    old = windows.update_window(datetime(2026, 11, 1, tzinfo=UTC), now)
    assert old.end - old.start == 15 * 86400
    first = windows.update_window(None, now)
    assert (first.end - first.start, first.first) == (15 * 86400, True)


# -- orders -------------------------------------------------------------------------------------


def test_an_order_maps_to_the_connector_order_line_row():
    mapped = map_order_lines([order()], ref)
    (row,) = mapped.rows
    line = ShopeeOrderLineRow.model_validate(row)
    assert line.order_ref == ref("2612200001ABCD")
    assert (line.line_no, line.status, line.qty) == (0, "delivered", Decimal(2))
    assert line.ordered_at == datetime(2026, 12, 20, 9, 30)
    assert line.paid_at == datetime(2026, 12, 20, 9, 40)
    assert (line.original_price, line.deal_price) == (Decimal(100000), Decimal(80000))
    assert line.seller_subsidy == Decimal(40000)  # (100,000 - 80,000) x 2, the Connector's field
    assert (line.sku, line.variation_sku, line.variation_name) == ("SKU-A", "SKU-A-RED", "Đỏ")
    assert line.extra == {"item_id": 1001, "model_id": 2002}
    assert "2612200001ABCD" not in json.dumps(mapped.rows)


def test_every_mapped_order_status_is_a_canonical_status():
    assert set(ORDER_STATUS.values()) <= set(ORDER_STATUSES)


@pytest.mark.parametrize(
    ("shopee", "juli"),
    [
        ("UNPAID", "in_transit"),
        ("SHIPPED", "in_transit"),
        ("TO_CONFIRM_RECEIVE", "delivered"),
        ("CANCELLED", "cancelled"),
        ("TO_RETURN", "refunded_not_received"),
        ("SOMETHING_NEW", "unknown"),
    ],
)
def test_order_status(shopee, juli):
    (row,) = map_order_lines([order(order_status=shopee)], ref).rows
    assert row["status"] == juli


def test_an_unpaid_order_has_no_paid_time_and_a_cod_order_is_paid_at_creation():
    (unpaid,) = map_order_lines([order(order_status="UNPAID", pay_time=0)], ref).rows
    assert "paid_at" not in unpaid
    (cod,) = map_order_lines([order(order_status="READY_TO_SHIP", pay_time=0)], ref).rows
    assert cod["paid_at"] == cod["ordered_at"]


def test_an_add_on_line_is_marked_and_lines_keep_their_place():
    first = order()
    second = copy.deepcopy(first["item_list"][0])
    second.update(item_id=1003, model_id=2004, add_on_deal_id=77, promotion_type="add_on_deal_sub")
    first["item_list"].append(second)
    rows = map_order_lines([first], ref).rows
    assert [r["line_no"] for r in rows] == [0, 1]
    assert [r.get("promo_kind") for r in rows] == [None, "add_on"]


def test_an_order_with_a_combo_line_is_left_to_the_connector_never_posted_at_price_0():
    combo = order()
    combo["item_list"][0].update(promotion_type="bundle_deal", model_discounted_price=0)
    mapped = map_order_lines([combo, order(order_sn="2612200002ABCD")], ref)
    assert (len(mapped.rows), mapped.combo_orders) == (1, 1)
    assert mapped.rows[0]["order_ref"] == ref("2612200002ABCD")


def test_an_order_missing_a_price_is_counted_not_guessed():
    broken = order()
    del broken["item_list"][0]["model_discounted_price"]
    mapped = map_order_lines([broken], ref)
    assert (mapped.rows, mapped.incomplete) == ([], 1)


# -- income -------------------------------------------------------------------------------------


def escrow(**income: Any) -> dict[str, Any]:
    batch = answer(
        "payment.get_escrow_detail_batch.json", "/api/v2/payment/get_escrow_detail_batch"
    )
    detail = copy.deepcopy(batch["response"][0]["escrow_detail"])
    detail["order_sn"] = "2612200001ABCD"
    values: dict[str, Any] = dict(
        escrow_amount=61000.0,
        commission_fee=8000.0,
        service_fee=6000.0,
        seller_transaction_fee=4000.0,
        order_ams_commission_fee=0.0,
        actual_shipping_fee=30000.0,
        shopee_shipping_rebate=15000.0,
        buyer_paid_shipping_fee=15000.0,
        voucher_from_seller=10000.0,
        seller_coin_cash_back=0.0,
        seller_lost_compensation=0.0,
        withholding_vat_tax=1600.0,
        withholding_pit_tax=800.0,
    )
    detail["order_income"].update({**values, **income})
    return detail


def test_an_escrow_maps_to_the_order_income_row():
    (row,) = map_order_income([escrow()], ref).rows
    income = ShopeeOrderIncomeRow.model_validate(row)
    assert income.order_ref == ref("2612200001ABCD")
    assert income.payout == Decimal(61000)
    assert (income.fee_fixed, income.fee_service, income.fee_payment) == (
        Decimal(8000),
        Decimal(6000),
        Decimal(4000),
    )
    assert (income.ship_actual_cost, income.ship_shopee_subsidy, income.ship_buyer_paid) == (
        Decimal(30000),
        Decimal(15000),
        Decimal(15000),
    )
    assert income.seller_voucher_borne == Decimal(10000)
    assert (income.vat_withheld, income.pit_withheld) == (Decimal(1600), Decimal(800))


def test_the_escrow_vouchers_are_the_buyer_side_order_vouchers():
    """Q204 / verifier: ``voucher_from_seller`` / ``voucher_from_shopee`` ("final value of voucher
    provided by Seller / Shopee for the order") are the order's buyer-side vouchers the gateway
    splits onto the lines; the seller's share stays ``seller_voucher_borne`` too."""
    (row,) = map_order_income(
        [escrow(voucher_from_seller=10000.0, voucher_from_shopee=5000.0)], ref
    ).rows
    income = ShopeeOrderIncomeRow.model_validate(row)
    assert (income.order_shop_voucher, income.order_platform_voucher) == (
        Decimal(10000),
        Decimal(5000),
    )
    assert income.seller_voucher_borne == Decimal(10000)


def test_a_field_the_escrow_does_not_state_stays_absent_never_0():
    detail = escrow()
    del detail["order_income"]["withholding_pit_tax"]
    (row,) = map_order_income([detail], ref).rows
    assert "pit_withheld" not in row
    # fields no escrow line states are never sent
    for absent in ("fee_piship", "fee_infra", "fee_voucher_xtra", "product_price", "refund_amount"):
        assert absent not in row


def test_a_negative_payout_is_kept_signed():
    (row,) = map_order_income([escrow(escrow_amount=-25000.0)], ref).rows
    assert ShopeeOrderIncomeRow.model_validate(row).payout == Decimal(-25000)


# -- products -----------------------------------------------------------------------------------


def test_items_and_models_map_to_the_catalogue_rows():
    base = answer("product.get_item_base_info.json", "/api/v2/product/get_item_base_info")
    item = copy.deepcopy(base["response"]["item_list"][0])
    item.update(item_id=1001, item_name="Áo thun", item_sku="SKU-A", item_status="NORMAL")
    models = answer("product.get_model_list.json", "/api/v2/product/get_model_list")
    model = copy.deepcopy(models["response"]["model"][0])
    model.update(model_id=2002, model_name="Đỏ", model_sku="SKU-A-RED")
    rows = [ShopeeItemCatalogRow.model_validate(r) for r in map_catalog([item], {"1001": [model]})]
    assert [(r.item_id, r.variation_id) for r in rows] == [("1001", ""), ("1001", "2002")]
    assert (rows[0].item_name, rows[0].seller_sku, rows[0].status) == ("Áo thun", "SKU-A", "1")
    assert (rows[1].variation_name, rows[1].seller_sku) == ("Đỏ", "SKU-A-RED")


def test_a_status_with_no_known_seller_centre_code_is_not_posted():
    (row,) = map_catalog([{"item_id": 1001, "item_name": "x", "item_status": "UNLIST"}], {})
    assert "status" not in row


# -- promotions ---------------------------------------------------------------------------------


def test_discounts_and_add_ons_map_to_the_programme_snapshot():
    discounts = answer(
        "discount.get_discount_list_docschema.json", "/api/v2/discount/get_discount_list"
    )["response"]["discount_list"]
    discounts[0].update(
        discount_id=501,
        discount_name="Sale 12.12",
        status="ongoing",
        start_time=CREATED,
        end_time=CREATED + 86400,
    )
    add_ons = answer(
        "add_on_deal.get_add_on_deal_list_docschema.json",
        "/api/v2/add_on_deal/get_add_on_deal_list",
    )["response"]["add_on_deal_list"]
    add_ons[0].update(
        add_on_deal_id=601, add_on_deal_name="Mua kèm", start_time=CREATED, end_time=0
    )
    rows = [ShopeePromotionRow.model_validate(r) for r in map_programmes(discounts, add_ons)]
    assert [(r.promo_type, r.program_name, r.ordinal) for r in rows] == [
        ("Chương Trình Khuyến Mãi", "Sale 12.12", 0),
        ("Mua Kèm Deal Sốc", "Mua kèm", 0),
    ]
    assert rows[0].starts_at == datetime(2026, 12, 20, 9, 30)
    assert rows[0].ends_at == datetime(2026, 12, 21, 9, 30)
    assert rows[1].ends_at is None
    assert all(r.sales is None and r.orders is None for r in rows)  # a snapshot, no numbers


def test_vouchers_map_to_voucher_settings():
    listed = answer("voucher.get_voucher_list_docschema.json", "/api/v2/voucher/get_voucher_list")[
        "response"
    ]["voucher_list"]
    fixed = dict(listed[0])
    fixed.update(
        voucher_id=701,
        voucher_name="Giảm 10K",
        voucher_code="SHOP10K",
        reward_type=1,
        discount_amount=10000.0,
        percentage=0,
        usage_quantity=100,
        current_usage=7,
        start_time=CREATED,
        end_time=CREATED + 86400,
    )
    percent = dict(fixed, voucher_id=702, reward_type=2, percentage=15, discount_amount=0)
    cashback = dict(fixed, voucher_id=703, reward_type=3, percentage=5, discount_amount=0)
    rows = {
        r.voucher_id: r
        for r in (
            ShopeeVoucherSettingRow.model_validate(v)
            for v in map_vouchers([fixed, percent, cashback])
        )
    }
    assert rows["701"].discount_amount == Decimal(10000) and rows["701"].discount_percent is None
    assert rows["702"].discount_percent == Decimal(15) and rows["702"].discount_amount is None
    assert rows["703"].discount_percent is None  # coin cashback is not a discount
    assert (rows["701"].usage_limit, rows["701"].current_usage) == (Decimal(100), Decimal(7))


# -- returns ------------------------------------------------------------------------------------


def a_return(**over: Any) -> dict[str, Any]:
    listed = answer("returns.get_return_list_docschema.json", "/api/v2/returns/get_return_list")[
        "response"
    ]["return"]
    entry = dict(listed[0])
    entry.update(
        return_sn="2612200000RET1",
        order_sn="2612200001ABCD",
        status="ACCEPTED",
        return_solution=0,
        needs_logistics=True,
        refund_amount=80000.0,
        update_time=PAID,
    )
    entry.update(over)
    return entry


@pytest.mark.parametrize(
    ("over", "status"),
    [
        ({}, "refunded_accepted"),
        ({"status": "CANCELLED"}, "keeps_own"),
        ({"return_solution": 1, "needs_logistics": False}, "unresolved"),
        ({"status": "REQUESTED"}, "unresolved"),
        ({"status": "CLOSED"}, "unresolved"),
    ],
)
def test_return_status_is_mapped_only_where_the_meaning_supports_it(over, status):
    (row,) = map_returns([a_return(**over)], ref)
    parsed = ShopeeOrderReturnRow.model_validate(row)
    assert parsed.status == status
    assert parsed.order_ref == ref("2612200001ABCD")
    assert parsed.refund_amount == Decimal(80000)
    assert parsed.return_id == "2612200000RET1"
    assert parsed.combo is not None


def test_one_row_per_order_the_newest_return_wins():
    old = a_return(status="CANCELLED", update_time=PAID)
    new = a_return(return_sn="2612200000RET2", update_time=PAID + 60)
    (row,) = map_returns([old, new], ref)
    assert (row["status"], row["return_id"]) == ("refunded_accepted", "2612200000RET2")
