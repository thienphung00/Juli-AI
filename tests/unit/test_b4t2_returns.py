"""Batch 4 T2 (returns / refunds / ONE cancelled formula), rows T2-3 .. T2-6. Synthetic numbers
only, no DB: pure functions over made-up rows."""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from types import SimpleNamespace

from juli_backend.services.analytics_agent.registry_reads import order_outcomes
from juli_backend.services.exports import tong_quan_xlsx as tq
from juli_backend.services.exports.profit_bridge import profit_bridge, returned_total
from juli_backend.services.ingest.mapping import _SHOP_OVERVIEW_KPIS, _split
from juli_backend.services.ingest.schemas import ShopeeShopOverviewRow
from juli_backend.services.metrics.components import Resolved, resolve_cancelled, resolve_refund
from juli_backend.services.metrics.compute import evaluate
from juli_backend.services.metrics.registry import METRICS, source_label
from juli_backend.services.shopee_analytics import metrics as dash
from juli_backend.services.shopee_analytics.loaders import cancel_rate_of, day_outcome_totals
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


def test_a_day_without_the_cancelled_key_sends_the_window_to_the_flagged_fallback():
    got = day_outcome_totals([_day(1, cancelled_sales=100_000, cancelled_orders=2), _day(2)])
    assert got["cancelled_gmv"] is None and got["cancelled_orders"] is None
    assert day_outcome_totals([_day(1), _day(2)])["returned_gmv"] is None  # never 0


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
    assert resolve_refund(D(0), None) is None  # a stated 0 total is unpopulated, not a known 0
    assert resolve_refund(D(0), D(9)) == D(9)
    assert resolve_refund(D(5), None) == D(5)
    assert resolve_refund(None, D(9)) == D(9)


def _dash_view(totals, pairs):
    return SimpleNamespace(pairs=pairs, data=SimpleNamespace(totals=totals))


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
    return SimpleNamespace(pairs=pairs, line_orders=2)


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
    return SimpleNamespace(
        profit=sp,
        pairs=pairs,
        metrics=SimpleNamespace(
            gmv=D(gmv), orders=3, cancelled_gmv=D(cancelled[0]), cancelled_orders=cancelled[1]
        ),
        data=SimpleNamespace(
            ads_daily=SimpleNamespace(spend_by_day={}),
            totals=SimpleNamespace(basis="daily", returned_gmv=returned),
        ),
        ads=SimpleNamespace(known_spend=D(0)),
        coverage=None,
        gmv_from_totals=True,
    )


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


def test_day_totals_of_zero_and_no_refund_line_is_a_dash_not_a_zero():
    pairs = [_pair("d1", 900_000, 3, 300_000)]
    b = profit_bridge(_bridge_view(pairs, 900_000, (0, 0), returned=D(0)))
    assert b.refund_gmv is None
    assert returned_total(_bridge_view(pairs, 900_000, (0, 0), returned=D(0))) is None
