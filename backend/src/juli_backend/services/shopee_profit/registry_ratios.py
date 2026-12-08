"""The ratios a tool or a card shows, evaluated by the metric registry (no formula here).

Each function names the registry id it answers and hands the registry its operands: components
as they are, a derived metric the caller already holds as a sum (``given``). Values are the
unrounded fractions / multiples (``raw_value``); the caller rounds for display once.
"""

from __future__ import annotations

from decimal import Decimal
from typing import Any

from juli_backend.services.metrics.compute import raw_value
from juli_backend.services.shopee_profit.money import pct_points


def _d(value: Any) -> Decimal | None:
    return None if value is None else Decimal(str(value))


def _read(
    metric_id: str, components: dict[str, Any], given: dict[str, Any] | None = None
) -> Decimal | None:
    out = raw_value(
        metric_id,
        {k: _d(v) for k, v in components.items()},
        given={k: _d(v) for k, v in (given or {}).items()},
    )
    return out if isinstance(out, Decimal) else None


def aov(gmv: Any, orders: Any) -> Decimal | None:
    """Registry ``aov`` = gmv / orders."""
    return _read("aov", {"gmv": gmv, "orders": orders})


def ctr(clicks: Any, views: Any) -> Decimal | None:
    """Registry ``ctr`` = clicks / views."""
    return _read("ctr", {"clicks": clicks, "views": views})


def ctor(orders: Any, clicks: Any) -> Decimal | None:
    """Registry ``ctor`` = orders / clicks."""
    return _read("ctor", {"orders": orders, "clicks": clicks})


def add_to_cart_rate(add_to_cart: Any, clicks: Any) -> Decimal | None:
    """Registry ``add_to_cart_rate`` = add_to_cart / clicks."""
    return _read("add_to_cart_rate", {"add_to_cart": add_to_cart, "clicks": clicks})


def orders_per_add_to_cart(orders: Any, add_to_cart: Any) -> Decimal | None:
    """Registry ``orders_per_add_to_cart`` = orders / add_to_cart."""
    return _read("orders_per_add_to_cart", {"orders": orders, "add_to_cart": add_to_cart})


def items_per_order(units: Any, orders: Any) -> Decimal | None:
    """Registry ``items_per_order`` = units / orders."""
    return _read("items_per_order", {"units": units, "orders": orders})


def refund_share(refund_gmv: Any, gmv: Any) -> Decimal | None:
    """Registry ``refund_share`` = refund_gmv / gmv."""
    return _read("refund_share", {"gmv": gmv}, {"refund_gmv": refund_gmv})


def margin(profit: Any, net_revenue_known: Any) -> Decimal | None:
    """Registry ``margin`` = profit / net_revenue_known (a fraction)."""
    return _read("margin", {"net_revenue_known": net_revenue_known}, {"profit": profit})


def margin_contribution(contribution: Any, net_revenue_known: Any) -> Decimal | None:
    """Registry ``margin_contribution`` = contribution / net_revenue_known (a fraction)."""
    return _read(
        "margin_contribution",
        {"net_revenue_known": net_revenue_known},
        {"contribution": contribution},
    )


def margin_points(profit: Any, net_revenue_known: Any, *, metric: str = "margin") -> float | None:
    """The margin a card or the dashboard shows: registry ``margin`` (or ``margin_contribution``)
    in percentage points, one decimal (half up, ``pct_points``). ``None`` for an unknown profit or
    a net revenue <= 0: never a GMV fallback."""
    if profit is None or net_revenue_known is None or Decimal(str(net_revenue_known)) <= 0:
        return None
    read = margin_contribution if metric == "margin_contribution" else margin
    pct = pct_points(read(profit, net_revenue_known))
    return None if pct is None else float(pct)


def margin_gross(gross_profit: Any, net_revenue_known: Any) -> Decimal | None:
    """Registry ``margin_gross`` = gross_profit / net_revenue_known (a fraction)."""
    return _read(
        "margin_gross", {"net_revenue_known": net_revenue_known}, {"gross_profit": gross_profit}
    )


def roi(profit: Any, cost_total: Any) -> Decimal | None:
    """Registry ``roi`` = profit / cost_total."""
    return _read("roi", {}, {"profit": profit, "cost_total": cost_total})


def break_even_roas(net_revenue_known: Any, contribution: Any) -> Decimal | None:
    """Registry ``roas_break_even`` = net_revenue_known / contribution; ``None`` when either is
    missing or the contribution is not positive (no break-even exists)."""
    if contribution is None or Decimal(str(contribution)) <= 0:
        return None
    return _read(
        "roas_break_even", {"net_revenue_known": net_revenue_known}, {"contribution": contribution}
    )


def roas_direct(ads_gmv_direct: Any, cost_ads: Any) -> Decimal | None:
    """Registry ``roas_direct`` = ads_gmv_direct / cost_ads."""
    return _read("roas_direct", {"ads_gmv_direct": ads_gmv_direct}, {"cost_ads": cost_ads})


def roas(ads_gmv_platform: Any, cost_ads: Any) -> Decimal | None:
    """Registry ``roas`` = ads_gmv_platform / cost_ads."""
    return _read("roas", {"ads_gmv_platform": ads_gmv_platform}, {"cost_ads": cost_ads})
