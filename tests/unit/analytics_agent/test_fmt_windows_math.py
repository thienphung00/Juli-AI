"""E7 (formats + direction) and the pure math / window pieces of E3."""

from __future__ import annotations

from datetime import date

import pytest

from juli_backend.services.analytics_agent import fmt, mathx, windows


def test_chat_number_formats() -> None:
    """Owner #126/#127: comma thousands, period decimals, spaced units, ROAS 2 decimals."""
    assert fmt.value("gmv", 1188134) == "1,188,134 đ"
    assert fmt.value("gmv", 8728160) == "8,728,160 đ"
    assert fmt.value("gmv", -77488) == "\u221277,488 đ"
    assert fmt.value("margin", 0.109) == "10.9 %"
    assert fmt.value("margin", 0.428) == "42.8 %"
    assert fmt.value("ctr", 0.0307) == "3.07 %"
    assert fmt.value("roas", 3.994) == "3.99"
    assert fmt.value("roas", 4) == "4.00"
    assert fmt.value("orders", 1285) == "1,285"
    assert fmt.value("gmv", None) == "—"  # #110 rule 7: one missing number is a dash
    assert fmt.value("roas", None) == "—" and fmt.value("margin", None) == "—"
    assert fmt.integer(0) == "0" and fmt.integer(999) == "999" and fmt.integer(1000) == "1,000"
    assert fmt.decimal(1234.5, 1) == "1,234.5"
    assert fmt.decimal(-0.04, 1) == "0.0"  # a negative that rounds to zero has no minus


def test_delta_direction_up_down_flat() -> None:
    assert fmt.delta("gmv", 120, 100)["dir"] == "up"
    assert fmt.delta("gmv", 80, 100)["dir"] == "down"
    assert fmt.delta("gmv", 100, 100)["dir"] == "flat"
    assert fmt.delta("gmv", 100, 0)["dir"] == "flat"
    assert fmt.delta("gmv", 120, 100)["text_vi"] == "▲ 20.0 %"
    assert fmt.delta("gmv", 80, 100)["text_vi"] == "▼ 20.0 %"


def test_window_last_7d() -> None:
    w = windows.build_windows("last_7d_vs_prev_7d", date(2026, 11, 18))
    assert w.cur == (date(2026, 11, 12), date(2026, 11, 18))
    assert w.prev == (date(2026, 11, 5), date(2026, 11, 11))
    assert w.label() == "12/11–18/11 so với 05/11–11/11"


def test_window_mtd_clamps_and_flags_double_day() -> None:
    w = windows.build_windows("mtd_vs_same_days_last_month", date(2026, 3, 31))
    assert w.prev == (date(2026, 2, 1), date(2026, 2, 28))
    assert w.context == (date(2026, 2, 1), date(2026, 2, 28))
    w2 = windows.build_windows("last_7d_vs_prev_7d", date(2026, 11, 12))
    assert any(f.startswith("contains_campaign_day") and "11/11" in f for f in w2.flags)


def test_window_yesterday_same_weekday_and_unknown_default() -> None:
    w = windows.build_windows("yesterday_vs_same_weekday", date(2026, 11, 18))
    assert w.same_weekday[0] == date(2026, 11, 11) and len(w.same_weekday) == 4
    d = windows.build_windows("nonsense", date(2026, 11, 18))
    assert d.preset == "last_30d_vs_prev_30d" and "window_defaulted" in d.flags


def test_lmdi_adds_up_exactly() -> None:
    eff = mathx.lmdi(100.0, 150.0, {"a": (10, 12), "b": (10, 12.5)})
    assert sum(eff.values()) == pytest.approx(50.0)
    assert mathx.lmdi(0, 10, {"a": (1, 2)}) == {}


def test_rate_mix_adds_up_to_rate_change() -> None:
    s0 = {"x": (10.0, 100.0), "y": (30.0, 100.0)}
    s1 = {"x": (6.0, 100.0), "y": (40.0, 200.0)}
    rm = mathx.rate_mix(s0, s1)
    r0 = 40 / 200
    r1 = 46 / 300
    assert sum(v["rate"] + v["mix"] for v in rm.values()) == pytest.approx(r1 - r0)


def test_change_point_finds_the_step() -> None:
    series = [(date(2026, 11, d), 10.0 if d < 8 else 2.0) for d in range(1, 15)]
    assert mathx.change_point(series) == date(2026, 11, 8)


def test_robust_z_and_poisson() -> None:
    hist = [10.0, 11.0, 9.0, 10.0, 10.5, 9.5]
    z = mathx.robust_z(30.0, hist)
    assert z is not None and z >= 3
    assert mathx.poisson_significant(now=50, expected=100) is True
    assert mathx.poisson_significant(now=98, expected=100) is False


def test_ratio_metrics_change_in_percentage_points_never_percent() -> None:
    d = fmt.delta("margin", -0.458, 0.218)  # sign change: 21,8 % -> -45,8 %
    assert d == {"dir": "down", "text_vi": "▼ 67.6 điểm %"}
    assert fmt.delta("margin", 0.30, 0.20) == {"dir": "up", "text_vi": "▲ 10.0 điểm %"}
    assert fmt.delta("ctr", 0.0307, 0.0507)["text_vi"] == "▼ 2.00 điểm %"
    assert fmt.delta("ctor", 0.05, 0.05)["dir"] == "flat"
    assert "%" not in fmt.delta("cost_ratio", 0.2, 0.1)["text_vi"].replace("điểm %", "")


def test_amounts_and_counts_keep_percent_but_never_on_a_base_at_or_below_zero() -> None:
    assert fmt.delta("gmv", 150, 100)["text_vi"] == "▲ 50.0 %"
    neg = fmt.delta("profit", 30_000, -45_800)  # base < 0: the amount, not a %
    assert neg == {"dir": "up", "text_vi": "▲ 75,800 đ"}
    assert fmt.delta("profit", -50_000, -20_000) == {"dir": "down", "text_vi": "▼ 30,000 đ"}
    assert fmt.delta("orders", 3, 0) == {"dir": "flat", "text_vi": "–"}  # base 0: no change shown
    assert fmt.delta("orders", 5, -2)["text_vi"] == "▲ 7"


def test_no_chat_formatter_output_glues_a_unit_or_uses_a_hyphen_minus() -> None:
    import re

    outs: list[str] = []
    for v in (1188134.0, -77488.0, 0.109, -0.0307, 3.994, 12.0):
        for m in ("gmv", "margin", "ctr", "roas", "orders", "cost_ratio", "profit"):
            outs.append(fmt.value(m, v))
            outs.append(fmt.delta(m, v, v / 2)["text_vi"])
            outs.append(fmt.delta(m, v, v * 2)["text_vi"])
    for out in outs:
        assert not re.search(r"\d[%đ]", out), out
        assert not re.search(r"-\d", out), out
