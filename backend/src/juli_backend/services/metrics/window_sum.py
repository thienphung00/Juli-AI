"""A window is the sum of its gold days (R3, D468b, D482 point 3): the one library function.

Every additive component of a window (GMV, đơn, ads, buyer-paid, each cost line, profit) is the
sum of the window's gold day rows (``shop_metrics_daily``), summed here and nowhere else; every
rate (AOV, the three margins, ROAS) is then evaluated by the registry from those summed
components (:func:`window_value`), never averaged and never stored. Before R3 the screens
recomputed a window from its order lines in one pass, which drifted from the stored days (a
window's contribution could sit thousands of dong away from the sum of its days,
R0-shope-overview C6).

Rules (each has a test in ``tests/unit/test_r3_window_sum.py``):

- Missing is not zero: a component no day states is ``None``; a day that does not state it is
  left out of its sum (the count of days with data is shown beside the figure, D469 D6).
- A day without order data (shop đơn NULL) is no day of the window (P100-A, B.17).
- Profit is ``None`` when no day of the window has a known-cost order (its orders' costs are all
  unknown): the ad spend of such days is a stated loss only beside known orders, never a profit.

Metric windows are named apart from the Connector read windows (D482, arch-check R0 X3):
:data:`METRIC_WINDOW_DAYS` (7 / 30 / 90, what a screen shows) is not
``ingest.freshness.CONNECTOR_READ_WINDOW_DAYS`` (30 / 60, how far back the Connector reads).
Pure: no database, no clock.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from decimal import Decimal

from juli_backend.core.money import ZERO
from juli_backend.services.metrics.compute import raw_value

#: the registry's metric windows, in days (``core.windows.PERIOD_KINDS``' fixed lengths). Not the
#: Connector read windows (``ingest.freshness.CONNECTOR_READ_WINDOW_DAYS``).
METRIC_WINDOW_DAYS: Mapping[str, int] = {"7d": 7, "30d": 30, "90d": 90}

#: the additive figures a gold day row states: registry component ids, plus the stored day
#: ``profit`` (a summable metric), ``buyer_paid_known`` and ``known_cost_gmv`` (the R1 gate's
#: numerator, ``detail.known_cost_gmv``)
DAY_COMPONENTS = (
    "gmv",
    "orders",
    "ads_spend",
    "profit",
    "net_revenue_known",
    "buyer_paid_known",
    "cogs",
    "packaging",
    "fees",
    "shipping_net",
    "affiliate_commission",
    "offer_promo",
    "offer_voucher",
    "offer_combo",
    "other_marketing",
    "known_cost_gmv",
)

Day = Mapping[str, Decimal | None]


def sum_days(days: Iterable[Day]) -> dict[str, Decimal | None]:
    """The window's components: per component the sum of the days that state it, ``None`` when
    none does. Days without order data (``orders`` None) are not in the window. ``profit`` is
    ``None`` when no day has a known-cost order (``net_revenue_known`` > 0)."""
    rows = [d for d in days if d.get("orders") is not None]
    out: dict[str, Decimal | None] = {}
    for comp in DAY_COMPONENTS:
        stated = [v for d in rows if (v := d.get(comp)) is not None]
        out[comp] = sum(stated, ZERO) if stated else None
    if not any((d.get("net_revenue_known") or ZERO) > 0 for d in rows):
        out["profit"] = None
    return out


def days_with_data(days: Iterable[Day]) -> int:
    """The count of days in the window with order data (``N/30 ngày có dữ liệu``)."""
    return sum(1 for d in days if d.get("orders") is not None)


def window_value(
    metric_id: str, components: Mapping[str, Decimal | None], **given: Decimal | None
) -> Decimal | None:
    """A registry metric of the window from its summed components (a rate is never averaged).
    ``given`` hands in a derived metric the caller already holds as a sum (``profit``)."""
    value = raw_value(metric_id, dict(components), given=given or None)
    return value if isinstance(value, Decimal) else None


__all__ = [
    "DAY_COMPONENTS",
    "METRIC_WINDOW_DAYS",
    "days_with_data",
    "sum_days",
    "window_value",
]
