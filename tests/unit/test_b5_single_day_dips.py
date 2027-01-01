"""ETL-B5 t5 (D846): the (a) signal ignores a single-day dip (leave the worst day out).

Spec G-1217-bottleneck-engine v3 rule 1, design note §8 rule 3(a), §11f S2; contract: the
track's restate (rule 1, edge cases 2-5).

- rule 1: for an (a) candidate, the worst day (the one whose removal raises the window value
  the most) is left out; when the window without it is no longer below baseline by a material
  ΔGMV, the candidate is dropped and the next one is tried; with none left, (b) as the chain
  does when (a) is empty;
- edge 2: fewer than 3 days with data: the check does not apply;
- edge 3: ties: ONE day is removed, the earliest;
- edge 4: a real 2-day drop still gives (a);
- edge 5: the worst-day rows missing or not matching the stored window: the check does not apply,
  counted on the result (``a_leave_one_out_unavailable``), no figure;
- the per-day sums only pick and remove the day: the signal's figures stay the stored window's.
The engine takes one worst-day row per metric (``ItemSeries.worst_days``, what the database read
returns); these tests write days and reduce them with ``tests/support/single_day_dips.worst_days``.
Synthetic round numbers only; pure (no database).
"""

from __future__ import annotations

from dataclasses import replace
from datetime import timedelta

import pytest

from juli_backend.services.bottleneck_engine import EngineInput, PeriodSums, dips
from juli_backend.services.bottleneck_engine.engine import a_candidate_items
from tests.support.single_day_dips import worst_days
from tests.unit.test_bottleneck_engine import END, baseline, item, metrics, prod, ps, run

NORMAL = (5_000, 1_000, 200)  # CTR 20 %, CTOR 20 %
BASE = baseline(35_000, 7_000, 1_400, 1_000)  # 7-day windows, CTOR 20 %
SHOP = item(None, ps(50_000, 10_000, 2_000, 1_000), baseline(50_000, 10_000, 2_000, 1_000))
#: one day at CTOR 16 %: the window CTOR is 19.43 %, above its floor (19.39 %), ΔGMV 2 % of the
#: period GMV: an (a) candidate today
ONE_DAY = [NORMAL] * 6 + [(5_000, 1_000, 160)]
#: two days at CTOR 18 %: the same window CTOR (19.43 %)
TWO_DAYS = [NORMAL] * 5 + [(5_000, 1_000, 180)] * 2


def days(rows, aov=1_000, end=END) -> tuple[PeriodSums, ...]:
    """Per-day sums, oldest first, the last on ``end``."""
    n = len(rows)
    return tuple(
        PeriodSums(
            **{f: v for f, v in zip(("views", "clicks", "orders", "gmv"), _d(r, aov), strict=True)},
            end_day=end - timedelta(days=n - 1 - i),
        )
        for i, r in enumerate(rows)
    )


def _d(r, aov):
    p = ps(*r, aov)
    return p.views, p.clicks, p.orders, p.gmv


def window(rows, aov=1_000) -> PeriodSums:
    return ps(*(sum(r[i] for r in rows) for i in range(3)), aov)


def with_days(rows, day_rows=None, item_id="a", base=BASE):
    p = prod(item_id, window(rows), base)
    return replace(p, worst_days=worst_days(days(rows if day_rows is None else day_rows)))


# ---- rule 1 ---------------------------------------------------------------------------------
def test_today_without_days_a_one_day_dip_gives_a():
    res = run(SHOP, [prod("a", window(ONE_DAY), BASE)])
    assert metrics(res) == {("a", "ctor", "a")}


def test_a_one_day_dip_gives_no_a_signal():
    res = run(SHOP, [with_days(ONE_DAY)])
    assert not [s for s in res.signals if s.key.item_id == "a"]
    assert res.a_leave_one_out_unavailable == 0


def test_edge_4_a_real_two_day_drop_still_gives_a_with_the_stored_figures():
    plain = run(SHOP, [prod("a", window(TWO_DAYS), BASE)])
    res = run(SHOP, [with_days(TWO_DAYS)])
    assert metrics(res) == {("a", "ctor", "a")}
    (got,), (old,) = res.funnel_signals, plain.funnel_signals
    # the per-day sums only pick and remove a day: the signal is the stored window's (G-ONE-CALC)
    assert got == old


def test_the_next_a_candidate_is_tried_when_the_first_is_a_one_day_dip():
    # CTR 19.8 % every day (a real, small drop) and the CTOR one-day dip (the bigger ΔGMV)
    rows = [(5_000, 990, 198)] * 6 + [(5_000, 990, 158)]
    shop = item(None, ps(50_000, 10_000, 1_200, 1_000), baseline(50_000, 10_000, 1_200, 1_000))
    assert metrics(run(shop, [prod("a", window(rows), BASE)])) == {("a", "ctor", "a")}
    assert metrics(run(shop, [with_days(rows)])) == {("a", "ctr", "a")}


def test_with_every_a_candidate_dropped_the_chain_falls_through_to_b():
    strong = prod("strong", ps(35_000, 7_000, 2_100, 1_000), baseline(35_000, 7_000, 2_100, 1_000))
    res = run(SHOP, [with_days(ONE_DAY), strong])
    assert ("a", "ctor", "b") in metrics(res)
    assert not [s for s in res.signals if s.key.item_id == "a" and s.path == "a"]


def test_views_leave_one_out_is_the_rest_scaled_to_the_days():
    rows = [NORMAL] * 6 + [(2_000, 400, 80)]
    got = dips.leave_one_out(with_days(rows), "views")
    assert got.status == "checked" and got.day == END
    assert got.value == pytest.approx(30_000 * 7 / 6)


def test_a_ratio_leave_one_out_recomputes_from_the_sums_less_the_day():
    got = dips.leave_one_out(with_days(ONE_DAY), "ctor")
    assert got.status == "checked" and got.day == END
    assert got.value == pytest.approx(1_200 / 6_000)


# ---- edge 2 ---------------------------------------------------------------------------------
def test_edge_2_fewer_than_three_days_with_data_keeps_a_as_today():
    rows = [(17_500, 3_500, 700), (17_500, 3_500, 660)]  # the same window from 2 data days
    p = with_days(rows)
    assert dips.leave_one_out(p, "ctor").status == "too_few_days"
    res = run(SHOP, [p])
    assert metrics(res) == {("a", "ctor", "a")}
    assert res.a_leave_one_out_unavailable == 0


def test_edge_2_a_day_without_order_data_is_no_day_of_the_window():
    rows = [(17_500, 3_500, 700), (17_500, 3_500, 660)]
    empty = PeriodSums(views=None, clicks=None, orders=None, end_day=END - timedelta(days=3))
    p = replace(with_days(rows), worst_days=worst_days((empty, *days(rows))))
    assert dips.leave_one_out(p, "ctor").status == "too_few_days"


# ---- edge 3 ---------------------------------------------------------------------------------
def test_edge_3_ties_remove_one_day_the_earliest():
    got = dips.leave_one_out(with_days(TWO_DAYS), "ctor")
    assert got.status == "checked"
    assert got.day == END - timedelta(days=1)  # the 6th day, not the 7th
    assert got.value == pytest.approx(1_180 / 6_000)


# ---- edge 5 ---------------------------------------------------------------------------------
def test_edge_5_no_day_sums_keeps_a_and_counts_it():
    res = run(SHOP, [prod("a", window(ONE_DAY), BASE)])
    assert metrics(res) == {("a", "ctor", "a")}
    assert res.a_leave_one_out_unavailable == 1


@pytest.mark.parametrize(
    "day_rows",
    [
        [],  # the daily table holds no row for the window
        ONE_DAY[:5],  # partial: two days missing, the sums do not match the stored window
        [NORMAL] * 7,  # stale: the days sum to another window
    ],
)
def test_edge_5_day_sums_not_matching_the_window_keep_a_and_count_it(day_rows):
    p = with_days(ONE_DAY, day_rows)
    assert dips.leave_one_out(p, "ctor").status == "unavailable"
    res = run(SHOP, [p])
    assert metrics(res) == {("a", "ctor", "a")}
    assert res.a_leave_one_out_unavailable == 1


def test_edge_5_a_day_with_an_unknown_field_is_unavailable():
    per_day = days(ONE_DAY)
    holed = (replace(per_day[0], clicks=None), *per_day[1:])
    p = replace(with_days(ONE_DAY), worst_days=worst_days(holed))
    assert dips.leave_one_out(p, "ctor").status == "unavailable"


def test_no_count_without_an_a_candidate():
    res = run(SHOP, [prod("a", window([NORMAL] * 7), BASE)])
    assert res.signals == () and res.a_leave_one_out_unavailable == 0


# ---- which items the caller reads days for --------------------------------------------------
def test_a_candidate_items_are_the_products_whose_rule_1_reaches_a():
    flat = prod("flat", window([NORMAL] * 7), BASE)
    critical = prod("crit", ps(35_000, 7_000, 700, 1_000), BASE)  # CTOR 10 %: critical
    inp = EngineInput("shopee", 7, END, SHOP, (prod("a", window(ONE_DAY), BASE), flat, critical))
    assert a_candidate_items(inp) == ("a",)
    assert a_candidate_items(EngineInput("shopee", 7, END, SHOP, (flat, critical))) == ()
