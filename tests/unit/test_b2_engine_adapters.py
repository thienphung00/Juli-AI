"""ETL-B2: the adapters that turn stored windows (``metric_windows`` rows) into ``EngineInput``.

- B2-1: unknown stays None; ``net_revenue_known`` 0 means the cost parts are not known (D662 1);
  TikTok ads stay unknown (D393);
- B2-2: pseudo items (``__residual__``, ``sku:`` placeholders) and gift products (orders, GMV 0
  over the window) are dropped (D662 3, design note G9);
- B2-3: ``run_engine`` on adapter output gives the signals of the hand-built input of the engine
  tests (``test_bottleneck_engine.py``);
- B2-4: the baseline windows follow the engine input contract (``bottleneck_engine/MODULE.md``).
Synthetic figures only; pure (rows are plain mappings, no database).
"""

from __future__ import annotations

from datetime import date, timedelta
from decimal import Decimal as D
from typing import Any

import pytest

from juli_backend.models.shopee_metrics import RESIDUAL_ITEM
from juli_backend.services.bottleneck_engine import ItemSeries, PeriodSums, run_engine
from juli_backend.services.bottleneck_engine import adapters as ad
from juli_backend.services.bottleneck_engine.floors import floor_of, window_metric
from juli_backend.services.ingest.combo_parent import PLACEHOLDER
from juli_backend.services.metrics.window_sum import WINDOW_FIELDS
from tests.unit.test_bottleneck_engine import (
    BASE_P,
    END,
    FLAT_SHOP,
    baseline,
    full_product,
    prod,
    ps,
    run,
)


def _row(item_id: str | None, end_day: date, sums: PeriodSums | None = None, **extra: Any):
    """A stored window row carrying ``sums``' additive figures (contribution as giá vốn)."""
    row: dict[str, Any] = dict.fromkeys(WINDOW_FIELDS, None)
    row.update(item_id=item_id, end_day=end_day, days_with_data=7)
    if sums is not None:
        for f in ("views", "clicks", "orders", "gmv", "ads_spend", "ads_gmv_direct"):
            row[f] = getattr(sums, f)
        row["net_revenue"] = sums.net_revenue
        row["net_revenue_known"] = sums.net_revenue_known
        if sums.contribution is not None and sums.net_revenue_known is not None:
            row.update(
                cogs=sums.net_revenue_known - sums.contribution,
                packaging=D(0),
                fees=D(0),
                shipping_net=D(0),
            )
    row.update(extra)
    return row


def _rows_of(series, window_days=7, end=END) -> list[dict[str, Any]]:
    """The stored rows a hand-built ``ItemSeries`` stands for: its window on ``end`` and its
    baseline windows on the contract's end days (oldest first)."""
    ends = ad.baseline_end_days(end, window_days)
    assert len(ends) >= len(series.baseline_windows)
    out = [_row(series.item_id, end, series.window)]
    for e, w in zip(ends[-len(series.baseline_windows) :], series.baseline_windows, strict=True):
        out.append(_row(series.item_id, e, w))
    return out


def _signals(res):
    return [
        (s.key, s.path, s.kind, round(s.current, 9), round(s.reference, 9)) for s in res.signals
    ]


# ---- B2-4 contract ------------------------------------------------------------------------
@pytest.mark.parametrize(("n", "depth", "count"), [(7, 84, 12), (30, 84, 8), (90, 180, 13)])
def test_baseline_end_days_follow_the_engine_input_contract(n, depth, count):
    ends = ad.baseline_end_days(END, n)
    assert len(ends) == count
    assert list(ends) == sorted(ends)  # newest last
    assert all((b - a).days == 7 for a, b in zip(ends, ends[1:], strict=False))  # 7-day step
    assert ends[-1] == END - timedelta(days=n)  # never overlaps the current window
    first_start = ends[0] - timedelta(days=n - 1)
    assert first_start >= END - timedelta(days=n + depth - 1)  # inside the depth before it
    assert ad.BASELINE_DEPTH[n] == depth


def test_the_adapter_sets_end_day_on_baseline_windows_and_keeps_them_off_the_window():
    shop = ItemSeries(None, FLAT_SHOP.window, FLAT_SHOP.baseline_windows[:8])
    inp = ad.engine_input("shopee", 30, END, _rows_of(shop, 30), ads_read=True)
    assert [w.end_day for w in inp.shop.baseline_windows] == list(ad.baseline_end_days(END, 30))
    assert all(w.end_day <= END - timedelta(days=30) for w in inp.shop.baseline_windows)


# ---- B2-1 unknown ---------------------------------------------------------------------------
def test_unknown_stays_none_and_a_missing_window_is_left_out_never_zero():
    rows = _rows_of(FLAT_SHOP)
    rows = [r for r in rows if r["end_day"] != ad.baseline_end_days(END, 7)[3]]  # one gap
    rows[0]["views"] = None
    inp = ad.engine_input("shopee", 7, END, rows, ads_read=True)
    assert inp.shop.window.views is None and inp.shop.window.orders == D(2_000)
    assert len(inp.shop.baseline_windows) == 11
    assert inp.shop.window.profit is None and inp.shop.window.contribution is None


def test_no_shop_row_gives_an_all_unknown_shop_window():
    inp = ad.engine_input("shopee", 7, END, [], ads_read=True)
    assert inp.shop.item_id is None and inp.shop.window == PeriodSums()
    assert inp.products == ()


@pytest.mark.parametrize("nrk", [D(0), None])
def test_zero_or_missing_known_revenue_means_the_cost_parts_are_not_known(nrk):
    row = _row(
        None, END, ps(1_000, 100, 10, 1_000),
        net_revenue_known=nrk, net_revenue=D(9_000), cogs=D(0), packaging=D(0), fees=D(0),
        shipping_net=D(0), offer_promo=D(0), offer_voucher=D(0), offer_combo=D(0),
        affiliate_commission=D(0), profit=D(-500),
    )  # fmt: skip
    w = ad.engine_input("shopee", 7, END, [row], ads_read=True).shop.window
    assert w.net_revenue_known is None and w.net_revenue is None
    assert w.contribution is None and w.profit is None
    assert w.offers_cost is None and w.affiliate_commission is None
    assert w.gmv == D(10_000)  # the funnel stays


def test_known_cost_parts_build_contribution_and_offers_through_the_registry():
    row = _row(
        None, END, ps(1_000, 100, 10, 1_000),
        net_revenue_known=D(9_000), net_revenue=D(9_500), cogs=D(4_000), packaging=D(100),
        fees=D(900), shipping_net=D(0), offer_promo=D(300), offer_voucher=D(200),
        offer_combo=D(0), affiliate_commission=D(50), profit=D(3_000),
    )  # fmt: skip
    w = ad.engine_input("shopee", 7, END, [row], ads_read=True).shop.window
    assert w.contribution == D(4_000)  # 9,000 - 4,000 - 100 - 900 - 0
    assert w.offers_cost == D(500) and w.affiliate_commission == D(50)
    assert w.profit == D(3_000) and w.net_revenue == D(9_500)


def test_tiktok_ads_stay_unknown_even_when_a_row_states_them():
    row = _row(None, END, ps(1_000, 100, 10, 1_000), ads_spend=D(700), ads_gmv_direct=D(2_000))
    shopee = ad.engine_input("shopee", 7, END, [row], ads_read=True).shop.window
    tiktok = ad.engine_input("tiktok", 7, END, [row], ads_read=False).shop.window
    assert shopee.ads_spend == D(700) and shopee.ads_gmv_direct == D(2_000)
    assert tiktok.ads_spend is None and tiktok.ads_gmv_direct is None


# ---- B2-2 filters ---------------------------------------------------------------------------
def test_pseudo_items_are_dropped_and_the_constants_match_their_writers():
    assert ad.RESIDUAL_ITEM == RESIDUAL_ITEM and ad.PLACEHOLDER_PREFIX == PLACEHOLDER
    rows = [
        _row(None, END, ps(1_000, 100, 10, 1_000)),
        _row(RESIDUAL_ITEM, END, ps(0, 0, 2, 1_000)),
        _row("sku:ABC-1", END, ps(0, 0, 1, 1_000)),
        _row("1001", END, ps(500, 50, 5, 1_000)),
    ]
    inp = ad.engine_input("shopee", 7, END, rows, ads_read=True)
    assert [p.item_id for p in inp.products] == ["1001"]


def test_a_gift_product_is_dropped_but_a_selling_product_with_a_gift_line_stays():
    gift = _row("2001", END, ps(300, 30, 4, None), gmv=D(0))  # orders, GMV 0 over the window
    seller = _row("2002", END, ps(500, 50, 5, 1_000))  # its gift lines are inside its sums
    no_sale = _row("2003", END, ps(500, 50, 0, None), gmv=D(0))  # no orders: not a gift
    inp = ad.engine_input("shopee", 7, END, [gift, seller, no_sale], ads_read=True)
    assert [p.item_id for p in inp.products] == ["2002", "2003"]


# ---- B2-3 same signals as the hand-built input ---------------------------------------------
def test_critical_ctor_through_the_adapter_matches_the_hand_built_input():
    p = prod("a", ps(1_000, 200, 20, 1_000), BASE_P)
    hand = run(FLAT_SHOP, [p])
    inp = ad.engine_input("shopee", 7, END, _rows_of(FLAT_SHOP) + _rows_of(p), ads_read=True)
    got = run_engine(inp)
    assert _signals(got) == _signals(hand) and _signals(hand)
    assert [s.key.metric for s in got.funnel_signals] == ["ctor"]


def test_b_fallback_through_the_adapter_matches_the_hand_built_input():
    own = baseline(1_000, 200, 40, 100_000)
    products = [
        prod("flat", ps(1_000, 200, 40, 100_000), own),
        prod("low", ps(1_000, 200, 40, 100_000), own),
        prod("strong", ps(1_000, 400, 120, 100_000), baseline(1_000, 400, 120, 100_000)),
        prod("nosale", ps(1_000, 900, 0, 100_000), baseline(1_000, 900, 0, 100_000)),
    ]
    hand = run(FLAT_SHOP, products)
    rows = _rows_of(FLAT_SHOP) + [r for p in products for r in _rows_of(p)]
    got = run_engine(ad.engine_input("shopee", 7, END, rows, ads_read=True))
    assert _signals(got) == _signals(hand) and _signals(hand)


def test_cost_signals_through_the_adapter_match_the_hand_built_input():
    p = full_product("a", orders=20, ads_ratio=0.35)
    hand = run(FLAT_SHOP, [p])
    got = run_engine(
        ad.engine_input("shopee", 7, END, _rows_of(FLAT_SHOP) + _rows_of(p), ads_read=True)
    )
    assert _signals(got) == _signals(hand)
    assert {s.kind for s in got.signals} == {"funnel", "cost"}


# ---- baseline rows (B18-3 uses these) ------------------------------------------------------
def test_baseline_rows_are_floor_of_per_metric_and_thin_metrics_stay_explicit():
    p = prod("a", ps(1_000, 200, 20, 1_000), BASE_P)
    thin = prod("t", ps(1_000, 200, 20, 1_000), baseline(1_000, 200, 40, 1_000, n=3))
    inp = ad.engine_input("shopee", 7, END, _rows_of(p) + _rows_of(thin), ads_read=True)
    rows = {(r["item_id"], r["metric"]): r for r in ad.baseline_rows(inp)}
    fl = floor_of(inp.products[0], "ctor", inp.params)
    assert fl is not None
    a = rows[("a", "ctor")]
    assert (a["baseline"], a["sigma"], a["bound"], a["windows_used"]) == (
        fl.baseline, fl.sigma, fl.bound, fl.windows_used,
    )  # fmt: skip
    assert a["kind"] == "floor" and rows[("a", "ads_ratio")]["kind"] == "ceiling"
    t = rows[("t", "ctor")]
    assert t["baseline"] is None and t["sigma"] is None and t["bound"] is None
    assert t["windows_used"] == 3
    shop = rows[(None, "views")]  # no shop row: nothing known, 0 windows, still a row
    assert shop["baseline"] is None and shop["windows_used"] == 0
    assert {m for _, m in rows} == {"views", "ctr", "ctor", "aov", "ads_ratio"}
    assert window_metric(inp.products[0].window, "ctor") == pytest.approx(0.1)


# ---- partial windows at the start of history (round 2) -------------------------------------
@pytest.mark.parametrize(
    ("first_day", "partial"),
    [(None, False), (END - timedelta(days=6), False), (END - timedelta(days=5), True)],
)
def test_a_window_is_partial_when_it_starts_before_the_first_order_day(first_day, partial):
    assert ad.window_is_partial(END, 7, first_day) is partial


def test_a_partial_baseline_window_never_reaches_floor_of():
    """The oldest four baseline windows are partial and tiny: left in, they would pull the CTOR
    floor low; the adapter hands the engine only the eight whole ones."""
    whole = baseline(1_000, 200, 40, 1_000, n=8)
    tiny = baseline(100, 20, 1, 1_000, n=4)
    p = prod("a", ps(1_000, 200, 20, 1_000), tiny + whole)
    rows = _rows_of(p)
    oldest = set(ad.baseline_end_days(END, 7)[:4])
    for r in rows:
        if r["end_day"] in oldest:
            r["partial"] = True
    inp = ad.engine_input("shopee", 7, END, rows, ads_read=True)
    assert inp.products[0].baseline_windows == tuple(
        ad.period_sums(r, "shopee", end_day=r["end_day"], ads_read=True)
        for r in rows[1:]
        if r["end_day"] not in oldest
    )
    clean = ad.engine_input(
        "shopee", 7, END, [r for r in rows if r["end_day"] not in oldest], ads_read=True
    )
    fl = floor_of(inp.products[0], "ctor", inp.params)
    assert fl is not None and fl == floor_of(clean.products[0], "ctor", clean.params)
    assert fl.windows_used == 8
    biased = ad.engine_input(
        "shopee", 7, END, [{**r, "partial": False} for r in rows], ads_read=True
    )
    biased_fl = floor_of(biased.products[0], "ctor", biased.params)
    assert biased_fl is not None and biased_fl.baseline < fl.baseline  # what the rule prevents

    marks = ad.partial_marks(7, END, rows)
    assert marks == {"a": ad.PartialMark(baseline_windows=4, current=False)}
    out = {r["metric"]: r for r in ad.baseline_rows(inp, marks) if r["item_id"] == "a"}
    assert out["ctor"]["partial_windows"] == 4 and out["ctor"]["current_partial"] is False
    assert out["ctor"]["windows_used"] == 8 and out["ctor"]["bound"] == fl.bound
    shop = [r for r in ad.baseline_rows(inp, marks) if r["item_id"] is None]
    assert shop and all(r["partial_windows"] == 0 for r in shop)


def test_a_partial_current_window_is_marked_and_its_partial_baselines_left_out():
    p = prod("a", ps(1_000, 200, 20, 1_000), baseline(1_000, 200, 40, 1_000, n=3))
    rows = [{**r, "partial": True} for r in _rows_of(p)]
    inp = ad.engine_input("shopee", 7, END, rows, ads_read=True)
    assert inp.products[0].baseline_windows == ()
    assert inp.products[0].window == ad.period_sums(
        rows[0], "shopee", ads_read=True
    )  # still the window
    marks = ad.partial_marks(7, END, rows)
    assert marks == {"a": ad.PartialMark(baseline_windows=3, current=True)}
    out = [r for r in ad.baseline_rows(inp, marks) if r["item_id"] == "a"]
    assert all(r["current_partial"] and r["bound"] is None for r in out)
    assert all(r["windows_used"] == 0 for r in out)


def test_baseline_rows_without_marks_say_nothing_was_partial():
    p = prod("a", ps(1_000, 200, 20, 1_000), BASE_P)
    rows = ad.baseline_rows(ad.engine_input("shopee", 7, END, _rows_of(p), ads_read=True))
    assert len(rows) > 0
    assert [(r["partial_windows"], r["current_partial"]) for r in rows] == [(0, False)] * len(rows)
