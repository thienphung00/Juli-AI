"""b1202-calc: the Tổng quan export's numbers add up inside the workbook.

- "Lợi nhuận" bridge: every line under the GMV is on the headline's basis, so GMV − the lines
  = Doanh thu đơn thành công on every window. Shopee's shop total holds an order cancelled after
  confirmation but not one cancelled before it; the order file lists both. Subtracting the order
  file's cancelled value from Shopee's total takes the pre-confirmation ones out twice.
- "Theo ngày": each day's Organic + Quảng cáo + TTLK = the day's GMV, the columns sum to Theo kênh,
  a day's commission outside the profit basis is the 0 the period counts, and the days' profit /
  marketing add up to Tổng quan's through one "not split by day" row.

Synthetic, made-up figures only.
"""

from __future__ import annotations

from dataclasses import replace
from datetime import date
from decimal import Decimal
from types import SimpleNamespace

import pytest

from juli_backend.services.exports import collect
from juli_backend.services.exports import tong_quan_xlsx as tq
from juli_backend.services.exports.profit_bridge import profit_bridge
from juli_backend.services.shopee_analytics.metrics import cancelled_share
from juli_backend.services.shopee_profit.order_profit import OrderStatus
from juli_backend.services.shopee_profit.shop_profit import AdCampaign, shop_profit
from tests.unit.test_c1_in_transit_ads import ZERO, _pair

# ----------------------------------------------------------------------------- the bridge


def _paid(pair, buyer_paid):
    ln, pb = pair
    return ln, replace(pb, buyer_paid=Decimal(buyer_paid), voucher=pb.list_value - buyer_paid)


def _bridge_view(pairs, gmv, *, cancelled_scale=None, cancelled=None):
    """A Shopee-total headline (``gmv``) over ``pairs``; the cancelled-after-confirmation share
    is the metrics layer's own figure (``cancelled_share`` with the window's scale)."""
    sale_value = sum((ln.order_value for ln, _ in pairs if ln.status is not None), ZERO)
    scale = Decimal(gmv) / sale_value if cancelled_scale is None else cancelled_scale
    # batch-1204 T2: the registry's ONE cancelled figure; a test may hand in Shopee's own day total
    cancelled = cancelled_share(pairs, scale) if cancelled is None else cancelled
    sp = shop_profit(pairs, campaigns=[AdCampaign("c", ZERO)], product_ad_spend={})
    view = SimpleNamespace(
        profit=sp,
        pairs=pairs,
        metrics=SimpleNamespace(
            gmv=Decimal(gmv), orders=3, cancelled_gmv=cancelled[0], cancelled_orders=cancelled[1]
        ),
        data=SimpleNamespace(
            ads_daily=SimpleNamespace(spend_by_day={}),
            totals=SimpleNamespace(basis="daily"),
            stored=None,  # a line-only window: no stored gold days (R3 gold_window keeps lines)
        ),
        ads=SimpleNamespace(known_spend=Decimal(0)),
        coverage=None,
        gmv_from_totals=True,
    )
    # a PeriodView's ``metrics`` (the exports' shim) IS its ``window_totals``: one object
    view.window_totals = view.metrics
    return view


def _sheet_rows(b):
    data = tq.TongQuanData(
        shop_name="s", start=date(2026, 11, 2), end=date(2026, 11, 8),
        prev_start=date(2026, 10, 26), prev_end=date(2026, 11, 1),
        now=tq.Figures(gmv=b.gmv), prev=tq.Figures(), bridge=b,
    )  # fmt: skip
    ws = tq.build(data)[tq.SHEET_PROFIT]
    return ws, {ws.cell(r, 1).value: r for r in range(1, ws.max_row + 1) if ws.cell(r, 1).value}


SUCCESS = "Doanh thu đơn thành công (khách trả, gồm VAT)"


@pytest.mark.parametrize("outside_day", [3, 4])
def test_bridge_adds_up_when_shopee_total_leaves_out_a_pre_confirmation_cancel(outside_day):
    """Delivered 900.000 (buyer paid 880.000), in transit 100.000, one order cancelled after
    confirmation (50.000, inside Shopee's total) and one before it (200.000, outside), on the
    same day or another. Shopee's day totals hold 880.000 + 100.000 + 50.000 and say 50.000 /
    1 order cancelled (batch-1204 T2: the registry's cancelled figure IS Shopee's own total). The
    cancelled row is that total: never the order file's 250.000 (taken out twice) nor the metrics
    layer's pro-rata share (206.000)."""
    pairs = [
        _paid(_pair("d1", 900_000, 3, 300_000), 880_000),
        _pair("t1", 100_000, 3, status=OrderStatus.IN_TRANSIT),
        _pair("c1", 50_000, 3, status=OrderStatus.CANCELLED),
        _pair("c2", 200_000, outside_day, status=OrderStatus.CANCELLED),
    ]
    view = _bridge_view(pairs, 1_030_000, cancelled=(Decimal(50_000), 1))
    b = profit_bridge(view)
    assert (b.lost_gmv, b.lost_orders) == (50_000, 1)
    # T8-7: no refund line and no returned total = refund unknown, so Doanh thu đơn thành công is
    # a dash (never GMV minus an assumed 0 refund); the rows above it stay
    assert (b.pending_gmv, b.paid_success, b.refund_gmv) == (100_000, None, None)
    ws, rows = _sheet_rows(b)
    last = rows[SUCCESS]
    # the delivered row is a dash, not a figure computed over the unknown refund
    assert ws.cell(last, 2).value == tq.DASH


def test_bridge_on_the_flagged_line_fallback_still_adds_up_in_whole_dong():
    """No Shopee cancelled total: the metrics layer's flagged line share, and the lines still add
    up in whole đồng."""
    pairs = [
        _paid(_pair("d1", 900_000, 3, 300_000), 880_000),
        _pair("t1", 100_000, 3, status=OrderStatus.IN_TRANSIT),
        _pair("c1", 50_000, 3, status=OrderStatus.CANCELLED),
        _pair("c2", 200_000, 4, status=OrderStatus.CANCELLED),
    ]
    view = _bridge_view(pairs, 1_030_000)
    b = profit_bridge(view)
    assert b.lost_gmv == float(view.metrics.cancelled_gmv)
    assert b.paid_success is None  # T8-7: the refund is unknown, so no delivered figure
    assert all(float(x).is_integer() for x in (b.lost_gmv, b.pending_gmv))


def test_bridge_keeps_the_order_figures_when_shopee_total_holds_every_order():
    """The window that tied before: Shopee's total = the buyer paid of every line (cancelled
    after confirmation and refunds included). The lines stay the order file's figures."""
    pairs = [
        _paid(_pair("d1", 600_000, 3, 200_000), 590_000),
        _pair("t1", 120_000, 3, status=OrderStatus.IN_TRANSIT),
        _pair("c1", 80_000, 4, status=OrderStatus.CANCELLED),
        _pair("r1", 70_000, 4, status=OrderStatus.REFUNDED_ACCEPTED),
    ]
    # per-day scale 1 on the cancelled day: the stored share is the line value
    view = _bridge_view(pairs, 860_000, cancelled_scale=Decimal(1))
    b = profit_bridge(view)
    assert (b.lost_gmv, b.pending_gmv, b.refund_gmv) == (80_000, 120_000, 70_000)
    assert b.refunds_in_gmv and b.paid_success == 590_000
    assert b.gmv - b.lost_gmv - b.pending_gmv - b.refund_gmv == b.paid_success


def test_bridge_on_the_sale_line_headline_ends_at_the_delivered_order_value():
    pairs = [
        _paid(_pair("d1", 500_000, 3, 100_000), 480_000),
        _pair("t1", 90_000, 3, status=OrderStatus.IN_TRANSIT),
        _pair("c1", 60_000, 4, status=OrderStatus.CANCELLED),
    ]
    view = _bridge_view(pairs, 650_000)
    view.gmv_from_totals = False
    b = profit_bridge(view)
    assert (b.lost_gmv, b.pending_gmv) == (60_000, 90_000)
    assert b.gmv - b.lost_gmv - b.pending_gmv == b.paid_success == 500_000


# ----------------------------------------------------------------------------- Theo ngày


def test_a_day_channels_add_up_to_its_gmv():
    """Real-shaped days: Organic counted beside an ads GMV equal to the day; ads + TTLK above a
    day whose Shopee total leaves a cancelled order out. TTLK (the order lines' own) is kept,
    Quảng cáo gives way, Organic is the rest, never negative."""
    g = collect.day_channels({"organic": 40_000, "ads": 80_000, "affiliate": 0.0}, 80_000)
    assert g == {"organic": 0.0, "ads": 80_000, "affiliate": 0.0}
    g = collect.day_channels({"organic": 0.0, "ads": 80_000, "affiliate": 40_000}, 80_000)
    assert g == {"organic": 0.0, "ads": 40_000, "affiliate": 40_000}
    g = collect.day_channels({"organic": 10_000, "ads": 30_000, "affiliate": 0.0}, 100_000)
    assert g == {"organic": 70_000, "ads": 30_000, "affiliate": 0.0}
    # unknown day total or ads: as they are
    raw = {"organic": 5.0, "ads": None, "affiliate": 1.0}
    assert collect.day_channels(raw, 100.0) == {"organic": 5.0, "ads": None, "affiliate": 1.0}
    assert collect.day_channels(raw, None) == raw


def _day(n, total, organic, ads, aff, profit=None, ads_cost=10_000.0):
    return tq.DayRow(
        date(2026, 11, n), {"organic": organic, "ads": ads, "affiliate": aff},
        {"organic": None, "ads": None, "affiliate": None}, ads_cost, 0.0, 0.0, profit,
        total_gmv=total, total_orders=1.0,
    )  # fmt: skip


def _period(gmv, organic, ads, aff, profit=None, ads_cost=None):
    ch = {k: tq.Channel(gmv=v) for k, v in zip(tq.CHANNELS, (organic, ads, aff), strict=True)}
    return tq.Figures(
        channels=ch, gmv=gmv, orders=3.0, profit=profit, ads_cost=ads_cost, aff_cost=0.0,
        offer_cost=0.0,
    )  # fmt: skip


def _sheet(days, now):
    data = tq.TongQuanData(
        shop_name="s", start=date(2026, 11, 2), end=date(2026, 11, 4),
        prev_start=date(2026, 10, 30), prev_end=date(2026, 11, 1), now=now, prev=tq.Figures(),
        days=days,
    )  # fmt: skip
    wb = tq.build(data)
    return wb[tq.SHEET_DAY], wb[tq.SHEET_CHANNEL]


def _value(ws, cell):
    """A cell's figure: a number, or a ``=SUM(Xa:Xb)`` of numbers (dash cells count 0)."""
    v = ws[cell].value
    if isinstance(v, str) and v.startswith("=SUM("):
        a, b = v[5:-1].split(":")
        c, lo, hi = a[0], int(a[1:]), int(b[1:])
        cells = (_value(ws, f"{c}{r}") for r in range(lo, hi + 1))
        return sum(x for x in cells if isinstance(x, int | float))
    return v


def _labels(ws):
    return {ws.cell(r, 1).value: r for r in range(tq.DAY_FIRST, ws.max_row + 1)}


#: day 2: ads 80.000 + TTLK 40.000 reported on an 80.000 day (the ads report counted an order
#: Shopee's total leaves out); day 3: 100.000 of which ads 30.000 (the funnel's own Organic
#: 10.000 beside it); day 4: ads only, no order. The period (Theo kênh, the screen's figure) is
#: partitioned once: Organic = 180.000 − 110.000 − 40.000 = 30.000.
def _real_shaped(profit3=9_000.0):
    raw = [
        (2, 80_000, 40_000.0, 80_000, 40_000, 5_000.0),
        (3, 100_000, 10_000.0, 30_000, 0.0, profit3),
        (4, 0.0, 0.0, 0.0, 0.0, None),
    ]
    days = []
    for n, total, org, ads, aff, profit in raw:
        g = collect.day_channels({"organic": org, "ads": ads, "affiliate": aff}, total)
        days.append(_day(n, total, g["organic"], g["ads"], g["affiliate"], profit))
    return days


def test_the_day_sheet_rows_add_up_and_its_columns_sum_to_theo_kenh():
    days = _real_shaped()
    now = _period(180_000, 30_000, 110_000, 40_000, profit=4_000, ads_cost=30_000)
    ws, ch = _sheet(days, now)
    for r in range(tq.DAY_FIRST, tq.DAY_FIRST + len(days)):
        assert sum(ws.cell(r, c).value for c in (2, 3, 4)) == ws.cell(r, 5).value
    labels = _labels(ws)
    total = labels["Tổng"]
    for i, key in enumerate(tq.CHANNELS):
        # Theo kênh keeps the period figure (the screen's); the day columns sum to it
        assert ch.cell(tq.CH_FIRST + i, 2).value == now.channel(key).gmv
        assert _value(ws, f"{tq.col(2 + i)}{total}") == now.channel(key).gmv
    assert _value(ws, f"E{total}") == now.gmv
    # the one row that carries what no day shows adds up too (its GMV is 0)
    rest = labels[tq.DAY_REST_LABEL]
    assert sum(ws.cell(rest, c).value or 0 for c in (2, 3, 4)) == (ws.cell(rest, 5).value or 0)


def test_dash_days_add_up_to_tong_quan_through_the_rest_row():
    """A day with a dash profit (ad-only, in-transit): the rest row carries what Tổng quan counts
    and no day shows, so the Tổng = Tổng quan's profit and marketing."""
    days = _real_shaped(profit3=None)
    now = _period(180_000, 30_000, 110_000, 40_000, profit=-2_000, ads_cost=30_000)
    ws, _ = _sheet(days, now)
    labels = _labels(ws)
    assert ws.cell(labels[tq.DAY_REST_LABEL], 8).value == -7_000  # -2.000 − 5.000
    total = labels["Tổng"]
    assert _value(ws, f"H{total}") == -2_000
    assert _value(ws, f"G{total}") == tq.cost_of(now)


def test_a_day_sheet_that_adds_up_has_no_rest_row():
    days = [_day(2, 80_000, 0.0, 40_000, 40_000, profit=5_000)]
    ws, _ = _sheet(days, _period(80_000, 0.0, 40_000, 40_000, 5_000, 10_000))
    assert tq.DAY_REST_LABEL not in _labels(ws)


def test_a_days_commission_outside_the_profit_basis_is_the_zero_the_period_counts():
    """The last day's only affiliate order is in transit: the period's commission (the delivered
    affiliate orders') holds 0 of it, so the day's commission is 0, not a dash."""
    d1 = _pair("a1", 100_000, 2, 60_000)
    d1 = (replace(d1[0], affiliate=True), replace(d1[1], commission=Decimal(5_000)))
    t1 = _pair("a2", 90_000, 3, status=OrderStatus.IN_TRANSIT)
    t1 = (replace(t1[0], affiliate=True), t1[1])
    view = SimpleNamespace(pairs=[d1, t1])
    assert collect._aff_cost_day(view, date(2026, 11, 2)) == 5_000
    assert collect._aff_cost_day(view, date(2026, 11, 3)) == 0.0
    # no affiliate order counted anywhere: unknown stays unknown
    assert collect._aff_cost_day(SimpleNamespace(pairs=[t1]), date(2026, 11, 3)) is None


def test_a_dash_marketing_day_the_period_counts_as_zero_keeps_the_tong():
    """A day's marketing is a dash but Tổng quan's marketing is the days' known sum: the Tổng is
    that sum, never a dash."""
    days = _real_shaped()
    days[2] = replace(days[2], ads_cost=None)
    now = _period(180_000, 30_000, 110_000, 40_000, profit=14_000, ads_cost=20_000)
    ws, _ = _sheet(days, now)
    total = _labels(ws)["Tổng"]
    assert _value(ws, f"G{total}") == tq.cost_of(now) == 20_000
