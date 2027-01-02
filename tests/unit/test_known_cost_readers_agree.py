"""D747 under S1's final rules (2027-01-02): every reader of the known-cost gate gives the same
verdict for the same figures, checked against a rule written out here independently.

The readers: ``profit_reliability`` (the rule), ``gold_window.gold_reliability`` (a stored
window), ``default_period._passes`` (the default-period picker), ``gold_window.day_profit_shown``
(one stored day on screen) and ``collect._stored_day_profit`` (the export's day column). The live
window (``profit_is_reliable``) is pinned in ``test_known_cost_two_ratio_gate.py``.

The rule: no shop GMV (or GMV <= 0) withholds; cost coverage = known-cost / shop GMV; with
checkable days and a completeness base, coverage >= 70 and kept / base >= 95 (no ceiling);
with 0 checkable days, the shipped 70-100 band."""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from types import SimpleNamespace

import pytest

from juli_backend.domains.exports.services import collect
from juli_backend.services.metrics.window_sum import sum_days
from juli_backend.services.shopee_analytics.default_period import _passes
from juli_backend.services.shopee_analytics.gold_window import day_profit_shown, gold_reliability
from juli_backend.services.shopee_profit.shop_profit import profit_reliability
from tests.unit.test_c1_in_transit_ads import ZERO, _pair

D = Decimal
DAY = date(2026, 11, 4)
PROFIT = D(70_000)


def _oracle(known, gmv, kept, base, days) -> bool:
    if gmv is None or gmv <= 0:
        return False
    coverage = known * 100 / gmv
    if days > 0 and base > 0:
        return coverage >= 70 and kept * 100 / base >= 95
    return 70 <= coverage <= 100


#: (case, known-cost net, shop GMV, kept net, completeness base, checkable days)
CASES = [
    ("no shop GMV", D(80_000), None, D(80_000), D(80_000), 1),
    ("coverage 69.9 on a checkable day", D(699_000), D(1_000_000), D(1_000), D(1_000), 1),
    ("coverage 70 on a checkable day", D(700_000), D(1_000_000), D(1_000), D(1_000), 1),
    ("completeness 94.9", D(800_000), D(1_000_000), D(949), D(1_000), 1),
    ("completeness 95", D(800_000), D(1_000_000), D(950), D(1_000), 1),
    ("coverage 113 on a checkable day: no ceiling", D(1_130_000), D(1_000_000), D(1), D(1), 1),
    ("0 checkable days, coverage 72: the band", D(720_000), D(1_000_000), ZERO, ZERO, 0),
    ("0 checkable days, coverage 69: the band", D(690_000), D(1_000_000), ZERO, ZERO, 0),
    ("0 checkable days, coverage 113: the band", D(1_130_000), D(1_000_000), ZERO, ZERO, 0),
]


def _day(known, gmv, kept, base, days):
    return {
        "gmv": gmv,
        "orders": D(1),
        "profit": PROFIT,
        "net_revenue_known": known,
        "known_cost_gmv": known,
        "delivered_line_net": known,
        "completeness_kept_net": kept,
        "completeness_base": base,
        "completeness_days": D(days),
    }


def _view(day):
    stored = SimpleNamespace(
        day_components={DAY: day}, components=sum_days([day]), profit_withheld=False
    )
    return SimpleNamespace(
        pairs=[_pair("o1", 100_000, 4, 25_000)],  # delivered: no in-transit order that day
        rows_missing=False,
        stored_days_only=False,
        ads=SimpleNamespace(known_spend=ZERO),
        data=SimpleNamespace(stored=stored, rows_policy="stored"),
    )


@pytest.mark.parametrize(
    ("known", "gmv", "kept", "base", "days"), [c[1:] for c in CASES], ids=[c[0] for c in CASES]
)
def test_every_reader_gives_the_rules_verdict(known, gmv, kept, base, days):
    expected = _oracle(known, gmv, kept, base, days)
    day = _day(known, gmv, kept, base, days)
    view = _view(day)
    verdicts = {
        "profit_reliability": profit_reliability(
            known, gmv, kept_net=kept, base=base, checkable_days=days
        ).passes,
        "gold_reliability": gold_reliability(sum_days([day]), gmv).passes,
        "default_period": _passes(known, gmv, [known, kept, base, D(days)]),
        "day_profit_shown": day_profit_shown(view, DAY) == PROFIT,
        "export_day_column": collect._stored_day_profit(
            view, SimpleNamespace(profit=PROFIT, gmv=gmv), DAY
        )
        == float(PROFIT),
    }
    assert verdicts == dict.fromkeys(verdicts, expected)


def test_the_cases_cover_both_verdicts():
    outcomes = {_oracle(*c[1:]) for c in CASES}
    assert outcomes == {True, False}
