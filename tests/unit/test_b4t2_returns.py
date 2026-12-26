"""Batch 4 T2 (returns / refunds / ONE cancelled formula), rows T2-3 .. T2-6. Synthetic numbers
only, no DB: pure functions over made-up rows."""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from types import SimpleNamespace

from juli_backend.services.analytics_agent.registry_reads import order_outcomes
from juli_backend.services.exports import tong_quan_xlsx as tq
from juli_backend.services.exports.collect import with_cancelled_row
from juli_backend.services.exports.profit_bridge import profit_bridge
from juli_backend.services.ingest.mapping import _SHOP_OVERVIEW_KPIS, _split
from juli_backend.services.ingest.schemas import ShopeeShopOverviewRow
from juli_backend.services.metrics.components import Resolved, resolve_cancelled, resolve_refund
from juli_backend.services.metrics.compute import evaluate
from juli_backend.services.metrics.registry import METRICS, source_label
from juli_backend.services.shopee_analytics import metrics as dash
from juli_backend.services.shopee_analytics.loaders import (
    cancel_rate_of,
    day_outcome_cover,
    day_outcome_totals,
)
from juli_backend.services.shopee_analytics.materialize import outcome_detail
from juli_backend.services.shopee_analytics.revenue_lines import returned_total
from juli_backend.services.shopee_analytics.stored import outcome_rollup
from juli_backend.services.shopee_profit.order_profit import OrderStatus
from juli_backend.services.shopee_profit.shop_profit import AdCampaign, shop_profit
from tests.unit.test_c1_in_transit_ads import ZERO, _pair

D = Decimal


# ---- T2-3: the totals are stored in extra, and read from there ------------------------------


def test_shop_overview_day_totals_land_in_extra_not_dropped():
    row = ShopeeShopOverviewRow(
        date=date(2026, 11, 3),
        sales=D(1_000_000),
        orders=D(10),
        cancelled_orders=D(2),
        cancelled_sales=D(150_000),
        returned_orders=D(1),
        returned_sales=D(80_000),
    )
    kpis, extra = _split(row, _SHOP_OVERVIEW_KPIS)
    assert kpis["gmv"] == D(1_000_000)
    assert (extra["cancelled_orders"], extra["cancelled_sales"]) == (2, 150_000)
    assert (extra["returned_orders"], extra["returned_sales"]) == (1, 80_000)


def _day(d, orders=10, gmv=1_000_000, **extra):
    return SimpleNamespace(
        segment="all", day=date(2026, 11, d), order_type="confirmed", orders=orders, gmv=gmv,
        clicks=5, visitors=5, extra=extra,
    )  # fmt: skip


def test_registry_reads_the_day_totals_summed_over_the_window():
    rows = [
        _day(
            1, cancelled_sales=100_000, cancelled_orders=2, returned_sales=50_000, returned_orders=1
        ),
        _day(2, cancelled_sales=40_000, cancelled_orders=1, returned_sales=0, returned_orders=0),
    ]
    got = day_outcome_totals(rows)
    assert (got["cancelled_gmv"], got["cancelled_orders"]) == (D(140_000), D(3))
    assert (got["returned_gmv"], got["returned_orders"]) == (D(50_000), D(1))


# ---- B5-3: ONE rule per figure: full / partial (with coverage) / unknown ---------------------

FIGURES = ("cancelled_gmv", "cancelled_orders", "returned_gmv", "returned_orders")
KEYS = {
    "cancelled_gmv": "cancelled_sales", "cancelled_orders": "cancelled_orders",
    "returned_gmv": "returned_sales", "returned_orders": "returned_orders",
}  # fmt: skip


def _five(figure, carrying):
    """Five counted days; the 1-based days in ``carrying`` state ``figure`` (value 10 x day)."""
    return [_day(d, **({KEYS[figure]: 10 * d} if d in carrying else {})) for d in range(1, 6)]


def test_every_figure_follows_full_partial_unknown_over_the_counted_days():
    for figure in FIGURES:
        full = day_outcome_cover(_five(figure, {1, 2, 3, 4, 5}))[figure]
        assert (full.total, full.covered, full.counted) == (D(150), 5, 5)
        part = day_outcome_cover(_five(figure, {1, 3, 4}))[figure]
        assert (part.total, part.covered, part.counted) == (D(80), 3, 5)  # 10 + 30 + 40
        none = day_outcome_cover(_five(figure, set()))[figure]
        assert (none.total, none.covered, none.counted) == (None, 0, 5)  # unknown, never 0


def test_day_outcome_totals_is_the_partial_sum_for_cancelled_too():
    rows = _five("cancelled_gmv", {1, 3, 4})
    assert day_outcome_totals(rows)["cancelled_gmv"] == D(80)
    assert day_outcome_totals(_five("cancelled_gmv", set()))["cancelled_gmv"] is None


def test_a_stated_zero_is_covered_and_an_absent_key_is_not():
    rows = [_day(1, cancelled_sales=0), _day(2, cancelled_sales=70), _day(3)]
    got = day_outcome_cover(rows)["cancelled_gmv"]
    assert (got.total, got.covered, got.counted) == (D(70), 2, 3)
    only_zero = day_outcome_cover([_day(1, cancelled_sales=0), _day(2)])["cancelled_gmv"]
    assert (only_zero.total, only_zero.covered) == (D(0), 1)  # a stated 0 is known, not unknown


def test_shop_totals_without_coverage_data_read_as_full():
    held = SimpleNamespace(cancelled_gmv=D(70_000), cancelled_orders=2)
    assert dash.cancelled_coverage_of(_dash_view(held, [])) is None  # None = full (default)
    part = SimpleNamespace(
        cancelled_gmv=D(80), cancelled_orders=3,
        outcome_days={"cancelled_gmv": (3, 5), "cancelled_orders": (4, 5)},
    )  # fmt: skip
    assert dash.cancelled_of(_dash_view(part, [])) == (D(80), 3, False)  # partial is KNOWN
    assert dash.cancelled_coverage_of(_dash_view(part, [])) == (3, 5)  # the lower of the two
    none = SimpleNamespace(
        cancelled_gmv=None, cancelled_orders=None,
        outcome_days={"cancelled_gmv": (0, 5), "cancelled_orders": (0, 5)},
    )  # fmt: skip
    assert dash.cancelled_of(_dash_view(none, []))[2] is True


def _stored_day(**detail):
    return SimpleNamespace(detail=detail, sources={"gmv": "shop_totals"})


def _line_only_day(**detail):
    """A stored day built from order lines: Shopee posted no day total row for it."""
    return SimpleNamespace(detail=detail, sources={"gmv": "order_lines"})


def test_stored_rollup_follows_the_same_rule_and_agrees_with_the_live_path():
    live = day_outcome_cover([_day(1, cancelled_sales=0), _day(2, cancelled_sales=70), _day(3)])
    stored = outcome_rollup(
        [_stored_day(cancelled_gmv="0"), _stored_day(cancelled_gmv="70"), _stored_day()]
    )
    assert stored["cancelled_gmv"] == live["cancelled_gmv"] == (D(70), 2, 3)
    assert outcome_rollup([_stored_day(), _stored_day()])["returned_orders"] == (None, 0, 2)
    full = outcome_rollup([_stored_day(returned_orders=1), _stored_day(returned_orders=0)])
    assert full["returned_orders"] == (D(1), 2, 2)


def test_a_legacy_stored_day_has_no_marker_so_a_missing_key_is_not_covered_never_0():
    """Rows built before the marker wrote cancelled only when non-zero: a day with no key may
    have stated 0 or have had no total; it reads as not covered until rebuilt."""
    legacy = [
        _stored_day(cancelled_gmv="150000", cancelled_orders=2, rows_v=13),
        _stored_day(rows_v=13),
        _stored_day(rows_v=13),
    ]
    got = outcome_rollup(legacy)
    assert got["cancelled_gmv"] == (D(150_000), 1, 3)  # partial, not a full total
    assert got["returned_gmv"] == (None, 0, 3)
    assert outcome_rollup([_stored_day(rows_v=13)] * 2)["cancelled_gmv"] == (None, 0, 2)
    assert outcome_rollup([_stored_day(rows_v=13), _stored_day()])["cancelled_orders"][0] is None


def test_the_day_row_writes_a_key_for_every_stated_figure_including_zero():
    totals = SimpleNamespace(
        cancelled_gmv=D(0), cancelled_orders=0, returned_gmv=D(50_000), returned_orders=None
    )
    assert outcome_detail(totals) == {
        "cancelled_gmv": "0", "cancelled_orders": 0, "returned_gmv": "50000",
    }  # fmt: skip
    assert outcome_detail(SimpleNamespace(cancelled_gmv=None)) == {}  # no total: no key


# ---- T2-4: ONE cancelled formula -------------------------------------------------------------


def test_registry_ids_exist_with_the_contract_10_meanings():
    for metric_id in (
        "cancelled_gmv", "cancelled_orders", "in_transit_gmv", "refund_gmv", "refund_orders",
        "delivered_revenue", "payout",
    ):  # fmt: skip
        assert metric_id in METRICS
    assert METRICS["cancelled_gmv"].sources[next(iter(METRICS["cancelled_gmv"].sources))].field == (
        "extra.cancelled_sales"
    )
    comps = {
        "gmv": D(1_000_000), "cancelled_gmv": D(100_000), "in_transit_gmv": D(200_000),
        "returned_gmv": D(50_000), "cancelled_orders": D(2), "in_transit_orders": D(3),
        "returned_orders": D(1), "payout": D(500_000), "unknown_status_gmv": D(0),
    }  # fmt: skip
    assert evaluate("delivered_revenue", comps).value == D(650_000)
    out = order_outcomes(comps)
    assert out["delivered_revenue"] == D(650_000) and out["refund_gmv"] == D(50_000)
    assert out["payout"] == D(500_000)
    assert order_outcomes({"gmv": D(1)})["refund_gmv"] is None  # absent = no figure, not 0


def test_day_totals_only_and_no_total_is_unknown_never_a_line_guess():
    assert resolve_cancelled(D(150_000)) == Resolved(D(150_000), False)
    assert resolve_cancelled(None) == Resolved(D(0), True)  # unknown: a dash, not a scaled guess
    assert resolve_cancelled(D(0)).unknown is False  # a real 0 total is a known 0
    assert resolve_refund(None, None) is None  # both sources missing: a dash, never 0
    assert resolve_refund(D(5), D(9)) == D(9)  # per-order lines come first
    assert resolve_refund(D(0), None) == D(0)  # owner Q95: a stated 0 total is a known 0
    assert resolve_refund(D(0), D(9)) == D(9)
    assert resolve_refund(D(5), None) == D(5)
    assert resolve_refund(None, D(9)) == D(9)


def _dash_view(totals, pairs):
    return SimpleNamespace(pairs=pairs, data=SimpleNamespace(totals=totals, stored=None))


def test_the_dashboard_row_is_shopee_totals_or_unknown():
    pairs = [_pair("c1", 50_000, 3, status=OrderStatus.CANCELLED)]
    held = SimpleNamespace(cancelled_gmv=D(70_000), cancelled_orders=2)
    assert dash.cancelled_of(_dash_view(held, pairs)) == (D(70_000), 2, False)
    none = SimpleNamespace(cancelled_gmv=None, cancelled_orders=None)
    assert dash.cancelled_of(_dash_view(none, pairs))[2] is True
    assert dash.cancelled_row(D(70_000), 2) == {
        "label": "Đơn hủy sau xác nhận",
        "gmv": 70_000,
        "orders": 2,
    }
    assert dash.cancelled_row(D(0), 0, True) is None  # unknown: no row
    assert dash.cancelled_row(D(70_000), 2, True) is None


def _split_view(cancelled_amount):
    from tests.unit.test_r1_dec_ads_cancel import _line

    pairs = [
        (_line("o1", "A", 100_000), None),
        (_line("o2", "B", cancelled_amount, OrderStatus.CANCELLED), None),
    ]
    # o2 is cancelled: it is out of the sale lines (owner #99)
    return SimpleNamespace(pairs=pairs, line_orders=2, sale_line_orders=1)


def test_a_day_whose_total_excludes_the_cancelled_order_keeps_the_products_whole():
    """gmv (Shopee total) 100.000 < line gmv 200.000 because the cancelled 100.000 order is NOT
    in the total, and Shopee's day total says cancelled 0: no cancelled row, product A keeps its
    whole 100.000 (the old scale 0.5 gave A 50.000 and a 'cancelled' 50.000)."""
    splits = dash._splits(_split_view(100_000), D(100_000), 1, None, D(0))[0]
    assert splits["A"].gmv == D(100_000)
    assert dash.cancelled_row(D(0), 0, False) is None


def test_a_day_whose_total_holds_the_cancelled_order_shows_shopees_amount():
    """gmv 200.000 holds the cancelled 100.000 order and Shopee's total says so: the row is
    that 100.000 and product A is the rest (100.000); products + cancelled = the shop."""
    splits = dash._splits(_split_view(100_000), D(200_000), 2, None, D(100_000))[0]
    assert splits["A"].gmv == D(100_000)
    assert splits["B"].gmv == 0
    assert dash.cancelled_row(D(100_000), 1) == {
        "label": "Đơn hủy sau xác nhận", "gmv": 100_000, "orders": 1,
    }  # fmt: skip
    assert sum(x.gmv for x in splits.values()) + D(100_000) == D(200_000)


def test_with_no_cancelled_total_the_cancelled_lines_do_not_take_a_share_of_the_total():
    splits = dash._splits(_split_view(100_000), D(100_000), 1, None, D(0))[0]
    assert sum(x.gmv for x in splits.values()) == D(100_000)  # unattributed stays 0


def test_do_luong_cancel_rate_reads_shopee_cancelled_orders_first():
    def row(kind, orders, **extra):
        return SimpleNamespace(
            segment="all", day=date(2026, 11, 1), order_type=kind, orders=orders, gmv=1, clicks=1,
            extra=extra,
        )  # fmt: skip

    assert cancel_rate_of([row("placed", 100), row("confirmed", 90, cancelled_orders=4)]) == D(
        "0.04"
    )
    assert cancel_rate_of([row("placed", 100), row("confirmed", 90)]) == D("0.1")  # fallback


def _bridge_view(pairs, gmv, cancelled, returned=None):
    sp = shop_profit(pairs, campaigns=[AdCampaign("c", ZERO)], product_ad_spend={})
    view = SimpleNamespace(
        profit=sp,
        pairs=pairs,
        metrics=SimpleNamespace(
            gmv=D(gmv), orders=3, cancelled_gmv=D(cancelled[0]), cancelled_orders=cancelled[1]
        ),
        data=SimpleNamespace(
            ads_daily=SimpleNamespace(spend_by_day={}),
            totals=SimpleNamespace(basis="daily", returned_gmv=returned),
            stored=None,  # a line-only window: no stored gold days (R3 gold_window keeps lines)
        ),
        ads=SimpleNamespace(known_spend=D(0)),
        coverage=None,
        gmv_from_totals=True,
    )
    # a PeriodView's ``metrics`` (the exports' shim) IS its ``window_totals``: one object
    view.window_totals = view.metrics
    return view


def test_the_export_bridge_takes_the_registry_cancelled_and_the_returned_total():
    pairs = [
        _pair("d1", 900_000, 3, 300_000),
        _pair("t1", 100_000, 3, status=OrderStatus.IN_TRANSIT),
    ]
    b = profit_bridge(_bridge_view(pairs, 1_200_000, (50_000, 1), returned=D(40_000)))
    assert (b.lost_gmv, b.lost_orders, b.refund_gmv) == (50_000, 1, 40_000)
    assert b.gmv - b.lost_gmv - b.pending_gmv - b.refund_gmv == b.paid_success
    assert returned_total(SimpleNamespace(data=SimpleNamespace(totals=SimpleNamespace()))) is None


# ---- T2-5 / T2-6: export labels from the registry, a dash until the data is fed -----------------


def _sheet(b):
    data = tq.TongQuanData(
        shop_name="s", start=date(2026, 11, 2), end=date(2026, 11, 8),
        prev_start=date(2026, 10, 26), prev_end=date(2026, 11, 1),
        now=tq.Figures(gmv=b.gmv), prev=tq.Figures(), bridge=b,
    )  # fmt: skip
    ws = tq.build(data)[tq.SHEET_PROFIT]
    return ws, {ws.cell(r, 1).value: r for r in range(1, ws.max_row + 1) if ws.cell(r, 1).value}


def test_refund_row_is_a_dash_until_a_refund_line_or_the_returned_total_exists():
    pairs = [_pair("d1", 900_000, 3, 300_000)]
    ws, rows = _sheet(profit_bridge(_bridge_view(pairs, 900_000, (0, 0), returned=None)))
    label = f"− {METRICS['refund_gmv'].label_vi}"
    assert ws.cell(rows[label], 2).value in (None, "—")  # a dash, not 0
    ws, rows = _sheet(profit_bridge(_bridge_view(pairs, 900_000, (0, 0), returned=D(30_000))))
    assert ws.cell(rows[label], 2).value == -30_000


def test_export_source_labels_come_from_the_registry_not_hand_written_strings():
    ws, rows = _sheet(
        profit_bridge(_bridge_view([_pair("d1", 900_000, 3, 300_000)], 900_000, (0, 0)))
    )
    cancelled = rows[f"− {METRICS['cancelled_gmv'].label_vi}"]
    assert ws.cell(cancelled, 5).value == source_label("cancelled_gmv")
    assert source_label("cancelled_gmv") == "Seller Centre (tổng quan shop)"
    assert ws.cell(
        rows[METRICS["delivered_revenue"].label_vi + " (khách trả, gồm VAT)"], 5
    ).value != ("file đơn hàng")


def test_day_totals_of_zero_and_refund_lines_in_the_window_use_the_lines_never_zero():
    """Shape of the real shop: returned_sales / returned_orders are 0 on every day, yet the returns
    page lists refunded orders (lines with a refund status). The refund is the lines' value."""
    pairs = [
        _pair("d1", 900_000, 3, 300_000),
        _pair("r1", 70_000, 4, status=OrderStatus.RETURNED),
    ]
    b = profit_bridge(_bridge_view(pairs, 970_000, (0, 0), returned=D(0)))
    assert b.refund_gmv not in (None, 0.0)
    assert b.refund_gmv > 0 and b.refund_orders == 1
    assert b.gmv - b.lost_gmv - b.pending_gmv - b.refund_gmv == b.paid_success


def test_day_totals_of_zero_and_no_refund_line_is_a_stated_zero_and_no_total_a_dash():
    """Owner Q95 replaces the old "stated 0 is unpopulated" rule: a stated 0 is 0."""
    pairs = [_pair("d1", 900_000, 3, 300_000)]
    b = profit_bridge(_bridge_view(pairs, 900_000, (0, 0), returned=D(0)))
    assert b.refund_gmv == 0
    assert returned_total(_bridge_view(pairs, 900_000, (0, 0), returned=D(0))) == D(0)
    assert profit_bridge(_bridge_view(pairs, 900_000, (0, 0))).refund_gmv is None  # no total


# ---- owner Q95: the row shows the partial; what is DERIVED from it is a dash ------------------


def test_a_stored_day_with_no_shopee_total_row_is_not_a_counted_day():
    """Live counts the days with a shop_overview row; the stored path must count the same days:
    an order-line-only day is outside the count, a day stating 0 is inside it, covered."""
    rows = [_stored_day(cancelled_gmv="0"), _stored_day(cancelled_gmv="70"), _line_only_day()]
    assert outcome_rollup(rows)["cancelled_gmv"] == (D(70), 2, 2)
    live = day_outcome_cover([_day(1, cancelled_sales=0), _day(2, cancelled_sales=70)])
    assert live["cancelled_gmv"] == outcome_rollup(rows)["cancelled_gmv"]
    assert outcome_rollup([_line_only_day()])["cancelled_gmv"] == (None, 0, 0)  # unknown


def test_cancelled_complete_is_exactly_full_coverage():
    assert dash.cancelled_is_complete(None, False) is True  # not tracked = full
    assert dash.cancelled_is_complete((5, 5), False) is True
    assert dash.cancelled_is_complete((3, 5), False) is False  # partial: known, not complete
    assert dash.cancelled_is_complete((0, 5), True) is False  # unknown
    assert dash.cancelled_is_complete((0, 0), False) is False


def test_returned_total_reads_a_stated_zero_as_zero_and_absent_as_none():
    def view(got):
        return SimpleNamespace(data=SimpleNamespace(totals=SimpleNamespace(returned_gmv=got)))

    assert returned_total(view(D(0))) == D(0)
    assert returned_total(view(D(40_000))) == D(40_000)
    assert returned_total(view(None)) is None


def _pbridge(cancelled_complete=True, returned_days=None, returned=D(40_000), refunds_in=True):
    pairs = [
        _pair("d1", 900_000, 3, 300_000),
        _pair("t1", 100_000, 3, status=OrderStatus.IN_TRANSIT),
    ]
    v = _bridge_view(pairs, 1_200_000, (50_000, 1), returned=returned)
    v.metrics.cancelled_complete = cancelled_complete
    if returned_days is not None:
        v.data.totals.outcome_days = {"returned_gmv": returned_days}
    return profit_bridge(v)


def test_full_coverage_bridge_is_unchanged():
    b = _pbridge()
    assert (b.lost_gmv, b.lost_orders, b.refund_gmv) == (50_000, 1, 40_000)
    assert b.derived_unknown is False
    assert b.paid_success == b.gmv - b.lost_gmv - b.pending_gmv - b.refund_gmv


def test_partial_cancelled_keeps_the_row_and_blanks_what_is_derived_from_it():
    b = _pbridge(cancelled_complete=False)
    assert (b.lost_gmv, b.lost_orders, b.lost_unknown) == (50_000, 1, False)  # the row: partial
    assert b.derived_unknown is True
    assert b.paid_success is None  # delivered revenue: a dash, never a guess


def test_partial_returned_keeps_the_refund_and_blanks_the_delivered_revenue():
    b = _pbridge(returned_days=(3, 5))
    assert b.refund_gmv == 40_000  # the row: the partial sum
    assert b.derived_unknown is True and b.paid_success is None
    full = _pbridge(returned_days=(5, 5))
    assert full.derived_unknown is False and full.paid_success is not None


def test_a_stated_zero_returned_total_is_a_known_zero_refund():
    b = _pbridge(returned=D(0), returned_days=(5, 5))
    assert b.refund_gmv == 0
    assert b.derived_unknown is False
    assert b.paid_success == b.gmv - b.lost_gmv - b.pending_gmv


def test_the_cancelled_share_row_of_the_channel_table_leaves_the_rest_unknown_when_partial():
    rest = tq.ProductRow("shop", "Shop", tq.Figures(gmv=1000.0, orders=10), tq.Figures())
    full = with_cancelled_row(rest, (100.0, 2.0), (0.0, 0.0))
    assert [(r.now.gmv, r.now.orders) for r in full] == [(100.0, 2.0), (900.0, 8.0)]
    part = with_cancelled_row(rest, (100.0, 2.0), (0.0, 0.0), now_complete=False)
    assert [(r.now.gmv, r.now.orders) for r in part] == [(100.0, 2.0), (None, None)]


def test_unattributed_gmv_is_unknown_while_the_cancelled_figure_is_incomplete():
    assert dash.unattributed_of(D(1000), D(700), D(100), True) == D(200)
    assert dash.unattributed_of(D(1000), D(700), D(100), False) is None  # a dash, never 0
    assert dash.unattributed_of(None, D(0), D(0), True) == D(0)


# ---- verifier round 2 (F1-F4, F7) -------------------------------------------------------------


def _refund_view(cancelled_complete):
    """GMV 1000, cancelled 100 stated, pending 300, refund 100, delivered 600 (F1)."""
    pairs = [
        _pair("d1", 600, 3, 100),
        _pair("t1", 300, 3, status=OrderStatus.IN_TRANSIT),
        _pair("r1", 100, 3, status=OrderStatus.RETURNED),
    ]
    v = _bridge_view(pairs, 1000, (100, 1), returned=None)
    v.metrics.cancelled_complete = cancelled_complete
    return v


def test_the_refund_row_is_a_dash_while_cancelled_is_partial_and_unchanged_when_full():
    full = profit_bridge(_refund_view(True))
    assert full.derived_unknown is False and full.refund_gmv is not None
    part = profit_bridge(_refund_view(False))
    assert part.derived_unknown is True
    assert part.refund_gmv is None  # allocated from GMV less a partial cancelled: a dash
    assert (part.lost_gmv, part.paid_success) == (100, None)  # the cancelled row stays partial


def _two_day_lines():
    from tests.unit.test_r1_dec_ads_cancel import _line

    def view(*orders):
        return SimpleNamespace(
            pairs=[(_line(o, "A", 100), None) for o in orders],
            line_orders=len(orders),
            sale_line_orders=len(orders),
        )

    return view


def test_product_gmv_is_the_same_live_and_stored_on_a_partial_window():
    """Day 1 states cancelled 20, day 2 has no key: the window is partial (1/2). Live scales the
    window with the partial sum (200 - 20); stored adds the two day rows (80 + 100): both 180."""
    view = _two_day_lines()
    live = dash._splits(view("o1", "o2"), D(200), 2, None, D(20))[0]["A"].gmv
    day1 = dash._splits(view("o1"), D(100), 1, None, D(20))[0]["A"].gmv
    day2 = dash._splits(view("o2"), D(100), 1, None, D(0))[0]["A"].gmv
    assert (live, day1 + day2) == (D(180), D(180))


def _rest():
    return tq.ProductRow("shop", "Shop", tq.Figures(gmv=1000.0, orders=10), tq.Figures())


def test_an_unknown_period_dashes_the_rest_even_when_both_cancelled_pairs_are_zero():
    got = with_cancelled_row(_rest(), (0.0, 0.0), (0.0, 0.0), now_complete=False, now_unknown=True)
    assert [(r.now.gmv, r.now.orders) for r in got] == [(None, None)]  # no cancelled row, a dash
    clean = with_cancelled_row(_rest(), (0.0, 0.0), (0.0, 0.0))
    assert [(r.now.gmv, r.now.orders) for r in clean] == [(1000.0, 10.0)]  # full zero: untouched


def test_an_unknown_period_never_renders_as_a_zero_cancelled_row():
    got = with_cancelled_row(
        _rest(), (0.0, 0.0), (50.0, 1.0), now_complete=False, now_unknown=True, prev_complete=True
    )
    assert (got[0].now.gmv, got[0].now.orders) == (None, None)  # unknown, not 0
    assert (got[0].prev.gmv, got[0].prev.orders) == (50.0, 1.0)
    assert (got[1].now.gmv, got[1].now.orders) == (None, None)


def test_the_exact_period_branch_keeps_the_day_coverage(monkeypatch):
    import asyncio

    from juli_backend.services.shopee_analytics import loaders
    from juli_backend.services.shopee_analytics.windows import Window

    days = [_day(d, cancelled_sales=10 * d, cancelled_orders=d) for d in (1, 2, 3)]
    period = SimpleNamespace(
        period_start=date(2026, 11, 1), period_end=date(2026, 11, 5), gmv=500, orders=5
    )

    class Daily:
        def __init__(self, _s):
            pass

        async def window(self, *a, **k):
            return days

    class Period:
        def __init__(self, _s):
            pass

        async def overlapping(self, *a, **k):
            return [period]

    monkeypatch.setattr(loaders, "PlatformDailyMetricsRepo", Daily)
    monkeypatch.setattr(loaders, "PlatformPeriodMetricsRepo", Period)
    got = asyncio.run(
        loaders.load_shop_totals(None, None, Window(date(2026, 11, 1), date(2026, 11, 5)))
    )
    assert got.basis == "period"
    assert (got.cancelled_gmv, got.cancelled_orders) == (D(60), 6)
    assert got.outcome_days["cancelled_gmv"] == (3, 3)
    assert got.outcome_days["returned_gmv"] == (0, 3) and got.returned_gmv is None


def test_returned_coverage_is_data_next_to_the_cancelled_one():
    assert dash.cancelled_coverage((3, 5), False) == {"days_with": 3, "days": 5, "share": 0.6}
    assert dash.outcome_days_of(
        {"returned_gmv": (2, 5), "returned_orders": (4, 5)}, "returned"
    ) == (
        2,
        5,
    )
    assert dash.outcome_days_of({}, "returned") is None  # not tracked = full
