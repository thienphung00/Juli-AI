"""Chi phí marketing and its parts (Quảng cáo, Tiếp thị liên kết, Ưu đãi): when a figure is unknown
and when it is truly 0. The one rule of the Tổng quan screen (``channel_split``) and of the Tổng
quan workbook (``services/exports``); the sum itself is the registry's ``cost_marketing``.

- A part nobody stated is unknown, and so is Chi phí marketing with an unknown part (never the sum
  of the known parts).
- Ads that were not read are unknown, never the 0 of an empty sum (:func:`read_ads_cost`).
- True zeros only (:func:`true_zero_costs`): a shop that runs no ads over the periods read = ads 0;
  order lines with no affiliate mark = commission 0; a scope known to have had no order = commission
  and ưu đãi 0.

Pure: no database, no clock.
"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import timedelta
from decimal import Decimal
from typing import Any, TypeVar

from juli_backend.services.metrics.compute import _Context
from juli_backend.services.shopee_analytics.compute import PeriodView
from juli_backend.services.shopee_analytics.funnel import FunnelRows
from juli_backend.services.shopee_analytics.shared import order_data_days

Money = TypeVar("Money", float, Decimal)
Pairs = Sequence[tuple[Any, Any]]


def marketing_cost(
    ads: float | Decimal | None,
    affiliate: float | Decimal | None,
    offers: float | Decimal | None,
) -> Decimal | None:
    """Registry ``cost_marketing`` over a scope's three shown figures: ``None`` when any of them is
    unknown."""
    ctx = _Context({}, None, {})
    for metric, value in (
        ("cost_ads", ads),
        ("cost_affiliate", affiliate),
        ("cost_offers", offers),
    ):
        ctx.memo[metric] = None if value is None else Decimal(str(value))
    got = ctx.ref("cost_marketing")
    return got if isinstance(got, Decimal) else None


def read_ads_cost(view: PeriodView, spend: Decimal | None) -> Decimal | None:
    """``spend`` (the shop's or one product's), or ``None`` when the window has no ad-cost data at
    all (``AdsAllocation.known_spend``): a sum over nothing is not a spend of 0."""
    return None if view.ads.known_spend is None else spend


def runs_no_ads(*periods: tuple[PeriodView | None, FunnelRows | None]) -> bool:
    """No period read has an ad cost or an ad figure of any kind: the shop runs no ads. The first
    period is the window shown: when its order data is unknown (``PeriodView.window_gmv_unknown``:
    no Seller Centre day and order lines that do not cover the window, D610) "no ads" is not a
    fact there, and the ads stay missing, never 0 (GAP-live-sparse-shop-missing-as-zero)."""
    shown = periods[0][0] if periods else None
    if shown is not None and shown.window_gmv_unknown:
        return False
    return all(
        view.ads.known_spend is None
        and view.data.ads_daily.days_covered == 0
        and all(
            v is None
            for r in rows.sources
            for v in (r.ads_views, r.ads_clicks, r.ads_orders, r.ads_gmv, r.ads_spend)
        )
        for view, rows in periods
        if view is not None and rows is not None
    )


def product_without_order(view: PeriodView, rows: FunnelRows, product_id: str) -> bool:
    """The product had no order in a window the order data covers: no order line, no order on its
    stored days and none in Shopee's product totals of a period inside the window. Its order costs
    (affiliate, ưu đãi) are then a true 0, as on a quiet day."""
    if any(ln.product_id == product_id for ln, _ in view.pairs):
        return False
    covered = order_data_days(view)
    start, n = view.window.start, view.window.days
    if covered is not None and any(start + timedelta(days=k) not in covered for k in range(n)):
        return False
    flows = view.data.product_flows
    inside = flows.totals_basis.basis in ("exact", "contained")  # its orders are the window's
    if inside and flows.totals.get(product_id, (0, 0))[1] > 0:
        return False  # Shopee counts orders whose lines never arrived: unread, not none
    return not any(d.orders for d in rows.product_days if d.item_id == product_id)


def true_zero_costs(
    ads: Money | None,
    affiliate: Money | None,
    offers: Money | None,
    pairs: Pairs,
    *,
    zero: Money,
    no_ads: bool = False,
    quiet: bool = False,
) -> tuple[Money | None, Money | None, Money | None]:
    """``(ads, affiliate, offers)`` of a scope with ``zero`` where an unstated cost is truly 0.
    ``pairs`` = the scope's order lines; ``no_ads`` = the shop runs no ads (:func:`runs_no_ads`);
    ``quiet`` = the scope is known to have had no order (it counts only with no order line).

    The commission is unstated when no affiliate line is in the profit basis: order lines carrying
    no affiliate mark mean there is none; a marked line keeps it unknown. Every other unknown cost
    stays unknown."""
    no_order = quiet and not pairs
    no_commission = no_order or (bool(pairs) and not any(ln.affiliate for ln, _ in pairs))
    if ads is None and no_ads:
        ads = zero
    if affiliate is None and no_commission:
        affiliate = zero
    if offers is None and no_order:
        offers = zero
    return ads, affiliate, offers
