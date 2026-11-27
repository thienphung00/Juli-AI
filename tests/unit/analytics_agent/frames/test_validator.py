"""PROTOTYPE: the slot validator rejects a sentence with an invented number, a metric outside the
frame, or another window; it accepts one built only from the frame's figures."""

from __future__ import annotations

from juli_backend.services.analytics_agent.frames import numfmt
from juli_backend.services.analytics_agent.frames.validator import SlotRules, check


def _rules() -> SlotRules:
    r = SlotRules(
        metrics={"orders", "profit", "voucher", "aov", "margin", "fee"}, windows={"30 ngày qua"}
    )
    r.hand(numfmt.money(1_188_134), numfmt.pct(30.7), numfmt.count(81), numfmt.money(-36_644.5))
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


def test_voucher_frame_hands_its_figures_and_rejects_others() -> None:
    from datetime import date

    from juli_backend.services.analytics_agent.frames import voucher

    inp = {
        "window": (date(2026, 1, 1), date(2026, 1, 30)),
        "orders": 60,
        "aov": 150_000.0,
        "order_values": [80_000.0, 120_000.0, 150_000.0, 200_000.0, 260_000.0] * 12,
        "margin_rate": 0.3,
        "fee_rate": 0.25,
        "known_share_label": "trên 60 đơn có chi phí, 100 % GMV",
        "voucher": None,
        "engine": {"versions": []},
    }
    opts = voucher.options_for(inp["order_values"])
    fr = voucher.build(
        inp,
        opts,
        (date(2026, 2, 2), date(2026, 2, 8)),
        base_phrase="30 ngày qua",
        plan_phrase="tuần sau",
    )
    assert check(f"Tuần sau, AOV {numfmt.money(150_000)} trên 60 đơn.", fr.rules).ok
    assert not check("Tuần sau voucher thêm 17 đơn.", fr.rules).ok
    assert not check("ROAS tuần sau sẽ tăng.", fr.rules).ok
    rows = {r[0]: r[1] for r in fr.blocks[0].rows}
    assert rows["AOV"] == "150,000 đ"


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
