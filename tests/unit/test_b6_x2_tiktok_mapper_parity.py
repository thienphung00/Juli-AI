"""Batch 6 T6-C (B6-5, B6-6a, B6-6c): TikTok mapper follows the Shopee writer rules.

- an unknown TikTok order status is ``None`` (stored NULL = unknown, owner #327), never a guessed
  ``in_transit`` / ``pending``; the explicit mappings (UNPAID -> pending, ON_HOLD -> on_hold)
  stay; every value the mapper can emit is in the ONE vocabulary ``ORDER_LINE_STATUSES``;
- a line without a ``product_id`` gets the ``sku:unmapped`` placeholder (Shopee ``writers``),
  never ``""``;
- the TikTok order ref is the backend keyed hash with its own domain (``tiktok-order|``).

Synthetic payloads only."""

from __future__ import annotations

import re
import uuid

import pytest

from juli_backend.models.shopee_profit import ITEM_LEVEL_VARIATION, ORDER_LINE_STATUSES
from juli_backend.services.ingest import order_ref as refs
from juli_backend.services.ingest import tiktok_mapper as tm
from juli_backend.services.ingest.item_ids import UNMAPPED_ITEM, is_placeholder_item
from juli_backend.services.shopee_profit.order_profit import OrderStatus, status_from_stored

SHOP = uuid.UUID("00000000-0000-4000-8000-0000000000b6")
CREATED = 1_790_000_000
KEY = b"k" * 32


def _order(status: str = "COMPLETED", *, paid: bool = True, product_id: str | None = "7001"):
    item = {
        "id": "51",
        "sku_id": "6001",
        "seller_sku": "SYN-A",
        "original_price": "100000",
        "sale_price": "90000",
        "seller_discount": "10000",
        "platform_discount": "0",
        "currency": "VND",
    }
    if product_id is not None:
        item["product_id"] = product_id
    order = {
        "id": "900000000000000042",
        "status": status,
        "create_time": CREATED,
        "payment": {"currency": "VND"},
        "line_items": [item],
    }
    if paid:
        order["paid_time"] = CREATED + 60
    return order


@pytest.mark.parametrize("paid", [True, False])
def test_unknown_status_is_none_never_a_guess(paid: bool) -> None:
    status, warning = tm.map_status("SOME_NEW_STATUS", paid=paid)

    assert status is None
    assert warning == f"{tm.WARN_STATUS}:some_new_status"


def test_empty_status_is_unknown_too() -> None:
    assert tm.map_status(None, paid=True)[0] is None


def test_explicit_mappings_are_kept() -> None:
    assert tm.map_status("UNPAID")[0] == "pending"
    assert tm.map_status("ON_HOLD", paid=True)[0] == "on_hold"
    assert tm.map_status("SHIPPED", paid=True)[0] == "in_transit"
    assert tm.map_status("COMPLETED", paid=True)[0] == "delivered"


def test_one_status_vocabulary() -> None:
    emitted = set(tm._STATUS_MAP.values()) | {
        v for v in tm.RETURN_STATUS_MAP.values() if v is not None
    }
    emitted.add(OrderStatus.CANCELLED.value)
    assert emitted <= set(ORDER_LINE_STATUSES)


def test_an_unknown_order_maps_to_lines_with_no_status() -> None:
    mapped = tm.map_order(_order("SOME_NEW_STATUS"), shop_id=SHOP, ref_of=lambda i: "r")

    assert [line.status for line in mapped.lines] == [None]
    assert f"{tm.WARN_STATUS}:some_new_status" in mapped.warnings
    # read side: a NULL status counts as unknown (counted in đơn / GMV, shown "-")
    assert status_from_stored(mapped.lines[0].status) is OrderStatus.UNKNOWN


def test_missing_product_id_gets_the_unmapped_placeholder() -> None:
    mapped = tm.map_order(_order(product_id=None), shop_id=SHOP, ref_of=lambda i: "r")

    line = mapped.lines[0]
    assert line.item_id == UNMAPPED_ITEM
    assert is_placeholder_item(line.item_id)
    assert line.variation_id == "6001"  # b6-gap-sku-dropped: the sku_id is kept, not dropped
    assert line.variation_sku == "SYN-A"  # the SKU label stays in the sku columns


def test_missing_product_and_sku_id_falls_back_to_the_item_level_variation() -> None:
    order = _order(product_id=None)
    del order["line_items"][0]["sku_id"]
    line = tm.map_order(order, shop_id=SHOP, ref_of=lambda i: "r").lines[0]

    assert (line.item_id, line.variation_id) == (UNMAPPED_ITEM, ITEM_LEVEL_VARIATION)


def test_empty_product_id_gets_the_placeholder_too() -> None:
    mapped = tm.map_order(_order(product_id="  "), shop_id=SHOP, ref_of=lambda i: "r")

    assert mapped.lines[0].item_id == UNMAPPED_ITEM


def test_a_known_product_keeps_its_ids() -> None:
    line = tm.map_order(_order(), shop_id=SHOP, ref_of=lambda i: "r").lines[0]

    assert (line.item_id, line.variation_id) == ("7001", "6001")


def test_tiktok_ref_is_a_keyed_hash_with_its_own_domain() -> None:
    order_id = "900000000000000042"
    ref = refs.tiktok_order_ref(order_id, KEY)

    assert re.fullmatch(r"[0-9a-f]{32}", ref)
    assert order_id not in ref
    assert ref != refs.order_ref(order_id, KEY)  # never the Shopee ref of the same id
    assert ref == refs.tiktok_order_ref(f" {order_id} ", KEY)  # same normalisation as Shopee
    assert ref != refs.tiktok_order_ref(order_id, b"x" * 32)


def test_tiktok_ref_fn_uses_the_shop_key(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(refs.ENV_MASTER, "m" * 32)
    other = uuid.UUID("00000000-0000-4000-8000-0000000000b7")

    a, b = refs.tiktok_ref_fn(SHOP), refs.tiktok_ref_fn(other)

    key = refs.shop_key(b"m" * 32, SHOP)
    assert a("1") == refs.tiktok_order_ref("1", key)
    assert a("1") != b("1")


def test_tiktok_ref_fn_without_a_master_key_raises(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv(refs.ENV_MASTER, raising=False)

    with pytest.raises(refs.OrderRefKeyUnavailable) as excinfo:
        refs.tiktok_ref_fn(SHOP)
    assert excinfo.type is refs.OrderRefKeyUnavailable
