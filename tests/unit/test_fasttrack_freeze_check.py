"""``fasttrack/bin/freeze_check.py``: what counts as a window not equal to its days.

GAP-freeze-check-false-zero: on a real 7-day window six profit components came back missing
while their days summed to values, each line printed ``API-NONE``, and the summary still said
``differences=0`` because only ``DIFF`` was counted. Invented figures.
"""

from __future__ import annotations

import importlib.util
import sys
from decimal import Decimal as D
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]


def _mod():
    spec = importlib.util.spec_from_file_location(
        "freeze_check_under_test", REPO / "fasttrack/bin/freeze_check.py"
    )
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    sys.modules["freeze_check_under_test"] = mod
    spec.loader.exec_module(mod)
    return mod


def _statuses(api, days):
    fc = _mod()
    return {k: st for k, _, _, st in fc.compare(api, days) if k in {*api, *days}}


def test_a_missing_window_value_against_a_day_sum_is_a_difference():
    fc = _mod()
    api = {"gmv": 1000, "profit": None, "gross_profit": None, "margin_pct": None}
    days = {
        "gmv": D(1000),
        "profit": D(78564),
        "gross_profit": D(90000),
        "margin_pct": D("12.5"),
    }
    rows = fc.compare(api, days)
    by_key = {k: st for k, _, _, st in rows}
    assert by_key["gmv"] == "OK"
    assert [by_key[k] for k in ("profit", "gross_profit", "margin_pct")] == ["API-NONE"] * 3
    assert sum(fc.is_difference(st) for _, _, _, st in rows) == 3


def test_statuses_by_case():
    assert _statuses({"gmv": 100}, {"gmv": D("100.5")}) == {"gmv": "OK"}
    assert _statuses({"gmv": 100}, {"gmv": D(102)}) == {"gmv": "DIFF"}
    assert _statuses({"margin_pct": 10}, {"margin_pct": D("10.05")}) == {"margin_pct": "OK"}
    assert _statuses({"margin_pct": 10}, {"margin_pct": D("10.2")}) == {"margin_pct": "DIFF"}
    assert _statuses({"cost_ads": None}, {"cost_ads": None}) == {"cost_ads": "OK"}
    # the window prints 0 for a cost with no day value: equal, not a difference
    assert _statuses({"cost_ads": 0}, {"cost_ads": None}) == {"cost_ads": "OK"}
    assert _statuses({"cost_ads": 500}, {"cost_ads": None}) == {"cost_ads": "DAYS-NONE"}
    assert _statuses({"cost_ads": None}, {"cost_ads": D(0)}) == {"cost_ads": "API-NONE"}


def test_which_statuses_count():
    fc = _mod()
    counted = {st: fc.is_difference(st) for st in ("OK", "DIFF", "API-NONE", "DAYS-NONE")}
    assert counted == {"OK": False, "DIFF": True, "API-NONE": True, "DAYS-NONE": True}


def test_the_summary_line_counts_through_is_difference():
    """The run loop must not go back to counting ``DIFF`` alone."""
    source = (REPO / "fasttrack/bin/freeze_check.py").read_text("utf-8")
    assert source.count("bad += is_difference(st)") == 1
    assert 'st == "DIFF"' not in source


def test_the_cost_gate_is_read_from_the_windows_own_profit_block():
    fc = _mod()
    gated = [
        fc.cost_gated(block)
        for block in (
            {"profit": None, "gmv_share_pct": 15.6},
            {"profit": None, "gmv_share_pct": 110.0},
            {"profit": None, "gmv_share_pct": 70.0},
            {"profit": None, "gmv_share_pct": None},
            {"profit": 1000, "gmv_share_pct": 15.6},
            None,
        )
    ]
    assert gated == [True, True, False, False, False, False]


def test_a_gated_window_excuses_net_profit_and_its_margin_only():
    fc = _mod()
    api = dict.fromkeys(
        ("profit", "margin_pct", "gross_profit", "contribution", "margin_gross_pct")
    )
    days = {k: D(10) for k in api}
    by_key = {k: st for k, _, _, st in fc.compare(api, days, gated=True) if k in api}
    assert by_key == {
        "profit": "GATED",
        "margin_pct": "GATED",
        "gross_profit": "API-NONE",
        "contribution": "API-NONE",
        "margin_gross_pct": "API-NONE",
    }
    assert fc.is_difference("GATED") is False
    ungated = {k: st for k, _, _, st in fc.compare(api, days) if k in api}
    assert set(ungated.values()) == {"API-NONE"}
