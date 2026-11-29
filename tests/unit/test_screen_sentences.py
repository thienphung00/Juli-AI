"""Owner #126/#127: the backend sentences a demo / ops screen shows are built in the screen
number format at their source; the helpers behind Excel, the Connector and the cover image
keep the old Vietnamese format."""

from __future__ import annotations

from decimal import Decimal

from juli_backend.services.content_cards import copy as cc
from juli_backend.services.demo_decisions import card_view
from juli_backend.services.lever_flows import measurement, promotion
from juli_backend.services.optimize_product import cards as op_cards
from juli_backend.services.optimize_product import decision_cards, promotions, rescore
from juli_backend.services.scoring import signals
from juli_backend.services.shop_inputs import importer
from juli_backend.services.shopee_builder import banner
from juli_backend.services.shopee_builder.engine import vn
from juli_backend.services.shopee_recommendations import (
    bundle_tiers,
    combo,
    listing,
    manual,
    sheet,
    versions,
    voucher_notes,
)

# ----------------------------------------------------------------------------- screen side


def test_shop_inputs_aov_warning_and_money_text() -> None:
    assert importer._money_text(15000) == "15,000 đ"
    assert importer._money_text(None) == "(chưa có)"
    assert importer._margin_text(Decimal(100), Decimal(70)) == "30.0 %"


def test_option_card_money() -> None:
    assert vn.vnd(44900) == "44,900 đ"
    assert vn.vnd(-5000) == "−5,000 đ"
    assert vn.count(1234) == "1,234"


def test_optimize_product_card_sentences() -> None:
    assert op_cards._vnd(Decimal(1188134)) == "1,188,134 ₫"
    assert promotions._money(Decimal(259000)) == "259,000 ₫"
    assert (
        rescore._impact_sentence(1234567.0)
        == "Có thể lấy lại khoảng 1,234,567 ₫ GMV mỗi ngày (ước tính)"
    )
    assert decision_cards._rate_text("aov", 123456) == "123,456 ₫"
    assert decision_cards._rate_text("ctr", 0.0507) == "5.07 %"
    assert decision_cards._vnd_text(1234567) == "1,235,000 ₫"


def test_lever_flow_and_card_view_figures() -> None:
    assert promotion.money_vi(Decimal(259000)) == "259,000 ₫"
    assert promotion.short_money_vi(Decimal(2100000)) == "2.1 tr"
    assert measurement.format_value(0.109, "ratio") == "10.9 %"
    assert measurement.format_value(1234, "count") == "1,234"
    assert (
        measurement.format_range(Decimal("0.0123"), Decimal("0.0456"), "ratio") == "1.23 – 4.56 %"
    )
    assert card_view._fmt(1188134.0, "vnd") == "1,188,134 ₫"
    assert card_view._fmt(0.109, "ratio") == "10.9 %"


def test_content_card_and_score_figures() -> None:
    assert cc.pct(0.019) == "1.9 %"
    assert cc.vnd(1188134) == "1,188,134 ₫"
    assert cc.compact(1_250_000) == "1.2 tr"
    assert signals._vnd(1234567) == "1,234,567 ₫"
    assert signals._pct(12.34) == "12.3 %"


def test_recommendation_card_sentences() -> None:
    assert combo._vn_money(15000) == "15,000 đ"
    assert versions._fmt(15000, "vnd") == "15,000 ₫"
    assert versions._fmt(12.5, "pct") == "12.5 %"
    assert voucher_notes._n(2.5) == "2.5"


# ---------------------------------------------------------------- Excel / Connector / cover side


def test_connector_cover_and_sheet_helpers_keep_the_old_format() -> None:
    assert listing.vnd(44900) == "44.900đ"
    assert manual._vnd("15000") == "15.000đ"
    assert sheet._vnd(15000) == "15.000đ"
    assert banner.vnd(12345) == "12.345đ"
    tier = bundle_tiers.Tier(qty=2, value=Decimal(90000))
    assert bundle_tiers.tier_text("fixed_price", tier) == "Mua 2 sản phẩm chỉ với giá 90.000đ"
