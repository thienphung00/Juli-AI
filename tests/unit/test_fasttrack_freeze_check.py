"""``fasttrack/bin/freeze_check.py``: what counts as a window not equal to its days.

GAP-freeze-check-false-zero: on a real 7-day window six profit components came back missing
while their days summed to values, each line printed ``API-NONE``, and the summary still said
``differences=0`` because only ``DIFF`` was counted. Invented figures.
"""

from __future__ import annotations

import asyncio
import importlib.util
import sys
from decimal import Decimal as D
from pathlib import Path

import pytest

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


GATE = {"profit": None, "gmv_share_pct": 15.6, "ads_charged": 0, "orders": 4}


@pytest.mark.parametrize(
    ("block", "expected"),
    [
        (GATE, True),  # share under 70
        ({**GATE, "gmv_share_pct": 110.0, "ads_charged": 5000}, True),  # share over 100
        ({**GATE, "gmv_share_pct": 0.0}, True),  # shop GMV shown, nothing covered
        ({**GATE, "gmv_share_pct": 70.0}, False),  # in bounds, lower edge
        ({**GATE, "gmv_share_pct": 100.0}, False),  # in bounds, upper edge
        ({**GATE, "gmv_share_pct": None}, False),  # no share: the missing value counts
        ({**GATE, "profit": 1000}, False),  # profit present
        ({**GATE, "ads_charged": None}, False),  # withheld for missing ads data
        ({**GATE, "ads_charged": None, "gmv_share_pct": 110.0}, False),
        ({**GATE, "orders": 0, "gmv_share_pct": 0.0}, False),  # no known-cost order: native None
        ({"profit": None}, False),  # block without ads or share
        ({}, False),
        (None, False),
    ],
)
def test_the_cost_gate_is_read_from_the_windows_own_profit_block(block, expected):
    assert _mod().cost_gated(block) is expected


class _Savepoint:
    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False


class _Session:
    def begin_nested(self):
        return _Savepoint()


def test_a_gate_read_that_works_excuses_and_says_so():
    fc = _mod()

    async def overview():
        return {"shop_profit": GATE}

    got = asyncio.run(fc.read_cost_gate(_Session(), overview))
    assert got == (True, ", profit withheld by the cost-coverage gate")
    ok = {"shop_profit": {**GATE, "profit": 5}}

    async def overview_ok():
        return ok

    assert asyncio.run(fc.read_cost_gate(_Session(), overview_ok)) == (False, "")


def test_a_gate_read_that_raises_excuses_nothing_and_is_noted():
    fc = _mod()

    async def overview():
        raise RuntimeError("boom")

    got = asyncio.run(fc.read_cost_gate(_Session(), overview))
    assert got == (False, ", cost gate not read (RuntimeError)")


def test_a_failing_savepoint_also_excuses_nothing():
    fc = _mod()

    class Broken:
        def begin_nested(self):
            raise ValueError("no savepoint")

    async def overview():
        return {"shop_profit": GATE}

    got = asyncio.run(fc.read_cost_gate(Broken(), overview))
    assert got == (False, ", cost gate not read (ValueError)")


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
