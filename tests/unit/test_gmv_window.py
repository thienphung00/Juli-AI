"""M185 one-GMV rule (``metrics.gmv_window``): per day Seller Centre confirmed, else the day's
sale lines (cancelled included, M224) when the lines speak for it, else unknown (the whole
window)."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from decimal import Decimal

from juli_backend.services.metrics.gmv_window import (
    LINES,
    MIXED,
    SELLER_CENTRE,
    UNKNOWN,
    DayFigure,
    fallback_day_figures,
    gmv_window,
    span_days,
)
from juli_backend.services.shopee_profit.order_profit import OrderStatus

D = Decimal
DAYS = span_days(date(2026, 12, 4), date(2026, 12, 7))


@dataclass(frozen=True)
class Line:
    order_id: str
    order_date: date
    order_value: Decimal
    status: OrderStatus | None = OrderStatus.DELIVERED


def sc(*days: date) -> dict[date, DayFigure]:
    return {d: DayFigure(D(100_000), D(2)) for d in days}


def test_every_day_seller_centre() -> None:
    got = gmv_window(DAYS, sc(*DAYS), {}, [])
    assert (got.gmv, got.orders, got.basis) == (D(400_000), D(8), SELLER_CENTRE)


def test_a_day_with_both_takes_seller_centre_never_the_lines() -> None:
    lines = fallback_day_figures([Line("o1", DAYS[0], D(999_000)), Line("o2", DAYS[3], D(30_000))])
    got = gmv_window(DAYS, sc(*DAYS[:3]), lines, DAYS)
    assert got.gmv == D(330_000)  # 3 SC days + the 4th day's line, never the 999,000 line
    assert got.orders == D(7)
    assert got.seller_centre_days == tuple(DAYS[:3])
    assert got.line_days == (DAYS[3],)
    assert got.basis == MIXED


def test_fallback_counts_sale_lines_cancelled_included_refunds_out() -> None:
    """M224: Seller Centre Doanh số holds the orders cancelled later, so the line day does too."""
    day = DAYS[0]
    lines = [
        Line("o1", day, D(50_000), OrderStatus.DELIVERED),
        Line("o1", day, D(10_000), OrderStatus.DELIVERED),  # same order, second line
        Line("o2", day, D(20_000), OrderStatus.IN_TRANSIT),
        Line("o3", day, D(40_000), OrderStatus.CANCELLED),
        Line("o4", day, D(70_000), OrderStatus.RETURNED),
        Line("o5", day, D(5_000), None),  # no status: counts
    ]
    assert fallback_day_figures(lines) == {day: DayFigure(D(125_000), D(4))}


def test_a_covered_day_without_lines_is_a_stated_zero() -> None:
    got = gmv_window(DAYS, sc(*DAYS[:3]), {}, DAYS)
    assert (got.gmv, got.orders, got.basis) == (D(300_000), D(6), MIXED)


def test_a_day_with_neither_makes_the_window_unknown_never_a_partial_sum() -> None:
    got = gmv_window(DAYS, sc(*DAYS[:3]), {}, DAYS[:3])
    assert (got.gmv, got.orders, got.basis) == (None, None, UNKNOWN)
    assert got.missing_days == (DAYS[3],)


def test_a_day_that_has_lines_is_covered_outside_the_export_span() -> None:
    lines = fallback_day_figures([Line("o1", DAYS[3], D(30_000))])
    got = gmv_window(DAYS, sc(*DAYS[:3]), lines, [])
    assert got.gmv == D(330_000)


def test_only_lines() -> None:
    lines = fallback_day_figures([Line("o1", DAYS[1], D(30_000))])
    got = gmv_window(DAYS, {}, lines, DAYS)
    assert (got.gmv, got.orders, got.basis) == (D(30_000), D(1), LINES)


def test_no_day_at_all_is_unknown() -> None:
    got = gmv_window(DAYS, {}, {}, [])
    assert got.gmv is None and got.missing_days == tuple(DAYS)
