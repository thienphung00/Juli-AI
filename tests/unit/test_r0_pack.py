"""R0.B12 (batch 1215, D473 Q5): the order-line pack count behind gross-profit COGS, read at
read time. An empty variation name takes the pack from the catalogue names carrying the line's
SKU; a bare "xN" is a pack of N; a dimension ("30x40") is not a pack. Synthetic names only."""

from __future__ import annotations

from datetime import datetime
from decimal import Decimal

import pytest

from juli_backend.services.shopee_analytics.catalog import RawItem, build_catalog
from juli_backend.services.shopee_analytics.engine import RawLine, to_shop_lines
from juli_backend.services.shopee_profit.pack import (
    SOURCE_NAME,
    SOURCE_SINGLE,
    line_pack_count,
    pack_count_from_name,
    pack_count_of_line_name,
)

D = Decimal


@pytest.mark.parametrize(
    ("name", "pack"),
    [("x3", 3), ("Hộp X2", 2), ("Màu đỏ ×4", 4), ("bộ x 2", 2), ("Loại A - x12", 12)],
)
def test_bare_xn_is_pack_n(name, pack):
    assert pack_count_of_line_name(name) == pack
    assert line_pack_count(name) == pack


@pytest.mark.parametrize("name", ["30x40", "30 x 40cm", "x1", "x3.5", "Size Mx2", "", None])
def test_dimension_not_pack(name):
    assert pack_count_of_line_name(name) is None
    assert line_pack_count(name) is None


@pytest.mark.parametrize("name", ["Combo 3 hộp", "Set 2", "Combo 2 30cm x5m", "Bộ 4 cái"])
def test_combo_set_unchanged(name):
    # the combo / set reading is the existing one, unchanged; "xN" never overrides it
    assert pack_count_of_line_name(name) == pack_count_from_name(name)


def test_empty_variation_name_filled_from_sku():
    assert line_pack_count("", ["Combo 3 hộp"]) == 3
    assert line_pack_count(None, ["x2", "Hộp x2"]) == 2
    # names that disagree, or carry no count, give no pack (the line stays pack 1)
    assert line_pack_count("", ["Combo 3 hộp", "Combo 2 hộp"]) is None
    assert line_pack_count("", ["Màu đỏ"]) is None
    # a stored name always wins over the catalogue
    assert line_pack_count("Combo 2", ["Combo 3 hộp"]) == 2


def _raw(n: int, **over) -> RawLine:
    base = dict(
        order_ref=f"{n:032x}",
        line_no=0,
        ordered_at=datetime(2026, 10, 3, 10),
        paid_at=datetime(2026, 10, 3, 10),
        status="delivered",
        item_id="11",
        sku="G1",
        variation_sku="G1-A",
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


def test_profit_line_with_empty_variation_name_takes_the_pack_from_its_sku():
    # two catalogue variations carry the line's SKU, so the line matches neither by id; both
    # names say pack 3, so the profit line is a pack of 3 (read time: the stored line is unchanged)
    catalog = build_catalog(
        [
            RawItem("11", "", "Găng", None, "G1", "ok"),
            RawItem("11", "111", None, "Combo 3 hộp", "G1-A", "ok"),
            RawItem("11", "112", None, "Hộp x3", "G1-A", "ok"),
        ]
    )
    raw = _raw(1, variation_name="")
    (line,) = to_shop_lines([raw], catalog)
    assert (line.pack_count, line.pack_source) == (3, SOURCE_NAME)
    assert line.line.sku == "G1-A×3"
    assert raw.variation_name == ""


def test_profit_line_with_a_bare_xn_name_is_that_pack():
    catalog = build_catalog([RawItem("11", "", "Găng", None, "G1", "ok")])
    (line,) = to_shop_lines([_raw(1, variation_sku=None, variation_name="Hộp x2")], catalog)
    assert (line.pack_count, line.pack_source) == (2, SOURCE_NAME)


def test_profit_line_with_no_count_anywhere_stays_single():
    catalog = build_catalog(
        [
            RawItem("11", "", "Găng", None, "G1", "ok"),
            RawItem("11", "111", None, "Màu đỏ", "G1-A", "ok"),
            RawItem("11", "112", None, "Màu xanh", "G1-A", "ok"),
        ]
    )
    (line,) = to_shop_lines([_raw(1, variation_name=None)], catalog)
    assert (line.pack_count, line.pack_source) == (1, SOURCE_SINGLE)
