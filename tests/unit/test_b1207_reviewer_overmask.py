"""b1207: the reviewer brand scrub must not mask ordinary Vietnamese words.

A brand is masked where the same term appears (case-insensitive, whole word, same
diacritics; an unaccented spelling of an accented brand is still the brand). A word that
differs from the term only by a diacritic and is itself a Vietnamese syllable is a common
word and stays visible. Synthetic names only.
"""

from __future__ import annotations

import json
import unicodedata
import uuid

import pytest

from juli_backend.services.reviewer import brands
from juli_backend.services.reviewer.config import shop_alias_id
from juli_backend.services.reviewer.masking import BRAND_REPLACEMENT, MaskDictionary, mask_payload

TITLES = ("Lam Studio áo thun trơn", "Lam Studio quần jean ống rộng", "Áo khoác Lam Studio")


def _dictionary(catalog_brands: tuple[str, ...] = ("Lam", "Studio")) -> MaskDictionary:
    shop_id = uuid.uuid4()
    return MaskDictionary(
        shop_id=shop_id,
        alias_id=shop_alias_id(shop_id),
        shop_name="Cửa hàng Gốm Thử",
        catalog_brands=catalog_brands,
    )


def test_titles_derive_the_synthetic_brand():
    assert "Lam" in brands.derive_from_titles(TITLES)


@pytest.mark.parametrize(
    "text",
    ["Làm việc nhanh", "Lắm lời", "Lạm phát", "Thích làm đẹp", "LÀM", "Lảm nhảm"],
)
def test_ordinary_words_differing_only_by_diacritics_stay_visible(text):
    assert mask_payload({"text": text}, _dictionary())["text"] == text


def test_accented_brand_still_masks_its_own_and_unaccented_spellings():
    dictionary = _dictionary(("Dương",))
    for spelling in ("Dương", "DƯƠNG", "dương", "duong", "DUONG"):
        out = mask_payload({"text": f"Mua {spelling} nhé"}, dictionary)["text"]
        assert out == f"Mua {BRAND_REPLACEMENT} nhé", spelling
    assert mask_payload({"text": "Chú dượng"}, dictionary)["text"] == "Chú dượng"


def test_unaccented_brand_masks_its_own_spelling_in_any_case():
    for spelling in ("Lam", "lam", "LAM"):
        out = mask_payload({"text": f"Mua {spelling} nhé"}, _dictionary())["text"]
        assert out == f"Mua {BRAND_REPLACEMENT} nhé", spelling


@pytest.mark.parametrize("text", ["Lamø đẹp", "Lamsung", "Lamé", "xLam", "Lam2"])
def test_a_brand_inside_a_longer_word_does_not_mask_the_longer_word(text):
    assert mask_payload({"text": text}, _dictionary())["text"] == text


def test_a_brand_next_to_punctuation_is_masked():
    out = mask_payload({"text": "(Lam), Lam-Studio."}, _dictionary())["text"]
    assert "Lam" not in out and "Studio" not in out


def test_odd_accent_variant_of_a_brand_is_still_masked():
    out = mask_payload({"text": "Lumióra vừa tăng"}, _dictionary(("Lumiora",)))["text"]
    assert out == f"{BRAND_REPLACEMENT} vừa tăng"


def test_real_brand_is_masked_in_titles_variations_chat_and_card_text():
    payload = {
        "title": "Áo thun Lam Studio",
        "variations": [{"name": "Lam đen size M"}, {"name": "làm sạch"}],
        "events": [{"type": "assistant.text", "text": "Lam đang giảm CTR, làm gì tiếp?"}],
        "reason": "Tiêu đề Lam chưa có từ khóa",
        "recommendation": {"draft": "<p>Mua lam chính hãng</p>"},
    }
    out = mask_payload(payload, _dictionary())
    flat = json.dumps(out, ensure_ascii=False)
    assert "Lam " not in flat and " Lam" not in flat and "lam chính" not in flat
    assert "Studio" not in flat
    assert "làm gì tiếp" in out["events"][0]["text"]
    assert out["recommendation"]["draft"] == f"<p>Mua {BRAND_REPLACEMENT} chính hãng</p>"


def _scrub(term: str, text: str) -> str:
    return brands.scrub(text, brands.compile_terms([term]), "X")


@pytest.mark.parametrize(
    "text",
    ["Ánh Duong", "ANH Dương", "anh dương", "Anh Dượng", "Ánh Dưỡng", "Ánh Dương"],
)
def test_multi_word_brand_masks_every_accent_variant_ánh_dương(text):
    assert _scrub("Ánh Dương", f"mua {text} nhé") == "mua X nhé"


@pytest.mark.parametrize(
    ("term", "text"),
    [("Kim Long", "Kim Lòng"), ("Kim Long", "Kím Long"), ("Hoa Sen", "Hoa Sên")],
)
def test_multi_word_brand_masks_accent_variants(term, text):
    assert _scrub(term, f"mua {text} nhé") == "mua X nhé"


def test_single_word_syllable_brand_keeps_its_accent_variants_visible():
    assert _scrub("Lam", "làm Lam") == "làm X"


@pytest.mark.parametrize(
    ("term", "text"),
    [
        ("Lumióra", unicodedata.normalize("NFD", "Lumióra")),
        ("Ánh Dương", unicodedata.normalize("NFD", "Ánh Dương")),
        (unicodedata.normalize("NFD", "Ánh Dương"), "Ánh Dương"),
        (unicodedata.normalize("NFD", "Lumióra"), "Lumióra"),
        (unicodedata.normalize("NFD", "Lumióra"), unicodedata.normalize("NFD", "Lumióra")),
    ],
)
def test_nfc_and_nfd_spellings_match_each_other(term, text):
    assert _scrub(term, f"mua {text} nhé") == "mua X nhé"
