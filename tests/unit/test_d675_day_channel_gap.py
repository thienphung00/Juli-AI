"""D675 (amends D581): the Theo ngày sheet's "Chênh lệch phân bổ kênh" row.

A day keeps its clamp (``collect.day_channels``: TTLK kept, Quảng cáo gives way, no negative
cell), while the period (Theo kênh) is partitioned once. One row after the days carries, per
channel, the period split less the days' sum, with the reason as its note, so the days plus that
row equal the period split exactly; the GMV total does not change. No clamp: no row.
"""

from __future__ import annotations

from datetime import date

from juli_backend.domains.exports.services import collect
from juli_backend.domains.exports.services import tong_quan_xlsx as tq

NOTE = "Báo cáo quảng cáo tính đơn theo ngày nhấp; vài ngày vượt GMV của ngày đó"  # D675
CHANNEL_COLS = {key: 2 + i for i, key in enumerate(tq.CHANNELS)}


def _day(n, total, by):
    return tq.DayRow(
        date(2026, 11, n), by, {"organic": None, "ads": None, "affiliate": None}, 0.0, 0.0, 0.0,
        1_000.0, total_gmv=total, total_orders=1.0,
    )  # fmt: skip


def _data(raw):
    """``raw`` = (day, day GMV, organic, ads report GMV, TTLK) as the funnel reads them; the days
    go through collect's own day clamp, the period through collect's own partition."""
    days = [
        _day(n, total, collect.day_channels({"organic": o, "ads": a, "affiliate": f}, total))
        for n, total, o, a, f in raw
    ]
    gmv = sum(t for _, t, *_ in raw)
    ch = {
        "organic": tq.Channel(gmv=sum(o for *_, o, _, _ in raw)),
        "ads": tq.Channel(gmv=sum(a for *_, a, _ in raw)),
        "affiliate": tq.Channel(gmv=sum(f for *_, f in raw)),
    }
    period = collect.partition(
        tq.Figures(channels=ch, gmv=gmv, orders=float(len(raw)), profit=1_000.0 * len(raw),
                   ads_cost=0.0, aff_cost=0.0, offer_cost=0.0)
    )  # fmt: skip
    return tq.TongQuanData(
        shop_name="s", start=date(2026, 11, 2), end=date(2026, 11, 5),
        prev_start=date(2026, 10, 29), prev_end=date(2026, 11, 1), now=period, prev=tq.Figures(),
        days=days,
    )  # fmt: skip


#: sample-shaped: days 2 and 4 clamp (the ads report credits orders to the click day and counts
#: orders Shopee's day total leaves out); days 3 and 5 do not
CLAMPED = [
    (2, 80_000, 40_000.0, 80_000, 40_000),
    (3, 100_000, 10_000.0, 30_000, 0.0),
    (4, 50_000, 0.0, 70_000, 0.0),
    (5, 120_000, 100_000.0, 20_000, 0.0),
]
QUIET = [
    (2, 80_000, 40_000.0, 40_000, 0.0),
    (3, 100_000, 70_000.0, 30_000, 0.0),
]


def _labels(ws):
    return {ws.cell(r, 1).value: r for r in range(tq.DAY_FIRST, ws.max_row + 1)}


def test_days_plus_the_gap_row_equal_the_period_split_per_channel():
    data = _data(CLAMPED)
    ws = tq.build(data)[tq.SHEET_DAY]
    labels = _labels(ws)
    gap = labels[tq.DAY_SPLIT_LABEL]
    days = range(tq.DAY_FIRST, tq.DAY_FIRST + len(data.days))
    for key, c in CHANNEL_COLS.items():
        assert all((ws.cell(r, c).value or 0) >= 0 for r in days)  # no negative day cell
        got = sum(ws.cell(r, c).value or 0 for r in days) + (ws.cell(gap, c).value or 0)
        assert got == data.now.channel(key).gmv, key
    assert ws.cell(gap, 3).value != 0  # the clamped Quảng cáo is what moved
    assert ws.cell(gap, 9).value == tq.DAY_SPLIT_NOTE
    assert tq.DAY_SPLIT_NOTE == NOTE
    # the GMV total is unchanged: the row only moves GMV between channels
    assert ws.cell(gap, 5).value is None
    assert sum(ws.cell(gap, c).value or 0 for c in CHANNEL_COLS.values()) == 0
    assert sum(ws.cell(r, 5).value for r in days) == data.now.gmv
    # the gap row is the channels' only reconciliation: the rest row holds no channel cell
    rest = labels.get(tq.DAY_REST_LABEL)
    assert rest is None or all(ws.cell(rest, c).value is None for c in CHANNEL_COLS.values())


def test_no_clamped_day_no_gap_row():
    ws = tq.build(_data(QUIET))[tq.SHEET_DAY]
    assert tq.DAY_SPLIT_LABEL not in _labels(ws)
