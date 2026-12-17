"""R1.P6 (D475, D487): an order line whose variant cannot be resolved is marked pack unknown, not
guessed; the line is still costed as one item, so COGS and profit do not move. Synthetic data."""

from __future__ import annotations

from datetime import datetime
from decimal import Decimal

from juli_backend.services.shopee_analytics.catalog import RawItem, build_catalog
from juli_backend.services.shopee_analytics.engine import RawLine, to_shop_lines
from juli_backend.services.shopee_analytics.product import PACK_UNKNOWN_LABEL
from juli_backend.services.shopee_builder.variations import PACK_SOURCE_LABELS
from juli_backend.services.shopee_profit.pack import (
    SOURCE_SINGLE,
    SOURCE_UNKNOWN,
    line_pack_unknown,
)

D = Decimal


def _raw(**over) -> RawLine:
    base = dict(
        order_ref=f"{1:032x}",
        line_no=0,
        ordered_at=datetime(2026, 10, 3, 10),
        paid_at=datetime(2026, 10, 3, 10),
        status="delivered",
        item_id="11",
        sku="G1",
        variation_sku="G1-A",
        variation_name="",
        qty=1,
        original_price=D(99_000),
        deal_price=D(90_000),
        shop_voucher_share=D(0),
        bundle_discount=D(0),
        promo_kind="discount",
        voucher_code=None,
        affiliate=False,
        commission=None,
        fee_fixed=None,
        fee_service=None,
        fee_payment=None,
        fee_other=None,
        buyer_shipping_fee=None,
        bank_promo=None,
        ad_attributed=None,
    )
    return RawLine(**{**base, **over})


SHARED = build_catalog(
    [
        RawItem("11", "", "Găng", None, "G1", "ok"),
        RawItem("11", "111", None, "Combo 3 hộp", "G1-A", "ok"),
        RawItem("11", "112", None, "Combo 5 hộp", "G1-A", "ok"),
    ]
)
NO_VARIANT = build_catalog([RawItem("11", "", "Găng", None, "G1", "ok")])
PLAIN = build_catalog(
    [
        RawItem("11", "", "Găng", None, "G1", "ok"),
        RawItem("11", "111", None, "Màu đỏ", "G1-A", "ok"),
        RawItem("11", "112", None, "Màu xanh", "G1-A", "ok"),
    ]
)


def test_ops_pack_unknown_shared_sku() -> None:
    (line,) = to_shop_lines([_raw()], SHARED)
    assert (line.pack_count, line.pack_source) == (1, SOURCE_UNKNOWN)
    assert line_pack_unknown("", ["Combo 3 hộp", "Combo 5 hộp"])
    assert line_pack_unknown(None, ["Combo 3 hộp", "Màu đỏ"])


def test_ops_pack_unknown_needs_a_sibling_that_states_a_pack() -> None:
    # D488: no sibling states a pack (a lone listing): a genuine single, never unknown
    (line,) = to_shop_lines([_raw(variation_sku=None)], NO_VARIANT)
    assert (line.pack_count, line.pack_source) == (1, SOURCE_SINGLE)
    assert not line_pack_unknown(None, [])


def test_pack_unknown_is_not_a_genuine_single() -> None:
    (plain,) = to_shop_lines([_raw()], PLAIN)
    assert (plain.pack_count, plain.pack_source) == (1, SOURCE_SINGLE)
    # a named variant without a pack word next to siblings that state one IS unknown
    (named,) = to_shop_lines([_raw(variation_name="Màu đỏ")], SHARED)
    assert (named.pack_count, named.pack_source) == (1, SOURCE_UNKNOWN)
    assert not line_pack_unknown("Màu đỏ", [])
    assert not line_pack_unknown("Combo 3 hộp", ["Combo 3 hộp", "Combo 5 hộp"])


def test_cogs_unchanged_for_unknown_pack() -> None:
    # same cost key, quantity and price as a genuine single line of the same SKU: the unknown
    # mark changes only the source string
    (unknown,) = to_shop_lines([_raw()], SHARED)
    (single,) = to_shop_lines([_raw(variation_name="Màu đỏ")], PLAIN)
    assert unknown.line.sku == single.line.sku == "G1-A"
    assert unknown.cost_key == single.cost_key
    assert unknown.line == single.line
    assert unknown.pack_count == single.pack_count == 1


def test_unknown_label_never_raises_in_the_builder_table() -> None:
    assert PACK_SOURCE_LABELS[SOURCE_UNKNOWN] == PACK_UNKNOWN_LABEL == "Chưa rõ hệ số gói"
