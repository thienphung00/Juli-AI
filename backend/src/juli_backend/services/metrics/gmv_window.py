"""THE shop GMV / đơn of a window (helper ``gmv_window``, M185 one-GMV rule).

The window's GMV is the sum over its days of the day GMV:

- a day with a Seller Centre confirmed figure (``loaders.order_day`` gives one) takes it;
- else, when the order lines speak for that day (the export's span, or a day that has lines),
  the day's line GMV on the same basis as Seller Centre confirmed ("Doanh số" holds the orders
  cancelled later, M224): the sale lines (:func:`counts_in_sales`: cancelled included, a refund
  status is no sale). A covered day with no such line is a stated 0;
- else the day is unknown, and so is the window (``None``): a partial sum is never shown as the
  whole.

đơn follows the same per-day choice (Seller Centre orders, else the distinct orders of the
day's fallback lines). The profit bridge subtracts the cancelled part once on either basis.
The dashboard (``shopee_analytics.compute``), the profit gate (through the shop GMV it is given)
and the post-deploy oracle (``fasttrack/bin/live_check.py``) all call this, so there is one rule.
Unpaid orders cannot be told apart in the stored line statuses ("Chờ thanh toán" maps to
in_transit): that filter is an open owner question, not guessed here.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import date, timedelta
from decimal import Decimal
from typing import Protocol

from juli_backend.core.money import ZERO
from juli_backend.services.shopee_profit.order_profit import counts_in_sales

#: basis of the window figure
SELLER_CENTRE = "seller_centre"  # every day from Seller Centre
MIXED = "mixed"  # some days Seller Centre, the others from the lines
LINES = "lines"  # every day from the lines
UNKNOWN = "unknown"  # at least one day has neither


class SaleLine(Protocol):
    """What the fallback reads of an order line (``OrderLine`` or a stored row)."""

    @property
    def order_date(self) -> date: ...
    @property
    def order_id(self) -> str: ...
    @property
    def order_value(self) -> Decimal: ...


@dataclass(frozen=True)
class DayFigure:
    gmv: Decimal
    orders: Decimal


@dataclass(frozen=True)
class GmvWindow:
    gmv: Decimal | None
    orders: Decimal | None
    seller_centre_days: tuple[date, ...] = ()
    line_days: tuple[date, ...] = ()
    missing_days: tuple[date, ...] = ()
    by_day: dict[date, DayFigure] = field(default_factory=dict)

    @property
    def basis(self) -> str:
        if self.missing_days:
            return UNKNOWN
        if not self.line_days:
            return SELLER_CENTRE
        return LINES if not self.seller_centre_days else MIXED


def fallback_day_figures(lines: Iterable[SaleLine]) -> dict[date, DayFigure]:
    """Per order day: the GMV (``order_value``) and distinct orders of the lines that stand in for
    a day without Seller Centre totals (sale lines, cancelled included). Any line-like object with
    ``order_date``, ``order_id``, ``order_value`` and, read by the status rule, ``status``."""
    gmv: dict[date, Decimal] = {}
    orders: dict[date, set[str]] = {}
    for ln in lines:
        if not counts_in_sales(ln):
            continue
        day = ln.order_date
        gmv[day] = gmv.get(day, ZERO) + Decimal(str(ln.order_value))
        orders.setdefault(day, set()).add(str(ln.order_id))
    return {d: DayFigure(gmv[d], Decimal(len(orders[d]))) for d in gmv}


def gmv_window(
    days: Sequence[date],
    seller_centre: Mapping[date, DayFigure],
    lines: Mapping[date, DayFigure],
    line_cover: Iterable[date],
) -> GmvWindow:
    """The window's GMV / đơn by the one rule (module doc). ``seller_centre`` holds only the days
    ``order_day`` gave a figure; ``lines`` the fallback figures per day
    (:func:`fallback_day_figures`); ``line_cover`` the days the order lines speak for."""
    cover = set(line_cover) | set(lines)
    sc: list[date] = []
    ln: list[date] = []
    missing: list[date] = []
    picked: dict[date, DayFigure] = {}
    for d in days:
        if d in seller_centre:
            sc.append(d)
            picked[d] = seller_centre[d]
        elif d in cover:
            ln.append(d)
            picked[d] = lines.get(d, DayFigure(ZERO, ZERO))
        else:
            missing.append(d)
    if missing:
        return GmvWindow(None, None, tuple(sc), tuple(ln), tuple(missing), picked)
    gmv = sum((f.gmv for f in picked.values()), ZERO)
    orders = sum((f.orders for f in picked.values()), ZERO)
    return GmvWindow(gmv, orders, tuple(sc), tuple(ln), (), picked)


def span_days(start: date, end: date) -> list[date]:
    """Every day from ``start`` to ``end`` (both included); empty when ``end < start``."""
    return [start + timedelta(days=i) for i in range((end - start).days + 1)]
