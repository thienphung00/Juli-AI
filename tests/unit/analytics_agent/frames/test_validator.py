"""The slot validator rejects a sentence with an invented number, a metric outside the
frame, or another window; it accepts one built only from the frame's figures."""

from __future__ import annotations

from juli_backend.services.analytics_agent.frames.validator import SlotRules, check


def _rules() -> SlotRules:
    r = SlotRules(
        metrics={"orders", "profit", "voucher", "aov", "margin", "fee"}, windows={"30 ngày qua"}
    )
    r.hand("1,188,134 đ", "30.7 %", "81", "−36,644 đ")
    return r


def test_accepts_handed_figures() -> None:
    v = check("Voucher làm lợi nhuận giảm 36,644 đ vì 30.7 % đơn đã trên mức tối thiểu.", _rules())
    assert v.ok, v.reasons


def test_rejects_invented_number() -> None:
    v = check("Voucher sẽ thêm 12 đơn và lợi nhuận giảm 36,645 đ.", _rules())
    assert not v.ok
    assert any("12" in r for r in v.reasons)


def test_rejects_number_in_other_format_when_value_differs() -> None:
    v = check("Lợi nhuận mỗi đơn còn 1.188.135 đ.", _rules())
    assert not v.ok


def test_accepts_same_value_in_vietnamese_format() -> None:
    v = check("Lợi nhuận còn 1.188.134 đ trên 81 đơn.", _rules())
    assert v.ok, v.reasons


def test_rejects_metric_outside_frame() -> None:
    v = check("ROAS thấp nên lợi nhuận giảm.", _rules())
    assert not v.ok
    assert any("roas" in r for r in v.reasons)


def test_rejects_other_window() -> None:
    v = check("Trong 7 ngày qua lợi nhuận giảm.", _rules())
    assert not v.ok
    assert any("7 ngày qua" in r for r in v.reasons)


def test_accepts_own_window() -> None:
    v = check("Trong 30 ngày qua có 81 đơn.", _rules())
    assert v.ok, v.reasons


def test_rejects_date_not_in_frame() -> None:
    v = check("Từ 01/12 lợi nhuận giảm.", _rules())
    assert not v.ok


def _ads_rules() -> SlotRules:
    r = SlotRules(metrics={"roas", "profit", "spend"}, windows={"30 ngày qua"})
    r.entity("CDN/01 - Bán chạy", "pos")
    r.entity("CDN/02 - Ít lượt bán", "pos")
    r.entity("[Deal 15.11] Nước Rửa Chén", "neg")
    r.hand("3.94", "3.26", "2.69", "2.47")
    return r


def test_claim_rejects_poor_verdict_on_entity_above_break_even() -> None:
    v = check("CDN/01 Bán chạy đang tốt, nhưng CDN/02 Ít lượt bán đang kém hiệu quả.", _ads_rules())
    assert not v.ok
    assert any("nhận định" in r for r in v.reasons)


def test_claim_accepts_loss_on_entity_below_break_even() -> None:
    v = check("[Deal 15.11] Nước Rửa Chén đang lỗ, CDN/01 Bán chạy có lãi.", _ads_rules())
    assert v.ok, v.reasons


def test_claim_rejects_loss_word_when_nothing_loses() -> None:
    r = SlotRules(metrics={"profit"}, windows=set())
    r.entity("CDN/01 - Bán chạy", "pos")
    assert not check("Quảng cáo đang lỗ.", r).ok


def test_claim_rejects_profit_up_when_every_delta_is_negative() -> None:
    r = SlotRules(metrics={"profit", "voucher", "ctor"}, windows=set(), profit_direction="neg")
    assert not check("Voucher giúp tăng lợi nhuận.", r).ok
    assert not check("Voucher để tăng chuyển đổi.", r).ok


def test_claim_rejects_change_between_unpaired_figures() -> None:
    r = _ads_rules()
    r.hand("4.52", "3.51")
    assert not check("ROAS giảm từ 4.52 xuống 3.51.", r).ok


def test_spend_word_is_not_a_fee() -> None:
    r = SlotRules(metrics={"spend", "profit"}, windows=set())
    r.hand("25,148 đ")
    assert check("Chi phí 25,148 đ.", r).ok


# ------------------------------------------------------------------ the 5 fair.html misses (#128)


def _campaign_rules() -> SlotRules:
    r = SlotRules(metrics={"roas", "profit", "spend", "gmv"})
    r.window("16/11–22/11")
    r.entity("NHOM/01 - Bán chạy", "pos", campaign=True)
    r.entity("NHOM/02 - Ít lượt bán", "pos", campaign=True)
    r.figure("4,27", "roas")
    r.figure("4,39", "roas")
    r.figure("3,43", "break_even")
    r.figure("2,39", "break_even")
    r.figure("0đ", "gmv")
    r.figure("18.443đ", "spend")
    return r


def test_break_even_presented_as_a_result_is_rejected() -> None:
    v = check(
        "NHOM/02 - Ít lượt bán đạt 2.39, thấp hơn NHOM/01 - Bán chạy với 3.43.", _campaign_rules()
    )
    assert not v.ok and any("trình bày như kết quả" in x for x in v.reasons)
    assert check("NHOM/01 - Bán chạy có ROAS 4.27, trên hoà vốn 3.43.", _campaign_rules()).ok


def test_a_break_even_named_roas_is_rejected() -> None:
    v = check("NHOM/01 - Bán chạy có ROAS 3.43.", _campaign_rules())
    assert not v.ok and any("không phải roas" in x for x in v.reasons)


def test_doanh_thu_is_not_gmv() -> None:
    v = check("NHOM/02 - Ít lượt bán chi 18,443 đ nhưng doanh thu 0 đ.", _campaign_rules())
    assert not v.ok and any("net_revenue" in x for x in v.reasons)
    assert check("NHOM/02 - Ít lượt bán chi 18,443 đ nhưng GMV 0 đ.", _campaign_rules()).ok


def test_a_positive_claim_when_every_delta_loses_is_rejected() -> None:
    r = SlotRules(metrics={"voucher", "gmv", "aov"}, profit_direction="neg")
    r.hand("75%")
    assert not check("Mã giảm theo đơn tối thiểu chiếm 75 % GMV, kéo giá trị đơn lên.", r).ok


def test_another_period_range_is_rejected() -> None:
    r = SlotRules(metrics={"orders"})
    r.window("16/11–19/11")
    r.hand("46")
    v = check("Giai đoạn 09–12/11 có 46 đơn.", r)
    assert not v.ok and any("khoảng ngày" in x for x in v.reasons)
    assert check("Kỳ 16/11–19/11 có 46 đơn.", r).ok


def test_a_campaign_called_a_product_and_internal_keys_are_rejected() -> None:
    r = _campaign_rules()
    assert not check("Sản phẩm NHOM/02 - Ít lượt bán đang chi 18.443đ.", r).ok
    assert not check("Chiến dịch NHOM/02 kỳ_này chi 18.443đ.", r).ok
    assert not check("Lever của NHOM/02 là tạm dừng.", r).ok


# ------------------------------------------------------------------ #137 (12)


def _week_rules() -> SlotRules:
    """23/11-28/11 vs 16/11-21/11, sale day 25/11, a handed under-budget day 28/11."""
    r = SlotRules(metrics={"gmv", "orders", "spend", "profit"})
    r.window("23/11–28/11 so với 16/11–21/11")
    r.sale("Ngày sale: 25/11")
    r.hand("6,183,840 đ", "2,258,280 đ", "28/11")
    return r


def test_rejects_a_single_date_outside_the_frame_window() -> None:
    v = check("GMV tăng mạnh từ ngày 12/11.", _week_rules())
    assert not v.ok
    v = check("Ngày sale 15.11 kéo GMV lên.", _week_rules())  # a date written with a dot
    assert not v.ok and any("15/11" in r for r in v.reasons)


def test_accepts_a_handed_date_inside_the_window() -> None:
    v = check("Ngày 28/11 GMV vẫn có đơn.", _week_rules())
    assert v.ok, v.reasons


def test_rejects_a_sale_day_given_to_the_wrong_window() -> None:
    v = check("Kỳ trước có ngày sale 15/11 nên không dùng làm nền.", _week_rules())
    assert not v.ok
    v = check("Kỳ trước có ngày sale 25/11.", _week_rules())  # 25/11 is in this window
    assert not v.ok and any("kỳ trước" in r for r in v.reasons)
    v = check("Kỳ này có ngày sale 25/11.", _week_rules())
    assert v.ok, v.reasons


def test_rejects_tuan_truoc_tuan_nay_mislabels() -> None:
    v = check("Tuần trước 23/11–28/11 GMV đạt 6,183,840 đ.", _week_rules())
    assert not v.ok and any("nhãn kỳ" in r for r in v.reasons)
    v = check("Tuần này 16/11–21/11 GMV đạt 2,258,280 đ.", _week_rules())
    assert not v.ok and any("nhãn kỳ" in r for r in v.reasons)


def test_rejects_a_claim_with_no_handed_figure_behind_it() -> None:
    r = _week_rules()
    v = check("Chiến dịch chưa tiêu hết ngân sách.", r)
    assert not v.ok and any("không có số liệu" in x for x in v.reasons)
    r.evidence.add("under_budget")
    assert check("Chiến dịch chưa tiêu hết ngân sách.", r).ok
    no_sale = SlotRules(metrics={"gmv"})
    no_sale.window("02/11–08/11")
    assert not check("GMV tăng nhờ ngày sale.", no_sale).ok
