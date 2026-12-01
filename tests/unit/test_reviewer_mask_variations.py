"""batch-1201: the reviewer mask on product variations and on its own wording.

The product page lists a listing's variations as ``{"variation_id", "name", "seller_sku"}``;
a variation name and an 11-digit variation id reached a masked pin unmasked, and a brand word
derived from the catalog rewrote Juli's own metric label. Synthetic values only.
"""

from __future__ import annotations

import json
import uuid

from juli_backend.services.reviewer import brands
from juli_backend.services.reviewer.config import shop_alias_id
from juli_backend.services.reviewer.masking import MaskDictionary, mask_payload

VARIATION_1, VARIATION_2, VARIATION_3 = "79000000101", "79000000102", "79000000103"
NAME_1 = "Xanh Zuvia 900ml"
NAME_2 = "Hồng Zuvia 450ml"
NAME_3 = "Trắng"
BASE_SKU = "ZVBASE-900"


def _dictionary() -> MaskDictionary:
    shop_id = uuid.uuid4()
    return MaskDictionary(shop_id=shop_id, alias_id=shop_alias_id(shop_id), shop_name="Cửa Hàng")


def _product_page() -> dict:
    return {
        "header": {
            "variations": [
                # no seller SKU: nothing else marks this row as an entity record
                {"variation_id": VARIATION_1, "name": NAME_1, "seller_sku": None},
                {"variation_id": VARIATION_2, "name": NAME_2, "seller_sku": "ZV450"},
                {"variation_id": VARIATION_3, "name": NAME_3, "seller_sku": None},
            ]
        },
        "price_margin": [
            {"sku": "ZV900", "variation_id": VARIATION_1, "base_sku": BASE_SKU, "units": 3}
        ],
        "note": "Trắng tay vì chưa có số",
    }


def test_variation_names_and_ids_never_reach_a_masked_pin():
    masked = mask_payload(_product_page(), _dictionary())
    text = json.dumps(masked, ensure_ascii=False)
    for secret in (VARIATION_1, VARIATION_2, VARIATION_3, NAME_1, NAME_2, BASE_SKU, "Zuvia"):
        assert secret not in text, (secret, text)
    names = [v["name"] for v in masked["header"]["variations"]]
    assert all(name.startswith("Phân loại ") for name in names), names


def test_a_variation_reads_one_alias_in_every_block_and_numbers_stay():
    masked = mask_payload(_product_page(), _dictionary())
    listed = masked["header"]["variations"][0]["variation_id"]
    assert masked["price_margin"][0]["variation_id"] == listed
    assert masked["price_margin"][0]["units"] == 3


def test_a_plain_variation_name_does_not_rewrite_ordinary_words():
    masked = mask_payload(_product_page(), _dictionary())
    assert masked["note"] == "Trắng tay vì chưa có số"


def test_masking_a_masked_page_again_changes_nothing():
    dictionary = _dictionary()
    once = mask_payload(_product_page(), dictionary)
    assert mask_payload(once, dictionary) == once


def test_a_variation_row_outside_the_variations_list_is_masked_by_its_keys():
    payload = {
        "rows": [{"variation_id": VARIATION_1, "name": NAME_1}],
        "picked": {"model_id": VARIATION_2, "model_name": NAME_2},
        "variation_ids": [VARIATION_3],
    }
    text = json.dumps(mask_payload(payload, _dictionary()), ensure_ascii=False)
    for secret in (VARIATION_1, VARIATION_2, VARIATION_3, NAME_1, NAME_2):
        assert secret not in text, (secret, text)


def test_a_short_variation_id_never_rewrites_other_values():
    payload = {"variations": [{"variation_id": "0", "name": NAME_1}], "rank": "0"}
    assert mask_payload(payload, _dictionary())["rank"] == "0"


def test_juli_metric_words_are_never_derived_as_a_brand():
    titles = ("Lợi Khuẩn Zuvia hộp 30 gói", "Lợi Khuẩn Zuvia hộp 60 gói")
    derived = brands.derive_from_titles(titles)
    assert "Zuvia" in derived
    assert "Lợi" not in derived
    label_words = (
        "Lợi Nhuận Doanh Thu Chi Phí Đơn Vốn Biên Gộp Đóng Góp Ròng Quảng Cáo Tiếp Thị "
        "Liên Kết Lượt Xem Nhấp Chuyển Đổi Tỷ Lệ Khách Phân Loại"
    )
    assert brands.derive_from_titles((f"{label_words} A", f"{label_words} B")) == ()
