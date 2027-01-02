"""Build the materialized metrics (P97 D85.2): the shop's day, its product rows and (P98 / ADR-122
d.3) the funnel per traffic source.

``rebuild_days`` recomputes whole days from the raw tables (order lines, daily totals, traffic,
ads) through the same ``compute_view`` the screens used to run per request, then upserts
``shopee_shop_metrics_daily`` and ``shopee_product_metrics_daily``. Idempotent: the same raw data
gives the same rows (rows are upserted on their natural key; a product that left a day is
zeroed, not deleted). The product rows of a day plus the ``__residual__`` row add up to the shop
row. ``after_ingest`` is the one hook the ingest gateway calls after a write; ``backfill_shop``
walks every day a shop has data (``scripts/backfill_shopee_metrics.py``).

Source rows (``shopee_source_metrics_daily``): six per scope and day (the shop, and each product
the daily item-traffic reader covered). Lượt xem / lượt nhấp are the traffic tables'; đơn and GMV
are the gold day row's, allocated over the sources with :func:`metrics.allocate` (each
source's own traffic-table count is its weight, the shortfall to the totals is the
``chenh_lech_nguon`` weight), so the sources add up to the shop / product row exactly. After a
rebuild the hook runs the daily check (:mod:`funnel_check`), which only logs.

P99: a day that stands on a longer Shopee period (product totals without order lines, or the
period traffic table) gets its share of that period (:mod:`period_spread`), never the period
total. ``rebuild_days`` loads the shop's daily series of each period once and passes the day's
spread to the pure ``day_rows``; the rows say so (product ``source`` = ``spread_period``, shop
``sources.product_splits`` / ``sources.product_traffic`` = ``spread_product_period``).
"""

from __future__ import annotations

import logging
import uuid
from collections import defaultdict
from collections.abc import Callable, Collection, Iterable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from operator import attrgetter
from typing import Any, cast

from sqlalchemy import delete, select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession

from juli_backend.core.observability import describe_error
from juli_backend.models.ingest import PlatformDailyMetric
from juli_backend.models.models import Shop
from juli_backend.models.shopee_metrics import (
    FUNNEL_SOURCES,
    RESIDUAL_ITEM,
    ProductChannelMetricsDaily,
    ShopChannelMetricsDaily,
    ShopeeProductMetricsDaily,
    ShopeeShopMetricsDaily,
    ShopeeSourceMetricsDaily,
)
from juli_backend.models.shopee_profit import (
    ShopeeAffiliateLine,
    ShopeeOrderIncome,
    ShopeeOrderLine,
)
from juli_backend.repositories import PlatformDailyMetricsRepo
from juli_backend.repositories.shopee_analytics import period_span_reads
from juli_backend.services.ingest import read_days
from juli_backend.services.kpi_cache.data_version import bump_after_commit
from juli_backend.services.metrics.allocation import channel_day
from juli_backend.services.metrics.registry import CHANNEL_ADS_GMV, CHANNEL_ADS_ORDERS
from juli_backend.services.shopee_analytics import (
    channel_split,
    funnel_check,
    loaders,
    period_spread,
    rules_view,
    service,
    stored,
    tiktok_days,
)
from juli_backend.services.shopee_analytics.channel_split import flagged_affiliate
from juli_backend.services.shopee_analytics.compute import PeriodView
from juli_backend.services.shopee_analytics.metrics import (
    SPLIT_PRODUCT_PERIOD,
    SPLIT_SPREAD_PERIOD,
    allocate,
    shop_metrics,
)
from juli_backend.services.shopee_analytics.period_spread import ShopDay, SpreadDay
from juli_backend.services.shopee_analytics.shared import shop_profit_raw
from juli_backend.services.shopee_analytics.stored import ORDER_TYPE, OUTCOME_FIGURES
from juli_backend.services.shopee_analytics.windows import Window
from juli_backend.services.shopee_profit import settled_fee_rates
from juli_backend.services.shopee_profit.flows import FLOW_ORDER, RESIDUAL_KEY, FlowTable
from juli_backend.services.shopee_profit.ladder import components_of
from juli_backend.services.shopee_profit.money import ZERO
from juli_backend.services.shopee_profit.order_profit import counts_in_product_sales
from juli_backend.services.shopee_profit.shop_profit import (
    COMPLETENESS_BASE_KEY,
    COMPLETENESS_DAYS_KEY,
    COMPLETENESS_KEPT_NET_KEY,
    DELIVERED_LINE_NET_KEY,
    day_completeness,
    delivered_line_net,
    known_cost_net_gmv,
    unknown_order_count,
)

logger = logging.getLogger(__name__)

#: version of the rule the stored rows are built with (``shop row detail.rows_v``). 2 (F7.10): the
#: stored profit is the unscaled known-cost profit (P100 B.5); 3 (decision #39): a product's
#: ad cost is the ads report by product (:mod:`product_ads`), ad-only days get a row; 4 (decision
#: #50): doanh thu thực subtracts only the shop voucher the seller bore (settlement); 5 (owners
#: #99 / #103): a product leaves out its cancelled lines, whose share is the shop row's
#: ``detail.cancelled_gmv`` / ``cancelled_orders``; 6 (owner #85/#94, 3a):
#: ``detail.known_cost_gmv``, the day's known-cost GMV the default period is chosen on; 7 (owner
#: 30/11, tag 4): ``detail.fee_rate`` stamp, and every stored day is rebuilt once so a late
#: settlement that arrived before the order-day rebuild existed heals its order's day; 8
#: (decision #163): the ads overlay takes the types when Shopee's ``all`` row is empty, what no
#: row states is NULL (never a 0 spend) and a type stored twice counts once; 9 (F15): a
#: product-day read by both item traffic readers counts once (``loaders.once_per_product_day``);
#: 10 (owner 02/12): the profit charges every day's ad spend, a day without a known-cost profit
#: stores ``-spend``; 11 (batch 2): fee / profit rules of the 04/12 deploy; 12 (batch 3, ads
#: resolver per campaign x product x day): a day's ad cost follows the resolver; 13 (batch 4):
#: absent ad spend is NULL not 0, unknown order status is NULL, unknown-status GMV leaves delivered
#: revenue, a lone-variation cost reaches an unresolved line; 14 (batch 1205-b): a day stores a
#: stated 0 for cancelled / returned (key present = covered) and the returned keys; 15 (batch 6):
#: a TikTok day with an unsettled delivered order gets a fee estimate from the shop's learned
#: settlement rates (``detail.fee_rate``), its profit gate reads the registry; 16 (batch 6
#: B6-12): a TikTok settlement's every fee item counts once (``fee_other`` is a fee, affiliate
#: keys are commission) and the learned rates cover ``fee_other``; 17 (batch 7 C1): a day stores
#: the ladder components (net_revenue_known, cogs, packaging, fees, shipping_net, offers,
#: affiliate commission) that were never written; 18 (batch 8 A2/A3): a day's per-ad-type split
#: adds up to its spend (residual type) and the Seller Centre line figures (line_gmv, line_orders,
#: aov_sc_net_gmv) leave a paid-then-cancelled order out; 19 (batch 8 rework): a day whose typed
#: rows exceed its total stores ``detail.typed_over_total``; 20 (D490): a TikTok day's headline
#: GMV / đơn / AOV are the order-line figures on every day (analytics no longer override); 21
#: (G3, owner 2026-12-20): a pack-unknown line keeps an assumed cost until the seller sets its
#: pack, per line; 22 (ETL-B8/B11, D663): product rows store the nine ladder components (the shop
#: row's rule, D662); 23 (w5-r5 GAP-channel-split-daily-writer, D684/D695): the day's channel cells
#: (``shop_channel_metrics_daily`` / ``product_channel_metrics_daily``) and gold ``affiliate_gmv``
#: (the flagged lines) are written. Bump it to rebuild every shop's stored days automatically
#: (:func:`rebuild_outdated`); 24 (GAP-known-cost-gmv-above-gmv, D747): a day stores the delivered
#: sale lines' net GMV and its terms of the line completeness (``detail.delivered_line_net``,
#: ``completeness_kept_net`` / ``completeness_base`` / ``completeness_days``, the last three 0 on
#: a day whose headline is the order lines), the two ratios of the profit gate; a window without
#: them keeps today's known / headline rule.
ROWS_VERSION = 24
#: the day's known-cost GMV (``shop_profit.known_cost_net_gmv``), the numerator of the gate share
KNOWN_COST_GMV_KEY = "known_cost_gmv"
ROWS_VERSION_KEY = "rows_v"
#: ``detail`` key: when (UTC ISO-8601) the day was first marked outdated; a good rebuild writes a
#: fresh detail without it (the Ops alert reads how long a day has stayed outdated)
OUTDATED_AT_KEY = "outdated_at"


def outcome_detail(totals: Any) -> dict[str, Any]:
    """B5-3: the day's Shopee-stated cancelled / returned figures as detail keys. A key is written
    whenever Shopee's day total states it, a stated 0 included (``"0"``): key present = covered;
    key absent = no Shopee total that day, never 0."""
    out: dict[str, Any] = {}
    for name in OUTCOME_FIGURES:
        got = getattr(totals, name, None)
        if got is not None:
            out[name] = got if name.endswith("orders") else str(got)
    return out


#: batch 9 (G4): the Connector 0.3.40 datasets (per programme, Flash Sale slot and product,
#: voucher) that no stored figure reads: the loaders the rebuild runs (``loaders``) never select
#: them, so a post of one rebuilds nothing. The guard test traces the datasets a rebuild reads and
#: fails when one of these becomes an input while it stays here.
NOT_STORED_INPUTS = frozenset(
    {
        "promotion_programme_daily",
        "flash_sale_slot_daily",
        "flash_sale_product_daily",
        "voucher_daily",
    }
)
#: ingest datasets that cannot change a day's shop or product numbers; ``ads_hourly``
#: (G2, optional, posted many times a day) never rebuilds a day: the daily ads datasets do
IGNORED_DATASETS = (
    frozenset({"market_search", "shop_health", "ads_change_log", "item_snapshot", "ads_hourly"})
    | NOT_STORED_INPUTS
)
#: the hook rebuilds at most this many of the newest days inline (the payload period, the days
#: of the orders it wrote, the days built with an older fee rate); the older ones are marked
#: outdated (:func:`rebuild_outdated` takes them the next day)
HOOK_MAX_DAYS = 45
#: tag 4 (owner #134): ``detail`` key of a day that has an order without a settlement, whose fee
#: estimate used the shop's learned phí dịch vụ rate (``loaders.service_rate``, from the newest
#: settlements): a new settlement moves the rate, so a day stamped with another rate is stale
FEE_RATE_KEY = "fee_rate"
#: ``rows_v`` of a day marked outdated (never a real version): the daily rebuild takes it
OUTDATED_MARK = 0
#: order refs per ``IN (...)`` read
REFS_PER_READ = 500
DAILY_DATASETS = ("shop_overview", "traffic_overview", "shop_traffic")
#: the source the "trong đó Quảng cáo" share sits on (ADR-122 d.3)
ADS_SOURCE = "the_san_pham_khac"
#: product x source rows only from the per-day item traffic reader (a period file is not a day)
ITEM_TRAFFIC_DAILY = "item_traffic_sources"
#: P101 W3: the platforms whose days are materialized (TikTok's from its canonical order lines
#: and A-34 analytics, :mod:`tiktok_days`). Data, not a platform check.
MATERIALIZED_PLATFORMS = stored.MATERIALIZED_PLATFORMS
#: period reports that change a stored day: the ads report by product is every product's ad cost
#: (decision #39), so an upload rebuilds the days it covers
PRODUCT_AD_DATASETS = frozenset({"ads_campaign_period"})
#: per-run day budget of :func:`rebuild_outdated` (newest days first): a 400-day shop is rebuilt
#: over several daily runs instead of one run that times out
OUTDATED_DAYS_PER_RUN = 90
#: the nightly rebuild's reach (TikTok revises its analytics; the re-read fills old days)
NIGHTLY_DAYS = 90


def _insert(session: AsyncSession) -> Any:
    if session.get_bind().dialect.name == "postgresql":
        from sqlalchemy.dialects.postgresql import insert as pg_insert

        return pg_insert
    from sqlalchemy.dialects.sqlite import insert as sqlite_insert

    return sqlite_insert


def _money(value: Decimal | None) -> Decimal | None:
    return None if value is None else value.quantize(Decimal("0.01"))


@dataclass
class DayRows:
    shop: dict[str, Any]
    products: list[dict[str, Any]]
    #: ``shopee_source_metrics_daily`` rows (shop rows have ``item_id`` None)
    sources: list[dict[str, Any]] = field(default_factory=list)
    #: GAP-channel-split-daily-writer: the day's ``shop_channel_metrics_daily`` cells and
    #: ``product_channel_metrics_daily`` cells (:func:`channel_cells`)
    channels: list[dict[str, Any]] = field(default_factory=list)
    product_channels: list[dict[str, Any]] = field(default_factory=list)


@dataclass(frozen=True)
class AdsDay:
    """The day's shop ads figures (``traffic_overview`` stream ``ads``, placed orders)."""

    views: int | None
    clicks: int | None
    orders: int | None
    gmv: Decimal | None
    spend: Decimal | None


@dataclass(frozen=True)
class SourceSplit:
    """One source of one scope: traffic-table views / clicks, allocated đơn / GMV / profit."""

    source: str
    views: int | None
    clicks: int | None
    orders: int
    gmv: Decimal
    profit: Decimal | None
    #: the source's own traffic-table đơn / GMV were changed to fit the totals
    scaled: bool


def split_sources(
    table: FlowTable | None,
    orders: int | None,
    gmv: Decimal | None,
    profit: Decimal | None,
) -> list[SourceSplit]:
    """Allocate a scope's totals over the six sources (ADR-122 d.3). Pure.

    Each flow's own traffic-table đơn (GMV) is its weight and the shortfall of the flows to the
    total is the residual's weight, so when Shopee assigns less than the total every flow keeps
    its own count and ``chenh_lech_nguon`` holds the rest; when it assigns more, the flows are
    scaled down and the residual is 0. The sources add up to ``orders`` / ``gmv`` / ``profit``
    exactly (whole đơn; GMV and profit to the đồng, any sub-đồng part on the residual). Profit is
    split like the allocated GMV; None stays None ("chưa tính"). Residual đơn whose GMV the flows
    already took weigh at the scope's AOV, so ``chenh_lech_nguon`` never holds 0đ đơn."""
    total_orders = Decimal(orders or 0)
    total_gmv = gmv if gmv is not None else ZERO
    own: dict[str, tuple[int | None, int | None, int, Decimal]] = {}
    for f in FLOW_ORDER:
        row = table.row(f.value) if table is not None else None
        own[f.value] = (
            (row.views, row.clicks, row.orders, row.gmv) if row else (None, None, 0, ZERO)
        )
    w_orders = {k: Decimal(max(v[2], 0)) for k, v in own.items()}
    w_gmv = {k: max(v[3], ZERO) for k, v in own.items()}
    w_orders[RESIDUAL_KEY] = max(total_orders - sum(w_orders.values(), ZERO), ZERO)
    w_gmv[RESIDUAL_KEY] = max(total_gmv - sum(w_gmv.values(), ZERO), ZERO)
    a_orders = allocate(total_orders, w_orders)
    if a_orders[RESIDUAL_KEY] > 0 and w_gmv[RESIDUAL_KEY] <= 0 and total_orders > 0:
        # đơn the sources leave out carry the scope's AOV, never 0đ (P99): the flows give way
        kept = (total_gmv * a_orders[RESIDUAL_KEY] / total_orders).quantize(Decimal(1))
        a_gmv = allocate(total_gmv - kept, {k: w_gmv[k] for k in own})
        a_gmv[RESIDUAL_KEY] = kept
    else:
        a_gmv = allocate(total_gmv, w_gmv)
    a_gmv[RESIDUAL_KEY] = total_gmv - sum((a_gmv[k] for k in own), ZERO)
    a_profit: dict[str, Decimal | None] = {k: None for k in FUNNEL_SOURCES}
    if profit is not None:
        weights = {k: a_gmv[k] for k in own if a_gmv[k] > 0}
        shares = allocate(profit, weights) if weights else {}
        a_profit = {k: shares.get(k, ZERO) for k in own}
        a_profit[RESIDUAL_KEY] = profit - sum(shares.values(), ZERO)
    out = [
        SourceSplit(
            k,
            v[0],
            v[1],
            int(a_orders[k]),
            a_gmv[k],
            a_profit[k],
            int(a_orders[k]) != v[2] or a_gmv[k] != v[3],
        )
        for k, v in own.items()
    ]
    out.append(
        SourceSplit(
            RESIDUAL_KEY,
            None,
            None,
            int(a_orders[RESIDUAL_KEY]),
            a_gmv[RESIDUAL_KEY],
            a_profit[RESIDUAL_KEY],
            False,
        )
    )
    return out


def source_rows(
    splits: list[SourceSplit],
    *,
    shop_id: uuid.UUID,
    day: date,
    item_id: str | None,
    ads: AdsDay | None,
) -> list[dict[str, Any]]:
    """The table rows of one scope's splits; the ads share goes on :data:`ADS_SOURCE` only."""
    rows: list[dict[str, Any]] = []
    for s in splits:
        a = ads if s.source == ADS_SOURCE else None
        rows.append(
            {
                "shop_id": shop_id,
                "day": day,
                "item_id": item_id,
                "source": s.source,
                "views": s.views,
                "clicks": s.clicks,
                "orders": s.orders,
                "gmv": _money(s.gmv),
                "profit": _money(s.profit),
                "ads_views": a.views if a else None,
                "ads_clicks": a.clicks if a else None,
                "ads_orders": a.orders if a else None,
                "ads_gmv": _money(a.gmv) if a else None,
                "ads_spend": _money(a.spend) if a else None,
                "scaled_to_totals": s.scaled,
            }
        )
    return rows


def _shop_table(view: PeriodView) -> FlowTable | None:
    if view.flows is None:
        return None
    if view.data.traffic.basis == "none" and view.data.product_flows.source != ITEM_TRAFFIC_DAILY:
        return None
    return view.flows.shop


def _funnel(rows: Any) -> tuple[int | None, int | None]:
    views = [r.views for r in rows if not r.is_residual and r.views is not None]
    clicks = [r.clicks for r in rows if not r.is_residual and r.clicks is not None]
    return (sum(views) if views else None, sum(clicks) if clicks else None)


def _ads_gmv(view: PeriodView) -> Decimal:
    """The ads GMV that goes with the day's ``ads_spend``: both from the one per-day figure
    (:func:`loaders.load_ad_days`), so the stored ROAS never divides one source's GMV by another's
    spend (P100 A.5)."""
    return view.data.ads_daily.gmv


#: D712: ``sources["gmv"]`` of a day whose shop_overview the marker distrusts
OVERVIEW_UNKNOWN = "overview_unknown"


def with_unknown_overview(rows: DayRows) -> DayRows:
    """D712 (narrows D708 ask 7): a day whose ``shop_overview`` S5's marker distrusts (a one-day
    Connector post before 0.3.54 stored the last hour only) is written with its overview figures
    unknown: gold ``gmv`` / ``orders`` / ``aov`` NULL, ``complete`` false, so every gold reader
    (windows, baselines, the anchor) treats it as a day without totals. The line figures stay.
    The channel cells that stand on the overview total (Organic, Quảng cáo) go too; TTLK (the
    flagged lines) stays."""
    shop = {**rows.shop, "gmv": None, "orders": None, "aov": None, "complete": False}
    shop["sources"] = {**(shop.get("sources") or {}), "gmv": OVERVIEW_UNKNOWN}
    channels = [c for c in rows.channels if c["channel"] == "affiliate"]
    return replace(rows, shop=shop, channels=channels)


def _no_order_day_profit(view: PeriodView, day: date) -> Decimal | None:
    """A stored day without a known-cost profit (no order, orders cancelled, in transit or
    without costs, order data missing) stores ``-spend``: the window headline charges every day's
    ad spend (owner 02/12), so the days sum to it. A day without spend stays None."""
    spent = view.data.ads_daily.spend_by_day.get(day, ZERO)
    return -spent.quantize(Decimal(1)) if spent > 0 else None


def _completeness_detail(
    view: PeriodView, *, headline_gmv: Decimal | None, from_totals: bool
) -> dict[str, str]:
    """The day's terms of the gate's line completeness (``shop_profit.day_completeness``), 0 on a
    day whose headline is not Seller Centre's total (``from_totals`` False)."""
    kept, base, days = day_completeness(
        view.pairs,
        checkable=from_totals,
        headline_gmv=headline_gmv,
        cancelled_gmv=getattr(view.data.totals, "cancelled_gmv", None),
    )
    return {
        COMPLETENESS_KEPT_NET_KEY: str(_money(kept)),
        COMPLETENESS_BASE_KEY: str(_money(base)),
        COMPLETENESS_DAYS_KEY: str(days),
    }


def day_rows(
    view: PeriodView,
    shop_id: uuid.UUID,
    day: date,
    traffic_tag: str,
    ads: AdsDay | None = None,
    spread: Mapping[str, SpreadDay] | None = None,
) -> DayRows:
    """The rows of one day from its (one-day) view. Pure. ``spread`` = each product's share of
    the longer Shopee period the day stands on (:func:`period_spread.day_spread`)."""
    spread = spread or {}
    m = shop_metrics(view, spread=spread)
    traffic_spread = {i: s for i, s in spread.items() if s.traffic_period is not None}
    p = view.profit
    ad_source = view.data.ads_daily.source_by_day.get(day)
    # T5: a covered day whose source states no cost has unknown spend: NULL, never 0
    spend_known = day in view.data.ads_daily.spend_by_day
    # P100 B.2: a day is complete when Shopee posted its daily totals (shop_overview); a day
    # without traffic_overview keeps views / clicks None, it no longer holds the window back
    complete = view.data.totals.basis == "daily"
    sources = {
        "gmv": "shop_totals" if view.data.totals.basis == "daily" else "order_lines",
        "orders": "shop_totals" if view.data.totals.basis == "daily" else "order_lines",
        "views": traffic_tag,
        "product_clicks": traffic_tag,
        # P100 A.5: the day's ad spend names its own source (connector / daily_report /
        # period_spread); a day with none is NULL below, never 0
        "ads_spend": ad_source or "none",
        "profit": "order_lines",
    }
    if any(s.basis == SPLIT_SPREAD_PERIOD for s in m.splits.values()):
        sources["product_splits"] = SPLIT_SPREAD_PERIOD
    shop_views, shop_clicks = m.views, m.clicks
    if traffic_spread:
        sources["product_traffic"] = SPLIT_SPREAD_PERIOD
        if view.data.traffic.basis == "none":  # the shop table is the products' period flows
            v = [t.views for t in traffic_spread.values() if t.views is not None]
            c = [t.clicks for t in traffic_spread.values() if t.clicks is not None]
            shop_views, shop_clicks = (sum(v) if v else None), (sum(c) if c else None)
    covered = p.buyer_paid_covered
    # P100 B.5 / F7.10: the stored profit is the known-cost figure of the day, never scaled to
    # the shop totals: the one ``shop_profit_of`` the dashboard headline shows
    day_profit = shop_profit_raw(view).profit  # R1: stored raw, the readers gate
    if day_profit is None:
        day_profit = _no_order_day_profit(view, day)
    net_gmv = sum(
        (
            ln.order_value - ln.shop_voucher_share
            for ln, _ in view.pairs
            if counts_in_product_sales(ln)  # batch 8 A3: Seller Centre leaves cancelled out
        ),
        ZERO,
    )
    shop = {
        "shop_id": shop_id,
        "day": day,
        "order_type": ORDER_TYPE,
        "gmv": _money(m.gmv),
        "orders": m.orders,
        "aov": _money(m.aov),
        "units": m.units or None,
        "views": shop_views,
        "visitors": None,
        "product_clicks": shop_clicks,
        "ads_spend": _money(m.ad_spend) if ad_source and spend_known else None,
        "ads_gmv": _money(_ads_gmv(view)) if ad_source else None,
        "profit": _money(day_profit),
        "margin_profit": _money(p.covered_margin_profit),
        "buyer_paid_known": _money(covered),
        "cogs_coverage": None
        if not p.buyer_paid
        else (covered / p.buyer_paid).quantize(Decimal("0.0001")),
        "line_gmv": _money(m.line_gmv),
        "line_orders": m.line_orders,
        # batch 7 C1: the day's ladder components (registry ids, the known orders' sums), written
        # as the Tổng quan margins read them; a day with no known order stores 0, never NULL
        **{k: _money(v) for k, v in components_of(view.pairs).items()},
        # D684 / D696 rule 9: the stored affiliate GMV is the flagged lines'
        "affiliate_gmv": _money(flagged_affiliate(view.pairs)[0]),
        "sources": sources,
        "detail": {
            "aov_sc_net_gmv": None if not m.line_orders else str(net_gmv),
            "profit_partial": bool(m.profit_is_partial),
            **(
                {"typed_over_total": True}
                if day in view.data.ads_daily.typed_over_total_days
                else {}
            ),
            KNOWN_COST_GMV_KEY: str(_money(known_cost_net_gmv(view.pairs))),
            DELIVERED_LINE_NET_KEY: str(_money(delivered_line_net(view.pairs))),
            **_completeness_detail(
                view, headline_gmv=m.gmv, from_totals=sources["gmv"] == "shop_totals"
            ),
            ROWS_VERSION_KEY: ROWS_VERSION,
            **({"unknown_order_count": n} if (n := unknown_order_count(view.pairs)) else {}),
            **outcome_detail(view.data.totals),
        },
        "complete": complete,
    }
    products: list[dict[str, Any]] = []
    shop_profit = None if m.profit_is_partial else day_profit
    funnel = source_rows(
        split_sources(_shop_table(view), m.orders, m.gmv, shop_profit),
        shop_id=shop_id,
        day=day,
        item_id=None,
        ads=ads,
    )
    product_profit: dict[str, Decimal | None] = {}
    spent = ZERO
    # ETL-B8: the product rows' ladder components, from the same components_of as the shop row
    ad_only = {i for i in view.ads.product_spend if i not in m.splits and i != RESIDUAL_ITEM}
    per_item, residual_components = product_components(view.pairs, set(m.splits) | ad_only)
    for item_id, s in sorted(m.splits.items()):
        flow = view.flows.products.get(item_id) if view.flows else None
        views, clicks = _funnel(flow.rows) if flow else (None, None)
        if item_id in traffic_spread:
            views, clicks = traffic_spread[item_id].views, traffic_spread[item_id].clicks
        pp = p.products.get(item_id)
        # P100-A (A.2): a product with an order whose cost is unknown has no day profit (NULL,
        # out of the funnel's profit coverage), never the known part or 0
        profit = pp.profit if pp is not None and not (pp.buyer_paid > 0 and pp.is_partial) else None
        product_profit[item_id] = profit
        spent += s.gmv
        products.append(
            {
                "shop_id": shop_id,
                "day": day,
                "order_type": ORDER_TYPE,
                "item_id": item_id,
                "variation_id": None,
                "gmv": _money(s.gmv),
                "orders": s.orders,
                "units": s.units,
                "views": views,
                "clicks": clicks,
                "ads_spend": None
                if view.ads.spend_unknown  # a day without a cost figure: the split is partial
                else _money(view.ads.product_spend.get(item_id)),
                "profit": _money(profit),
                "line_gmv": _money(s.line_gmv),
                "line_orders": s.line_orders,
                **_money_components(per_item[item_id]),
                "source": _row_source(s.basis),
                "scaled_to_totals": s.basis
                in ("scaled_order_lines", SPLIT_PRODUCT_PERIOD, SPLIT_SPREAD_PERIOD),
            }
        )
    # decision #39: a product with an ad cost this day but no order is not dropped: its row has no
    # sale, the day's ad cost, and the profit it makes (minus that cost; no order = no cost gap)
    for item_id, ad_cost in sorted(view.ads.product_spend.items()):
        if item_id in m.splits or item_id == RESIDUAL_ITEM:
            continue
        products.append(
            {
                "shop_id": shop_id,
                "day": day,
                "order_type": ORDER_TYPE,
                "item_id": item_id,
                "variation_id": None,
                "gmv": ZERO,
                "orders": 0,
                "units": 0,
                "views": None,
                "clicks": None,
                "ads_spend": _money(ad_cost),
                "profit": _money(-ad_cost),
                "line_gmv": ZERO,
                "line_orders": 0,
                **_money_components(per_item[item_id]),
                "source": "order_lines",
                "scaled_to_totals": False,
            }
        )
    residual = (m.gmv - spent) if m.gmv is not None else ZERO
    products.append(
        {
            "shop_id": shop_id,
            "day": day,
            "order_type": ORDER_TYPE,
            "item_id": RESIDUAL_ITEM,
            "variation_id": None,
            "gmv": _money(residual),
            "orders": 0,
            "units": 0,
            "views": None,
            "clicks": None,
            "ads_spend": None,
            "profit": None,
            "line_gmv": ZERO,
            "line_orders": 0,
            **_money_components(residual_components),
            "source": "shop_totals",
            "scaled_to_totals": False,
        }
    )
    if view.flows is not None and view.data.product_flows.source == ITEM_TRAFFIC_DAILY:
        for item_id, table in sorted(view.flows.products.items()):
            sp = m.splits.get(item_id)
            funnel += source_rows(
                split_sources(
                    table,
                    sp.orders if sp else 0,
                    sp.gmv if sp else ZERO,
                    product_profit.get(item_id) if sp else None,
                ),
                shop_id=shop_id,
                day=day,
                item_id=item_id,
                ads=_product_ads(view, item_id),
            )
    # D684: each product row's stored affiliate GMV is its flagged lines'; the residual row holds
    # the flagged GMV of lines no product row owns, so the rows add up to the shop's
    owned = ZERO
    for p_row in products:
        if p_row["item_id"] == RESIDUAL_ITEM:
            continue
        p_row["affiliate_gmv"] = _money(flagged_affiliate(view.pairs, p_row["item_id"])[0])
        owned += p_row["affiliate_gmv"] or ZERO
    for p_row in products:
        if p_row["item_id"] == RESIDUAL_ITEM:
            p_row["affiliate_gmv"] = _money(flagged_affiliate(view.pairs)[0] - owned)
    channels = channel_cells(
        shop_id,
        day,
        view.pairs,
        gmv=m.gmv,
        orders=m.orders,
        # Q276: Quảng cáo through the one named input (channel_split.channel_ads_input)
        ads_gmv=channel_split.channel_ads_input(view)[CHANNEL_ADS_GMV],
        ads_orders=channel_split.channel_ads_input(view)[CHANNEL_ADS_ORDERS],
        ads_spend=cast("Decimal | None", shop["ads_spend"]),
        commission=cast("Decimal | None", shop.get("affiliate_commission")),
    )
    product_channels: list[dict[str, Any]] = []
    for item_id, s in sorted(m.splits.items()):
        if item_id == RESIDUAL_ITEM:
            continue
        pads = _product_ads(view, item_id)
        product_channels += channel_cells(
            shop_id,
            day,
            view.pairs,
            item_id=item_id,
            gmv=s.gmv,
            orders=Decimal(s.orders),
            # Shopee posts no per-product daily ad đơn: Organic / Quảng cáo stay unknown (no
            # cell); TTLK, from the product's flagged lines, is always written
            ads_gmv=pads.gmv if pads else None,
            ads_orders=None,
            ads_spend=pads.spend if pads else None,
            commission=per_item[item_id].get("affiliate_commission"),
        )
    return DayRows(shop, products, funnel, channels, product_channels)


#: the cells' discount state: the channel cells are channel aggregates (Quảng cáo and Organic have
#: no order line behind them), so no with / without split is derived yet
CHANNEL_DISCOUNTED = "unknown"


def channel_cells(
    shop_id: uuid.UUID,
    day: date,
    pairs: Sequence[tuple[Any, Any]],
    *,
    gmv: Decimal | None,
    orders: Decimal | int | None,
    ads_gmv: Decimal | None,
    ads_orders: Decimal | None,
    ads_spend: Decimal | None,
    commission: Decimal | None,
    item_id: str | None = None,
) -> list[dict[str, Any]]:
    """GAP-channel-split-daily-writer (v10 §6.7 rule 2): one day's (or one product day's)
    Organic / Quảng cáo / TTLK cells, from the registry's channel rule
    (:func:`metrics.allocation.channel_day`) over the day's total, the flagged affiliate lines
    and the ads figure the registry names (:data:`CHANNEL_ADS_GMV`). The Quảng cáo cell holds
    the capped part, ``capped_gmv`` what the cap took off (the overlap line); the TTLK cell the
    day's whole settlement commission (D695 rule 1 and 7). A known 0 is a cell; a channel the
    rule leaves unknown (no ads figure) has none. Pure."""
    aff_gmv, aff_orders = flagged_affiliate(pairs, item_id)
    known_orders = None if orders is None else Decimal(orders)
    got = channel_day(
        {
            "gmv": gmv,
            "orders": known_orders,
            "affiliate_gmv": aff_gmv,
            "affiliate_orders": Decimal(aff_orders),
            CHANNEL_ADS_GMV: ads_gmv,
            CHANNEL_ADS_ORDERS: ads_orders,
        }
    )
    base: dict[str, Any] = {
        "shop_id": shop_id,
        "day": day,
        **({} if item_id is None else {"item_id": item_id}),
        "discounted": CHANNEL_DISCOUNTED,
        "derivation_version": str(ROWS_VERSION),
        "affiliate_commission": None,
        "ads_spend": None,
        "capped_gmv": None,
    }
    out: list[dict[str, Any]] = [
        {
            **base,
            "channel": "affiliate",
            "gmv": _money(aff_gmv),
            "orders": aff_orders,
            "affiliate_commission": _money(commission),
        }
    ]
    for ch in ("ads", "organic"):
        g, o = got.gmv.get(ch), got.orders.get(ch)
        if g is None or o is None:
            continue
        cell: dict[str, Any] = {**base, "channel": ch, "gmv": _money(g), "orders": int(o)}
        if ch == "ads":
            cell["ads_spend"] = _money(ads_spend)
            cell["capped_gmv"] = _money(got.overlap_gmv)
        out.append(cell)
    return out


def product_components(
    pairs: Sequence[tuple[Any, Any]], item_ids: Collection[str]
) -> tuple[dict[str, dict[str, Decimal]], dict[str, Decimal]]:
    """ETL-B8 / B11: the ladder components of each product row and of the residual row, all from
    the one :func:`components_of` the shop row uses. A product's pairs are the lines whose
    ``product_id`` is its split key; ``basis=pairs`` so an order is known or unknown by all its
    lines. The residual takes the pairs of no product row. A product or day with no known order
    stores 0 everywhere (``net_revenue_known = 0`` is the marker), as the shop row does."""
    by_item: dict[str, list[tuple[Any, Any]]] = defaultdict(list)
    leftover: list[tuple[Any, Any]] = []
    wanted = set(item_ids)
    for pair in pairs:
        (by_item[pair[0].product_id] if pair[0].product_id in wanted else leftover).append(pair)
    per_item = {i: components_of(by_item.get(i, ()), basis=pairs) for i in wanted}
    return per_item, components_of(leftover, basis=pairs)


def _money_components(values: Mapping[str, Decimal]) -> dict[str, Decimal | None]:
    return {k: _money(v) for k, v in values.items()}


def _row_source(basis: str) -> str:
    if basis == SPLIT_SPREAD_PERIOD:
        return period_spread.ROW_SOURCE
    return "file" if basis == SPLIT_PRODUCT_PERIOD else "order_lines"


def _product_ads(view: PeriodView, item_id: str) -> AdsDay | None:
    """A product's ads share: the spend allocated to it (as ``shopee_product_metrics_daily``)
    and the ads report's direct GMV; Shopee posts no per-product daily views / clicks / đơn."""
    spend = view.ads.product_spend.get(item_id)
    fig = view.ads.product_figures.get(item_id)
    if spend is None and fig is None:
        return None
    return AdsDay(None, None, None, fig.direct_gmv if fig else None, spend)


def _stated(rows: Iterable[Any], value: Callable[[Any], Any]) -> Decimal | None:
    """The sum of what the rows state; None when none does (never 0)."""
    found = [Decimal(str(v)) for r in rows if (v := value(r)) is not None]
    return sum(found, ZERO) if found else None


def _day_total(rows: list[Any], value: Callable[[Any], Any]) -> Decimal | None:
    """The day's ads total of one metric and order type: Shopee's own ``all`` row where it states
    the metric, else the sum of the types. A type is never added to a stated total."""
    total = _stated((r for r in rows if r.segment == "all"), value)
    if total is not None:
        return total
    return _stated((r for r in rows if r.segment != "all"), value)


def _sum_attr(rows: Iterable[Any], attr: str) -> Decimal | None:
    return _stated(rows, attrgetter(attr))


def _ads_expense(row: Any) -> Any:
    return (row.extra or {}).get("ads_expense")


def _ratio(confirmed: Decimal | None, placed: Decimal | None) -> Decimal | None:
    return None if confirmed is None or placed is None or placed <= 0 else confirmed / placed


def ads_overlay(rows: list[Any], card_rows: list[Any]) -> AdsDay | None:
    """The day's "trong đó Quảng cáo" overlay of Thẻ sản phẩm (pure).

    ``rows``: the day's ``traffic_overview`` ads-stream rows (both order types); ``card_rows``:
    its product-card ``all`` rows (both order types).

    Every metric is read on its own (:func:`_day_total`): Shopee posts an ``all`` row with
    nothing on it beside the type rows, and that row must not hide them. A type stored twice
    counts once (:func:`loaders.unique_ad_rows`). A metric no row states is None, never 0.

    P100 B.4b -- **one order basis, confirmed** (the sources' WindowTotals basis): the confirmed
    đơn / GMV when Shopee states them; else the placed figure put on the confirmed basis by the
    card's own confirmed ÷ placed ratio (orders by orders, GMV by GMV); else the placed figure
    as read. Views / clicks are the overlay's own (traffic-overview base), never borrowed from
    another report: when they are missing the Quảng cáo row takes both from the ads report at
    read time (:func:`channel_split.split_rows`), so its CTR stays on one basis."""
    if not rows:
        return None
    rows = loaders.unique_ad_rows(rows)
    confirmed = [r for r in rows if r.order_type == loaders.CONFIRMED]
    placed = [r for r in rows if r.order_type == loaders.PLACED]
    card_c = [r for r in card_rows if r.order_type == loaders.CONFIRMED]
    card_p = [r for r in card_rows if r.order_type == loaders.PLACED]

    def either(first: list[Any], then: list[Any], value: Callable[[Any], Any]) -> Decimal | None:
        found = _day_total(first, value)
        return _day_total(then, value) if found is None else found

    def on_confirmed(attr: str) -> Decimal | None:
        found = _day_total(confirmed, attrgetter(attr))
        if found is not None:
            return found
        found = _day_total(placed, attrgetter(attr))
        k = _ratio(_sum_attr(card_c, attr), _sum_attr(card_p, attr))
        return found if found is None or k is None else found * k

    def whole(value: Decimal | None) -> int | None:
        return None if value is None else int(value.quantize(Decimal(1)))

    views = either(confirmed, placed, attrgetter("impressions"))
    clicks = either(confirmed, placed, attrgetter("clicks"))
    return AdsDay(
        whole(views),
        whole(clicks),
        whole(on_confirmed("orders")),
        on_confirmed("gmv"),
        either(placed, confirmed, _ads_expense),
    )


async def _ads_day(session: AsyncSession, shop_id: uuid.UUID, day: date) -> AdsDay | None:
    repo = PlatformDailyMetricsRepo(session)
    rows = await repo.window(
        shop_id,
        datasets=[loaders.TRAFFIC_DAILY],
        start=day,
        end=day,
        streams=["ads", "product_card"],
        order_types=[loaders.PLACED, loaders.CONFIRMED],
    )
    ads = [r for r in rows if r.stream == "ads" and not r.item_id]
    card = [r for r in rows if r.stream == "product_card" and r.segment == "all" and not r.item_id]
    if not ads:
        return None
    return ads_overlay(ads, card)


async def _traffic_tag(session: AsyncSession, shop_id: uuid.UUID, day: date) -> str:
    rows = await PlatformDailyMetricsRepo(session).window(
        shop_id,
        datasets=[loaders.TRAFFIC_DAILY],
        start=day,
        end=day,
        streams=["product_card"],
        order_types=[loaders.CONFIRMED],
    )
    tags = {str(getattr(r, "source", "")) for r in rows}
    return "connector" if "connector" in tags else "file"


async def _upsert(
    session: AsyncSession,
    model: Any,
    values: list[dict[str, Any]],
    keys: tuple[str, ...],
    where: Any = None,
) -> None:
    if not values:
        return
    insert = _insert(session)
    now = datetime.now(UTC).replace(tzinfo=None)
    stmt = insert(model).values([{**v, "id": uuid.uuid4(), "built_at": now} for v in values])
    update = {
        c.name: stmt.excluded[c.name]
        for c in model.__table__.columns
        if c.name not in ("id", "shop_id", *keys)
    }
    await session.execute(
        stmt.on_conflict_do_update(index_elements=list(keys), index_where=where, set_=update)
    )


async def rebuild_days(session: AsyncSession, shop_id: uuid.UUID, days: Iterable[date]) -> int:
    """Recompute and upsert these days. Returns the number of days written."""
    wanted = sorted(set(days))
    if not wanted:
        return 0
    # EG-7: the period / promotion rows overlapping these days are read once per run of days.
    # The body stays in this function: the architecture map follows JOB_DEPTH calls from a beat.
    with period_span_reads(shop_id, wanted):
        ctx0 = await loaders.load_context(session, shop_id)
        shop = await session.get(Shop, shop_id)
        settlement_only = (
            shop is not None and shop.platform in tiktok_days.SETTLEMENT_ONLY_PLATFORMS
        )
        # P101 W3 (M-5), B6-2: a TikTok order's fees are its settlement's; an order with no
        # settlement yet is estimated from the rates learned on this shop's own settled orders
        # (load_context, the one context the live path reads too); no rate learned = unknown
        no_rate = settlement_only and ctx0.settled_stamp == "none"
        series: dict[period_spread.Period, dict[date, ShopDay]] = {}  # one read per period
        # P101 W3: a shop's daily analytics (none for a Shopee shop: nothing below changes for it)
        analytics = await tiktok_days.load_days(session, shop_id, wanted)
        analytics_known = await tiktok_days.headline_days(session, shop_id)
        untrusted = await read_days.untrusted_overview_days(
            session,
            shop_id=shop_id,
            platform=shop.platform if shop is not None else "shopee",
            start=wanted[0],
            end=wanted[-1],
        )
        for day in wanted:
            ctx = replace(ctx0, rules=ctx0.rules.for_month(f"{day:%Y-%m}"))
            view = await service.load_view(session, shop_id, ctx, Window(day, day))
            shop_days: dict[date, ShopDay] = {}
            for period in period_spread.periods_to_load(view.data.product_flows, day):
                if period not in series:
                    series[period] = await period_spread.load_shop_days(session, shop_id, period)
                shop_days.update(series[period])
            rows = day_rows(
                view,
                shop_id,
                day,
                await _traffic_tag(session, shop_id, day),
                await _ads_day(session, shop_id, day),
                period_spread.for_view(view, day, shop_days),
            )
            built = rows
            rows = _with_analytics(rows, analytics, analytics_known, shop_id, day)
            # the TikTok analytics overlay rebuilds the rows: the channel cells stay the day's own
            rows = replace(rows, channels=built.channels, product_channels=built.product_channels)
            if day in untrusted:
                rows = with_unknown_overview(rows)
            if tiktok_days.unsettled_items(view):
                rows.shop["detail"] = {
                    **(rows.shop.get("detail") or {}),
                    FEE_RATE_KEY: ctx0.fee_stamp,
                }
            if settlement_only and shop is not None:
                if no_rate:  # no learned rate: an unsettled order's fee is unknown, not guessed
                    rows = tiktok_days.settled_profit_only(rows, tiktok_days.unsettled_items(view))
                rows = tiktok_days.without_ads_profit(rows, shop.platform)  # owner W3-Q5 = a
            have = set(
                (
                    await session.execute(
                        select(ShopeeProductMetricsDaily.item_id).where(
                            ShopeeProductMetricsDaily.shop_id == shop_id,
                            ShopeeProductMetricsDaily.day == day,
                            ShopeeProductMetricsDaily.order_type == ORDER_TYPE,
                        )
                    )
                )
                .scalars()
                .all()
            )
            now_items = {r["item_id"] for r in rows.products}
            for gone in sorted(have - now_items):  # left the day: zeroed, not deleted
                rows.products.append(
                    {
                        "shop_id": shop_id, "day": day, "order_type": ORDER_TYPE, "item_id": gone,
                        "variation_id": None, "gmv": ZERO, "orders": 0, "units": 0, "views": None,
                        "clicks": None, "ads_spend": None, "profit": None, "line_gmv": ZERO,
                        "line_orders": 0, "source": "order_lines", "scaled_to_totals": False,
                        **tiktok_days.ZERO_COMPONENTS,
                    }
                )  # fmt: skip
            for p_row in rows.products:  # a zeroed or overlaid row: no flagged line of its own
                p_row.setdefault("affiliate_gmv", ZERO)
            await _upsert(
                session, ShopeeShopMetricsDaily, [rows.shop], ("shop_id", "day", "order_type")
            )
            await _upsert(
                session,
                ShopeeProductMetricsDaily,
                rows.products,
                ("shop_id", "day", "order_type", "item_id"),
            )
            await _upsert_sources(session, shop_id, day, rows.sources)
            await _write_channels(session, shop_id, day, rows)
        await session.flush()
        return len(wanted)


async def _write_channels(
    session: AsyncSession, shop_id: uuid.UUID, day: date, rows: DayRows
) -> None:
    """The ONE writer of the channel tables (GAP-channel-split-daily-writer, D684 rule 5): the
    day's cells replace the stored ones (a cell that became empty or unknown is removed)."""
    # one statement per table model, so the writer map sees this module as each table's writer
    shop_ch, product_ch = ShopChannelMetricsDaily, ProductChannelMetricsDaily
    await session.execute(
        delete(ShopChannelMetricsDaily).where(shop_ch.shop_id == shop_id, shop_ch.day == day)
    )
    await _upsert(
        session,
        ShopChannelMetricsDaily,
        rows.channels,
        ("shop_id", "day", "channel", "discounted"),
    )
    await session.execute(
        delete(ProductChannelMetricsDaily).where(
            product_ch.shop_id == shop_id, product_ch.day == day
        )
    )
    await _upsert(
        session,
        ProductChannelMetricsDaily,
        rows.product_channels,
        ("shop_id", "day", "item_id", "channel", "discounted"),
    )


def _with_analytics(
    rows: DayRows,
    analytics: Mapping[date, tiktok_days.AnalyticsDay],
    known: list[date],
    shop_id: uuid.UUID,
    day: date,
) -> DayRows:
    """P101 W3: the day's analytics over its order-line rows when they cover it; else the day
    says up to which day they do. A shop with no analytics rows is returned unchanged."""
    found = analytics.get(day)
    if found is not None and tiktok_days.covers(found, rows.shop["line_orders"]):
        return tiktok_days.overlay(rows, found, shop_id=shop_id, day=day)
    if not known:
        return rows
    before = [d for d in known if d < day]
    return tiktok_days.mark_through(rows, before[-1] if before else None)


async def _upsert_sources(
    session: AsyncSession, shop_id: uuid.UUID, day: date, rows: list[dict[str, Any]]
) -> None:
    """Shop and product source rows; a product that left the day is zeroed, not deleted."""
    t = ShopeeSourceMetricsDaily
    found = await session.execute(
        select(t.item_id)
        .where(t.shop_id == shop_id, t.day == day, t.item_id.is_not(None))
        .distinct()
    )
    had = {i for i in found.scalars().all() if i is not None}
    items = [r for r in rows if r["item_id"] is not None]
    for gone in sorted(had - {r["item_id"] for r in items}):
        items += source_rows(
            split_sources(None, 0, ZERO, None), shop_id=shop_id, day=day, item_id=gone, ads=None
        )
    shop_rows = [r for r in rows if r["item_id"] is None]
    if len(shop_rows) < len(FUNNEL_SOURCES):
        # W3.1: a TikTok day without A-34 blocks writes only its residual row; the source rows an
        # earlier build stored (0 đơn, read as a count) go. Shopee always writes all six.
        await session.execute(
            delete(t).where(
                t.shop_id == shop_id,
                t.day == day,
                t.item_id.is_(None),
                t.source.not_in([r["source"] for r in shop_rows]),
            )
        )
    await _upsert(
        session,
        t,
        shop_rows,
        ("shop_id", "day", "source"),
        t.item_id.is_(None),
    )
    await _upsert(
        session, t, items, ("shop_id", "day", "item_id", "source"), t.item_id.is_not(None)
    )


def rate_text(rate: Decimal | None) -> str:
    """The stamp of a fee rate (``"none"``: the shop is not enrolled / no rate learned)."""
    return "none" if rate is None else str(rate)


def _is_outdated(detail: Mapping[str, Any] | None, rate: str) -> bool:
    found = detail or {}
    if found.get(ROWS_VERSION_KEY) != ROWS_VERSION:
        return True
    return FEE_RATE_KEY in found and found[FEE_RATE_KEY] != rate


async def current_fee_stamp(session: AsyncSession, shop_id: uuid.UUID) -> str:
    """The stamp a day built now would carry: the platform's own learning (a settlement-only
    platform learns from its own settlements, :mod:`settled_fee_rates`; Shopee as before)."""
    shop = await session.get(Shop, shop_id)
    if shop is not None and shop.platform in tiktok_days.SETTLEMENT_ONLY_PLATFORMS:
        return (await settled_fee_rates.load(session, shop_id, shop.platform)).stamp
    return await loaders.fee_stamp(session, shop_id)


async def outdated_days(session: AsyncSession, shop_id: uuid.UUID) -> list[date]:
    """The stored days built by an older rule (``detail.rows_v`` below :data:`ROWS_VERSION`, or
    marked outdated by a capped hook), or (tag 4) whose fee estimate used another phí dịch vụ
    rate than the shop's current one (``detail.fee_rate``)."""
    rows = await session.execute(
        select(ShopeeShopMetricsDaily.day, ShopeeShopMetricsDaily.detail).where(
            ShopeeShopMetricsDaily.shop_id == shop_id,
            ShopeeShopMetricsDaily.order_type == ORDER_TYPE,
        )
    )
    found = rows.all()
    if not found:
        return []
    rate = await current_fee_stamp(session, shop_id)
    return sorted(d for d, detail in found if _is_outdated(detail, rate))


async def mark_outdated(session: AsyncSession, shop_id: uuid.UUID, days: Iterable[date]) -> int:
    """Mark these stored days outdated (``rows_v`` = :data:`OUTDATED_MARK`), so the daily
    :func:`rebuild_outdated` rebuilds them; a day with no stored row has nothing stale."""
    wanted = sorted(set(days))
    if not wanted:
        return 0
    rows = (
        await session.execute(
            select(ShopeeShopMetricsDaily).where(
                ShopeeShopMetricsDaily.shop_id == shop_id,
                ShopeeShopMetricsDaily.order_type == ORDER_TYPE,
                ShopeeShopMetricsDaily.day.in_(wanted),
            )
        )
    ).scalars()
    marked = 0
    for row in rows:
        detail = dict(row.detail or {})
        if detail.get(ROWS_VERSION_KEY) != OUTDATED_MARK or OUTDATED_AT_KEY not in detail:
            detail[OUTDATED_AT_KEY] = datetime.now(UTC).isoformat()  # the first mark time stays
        row.detail = {**detail, ROWS_VERSION_KEY: OUTDATED_MARK}
        marked += 1
    await session.flush()
    return marked


async def order_days(
    session: AsyncSession, shop_id: uuid.UUID, order_refs: Iterable[str]
) -> list[date]:
    """The shop-time days the orders were placed on: their order lines' and affiliate lines'
    ``day`` (GMT+7) and their settlements' ``ordered_on``. An unknown ref adds nothing."""
    refs = sorted(set(order_refs))
    out: set[date] = set()
    for i in range(0, len(refs), REFS_PER_READ):
        part = refs[i : i + REFS_PER_READ]
        for column, ref in (
            (ShopeeOrderLine.day, ShopeeOrderLine.order_ref),
            (ShopeeAffiliateLine.day, ShopeeAffiliateLine.order_ref),
            (ShopeeOrderIncome.ordered_on, ShopeeOrderIncome.order_ref),
        ):
            table = ref.class_
            found = await session.execute(
                select(column).where(table.shop_id == shop_id, ref.in_(part)).distinct()
            )
            out.update(d for d in found.scalars().all() if d is not None)
    return sorted(out)


async def rate_stale_days(session: AsyncSession, shop_id: uuid.UUID) -> list[date]:
    """The stored days whose fee estimate used another rate than the shop's current one."""
    rows = await session.execute(
        select(ShopeeShopMetricsDaily.day, ShopeeShopMetricsDaily.detail).where(
            ShopeeShopMetricsDaily.shop_id == shop_id,
            ShopeeShopMetricsDaily.order_type == ORDER_TYPE,
        )
    )
    stamped = [(d, detail) for d, detail in rows.all() if FEE_RATE_KEY in (detail or {})]
    if not stamped:
        return []
    rate = await current_fee_stamp(session, shop_id)
    return sorted(d for d, detail in stamped if detail[FEE_RATE_KEY] != rate)


async def rebuild_outdated(
    session: AsyncSession, shop_id: uuid.UUID, *, limit: int = OUTDATED_DAYS_PER_RUN
) -> int:
    """F7.10: rebuild the stored days an older rule built (automatic, no manual step; the daily
    learning / measurement job calls it first). Never raises: a failed rebuild is logged and
    retried next day. Returns the days rebuilt."""
    days = (await outdated_days(session, shop_id))[-limit:]
    if not days:
        return 0
    try:
        async with session.begin_nested():
            return await rebuild_days(session, shop_id, days)
    except (
        SQLAlchemyError,
        RuntimeError,
        ArithmeticError,
        LookupError,
        TypeError,
        ValueError,
    ) as exc:
        _rebuild_failed("shopee_metrics_outdated_rebuild_failed", exc, shop_id, days=len(days))
        # B10: a day of an older rows_v is marked too, so the Ops outdated-days alert lists it
        await mark_failed(session, shop_id, days)
        return 0


def _rebuild_failed(event: str, exc: BaseException, shop_id: uuid.UUID, **extra: Any) -> None:
    """B10-nightly-rebuild-warnings-x: a day-rebuild failure is an ERROR naming the exception
    type and package frames (``core.observability.describe_error``), never its text: a message
    can carry client values. The days stay marked for :func:`rebuild_outdated` and the Ops alert."""
    logger.error(
        "%s %s",
        event,
        describe_error(exc),
        extra={"shop_id": str(shop_id), "error_type": type(exc).__name__, **extra},
    )


async def mark_failed(session: AsyncSession, shop_id: uuid.UUID, days: Iterable[date]) -> None:
    """A3 (B7): a failed rebuild leaves its days queued for :func:`rebuild_outdated`, not stale
    at the current ``rows_v``. Runs AFTER the failed savepoint rolled back, in its own savepoint
    (the caller's commit keeps it); only on failure, so no extra write on the success path."""
    wanted = list(days)
    try:
        async with session.begin_nested():
            await mark_outdated(session, shop_id, wanted)
    except (SQLAlchemyError, RuntimeError) as exc:
        _rebuild_failed("shopee_metrics_mark_outdated_failed", exc, shop_id, days=len(wanted))


async def rebuild_recent(
    session: AsyncSession, shop_id: uuid.UUID, *, today: date, days: int = NIGHTLY_DAYS
) -> int:
    """P101 W3 nightly: rebuild every data day of the shop's own last ``days`` days (TikTok
    revises its analytics for days already stored, and the A-34 re-read fills older days with the
    channel blocks). The window ends on the shop's newest data day (never after ``today``), not on
    today: a shop whose data ends months ago still gets its last ``days`` days rebuilt, the span
    its screens show. Automatic, no manual step. Never raises: a failed rebuild is logged and
    retried the next night. Returns the days rebuilt."""
    known = [d for d in await data_days(session, shop_id) if d <= today]
    if not known:
        return 0
    first = known[-1] - timedelta(days=days)
    wanted = [d for d in known if d >= first]
    if not wanted:
        return 0
    try:
        async with session.begin_nested():
            return await rebuild_days(session, shop_id, wanted)
    except (
        SQLAlchemyError,
        RuntimeError,
        ArithmeticError,
        LookupError,
        TypeError,
        ValueError,
    ) as exc:
        _rebuild_failed("shop_metrics_nightly_rebuild_failed", exc, shop_id, days=len(wanted))
        await mark_failed(session, shop_id, wanted)
        return 0


def days_between(start: date, end: date) -> list[date]:
    return [start + timedelta(days=i) for i in range((end - start).days + 1)]


async def after_ingest(
    session: AsyncSession,
    shop_id: uuid.UUID,
    *,
    platform: str,
    dataset: str,
    start: date,
    end: date,
    order_refs: Iterable[str] = (),
) -> list[date]:
    """The hook the ingest gateway calls after a (non-duplicate) write: rebuild the affected
    days. Never raises into the ingest: a failed rebuild is logged and the backfill repairs it.
    Returns the days rebuilt inline (ETL-B18: the chain's windows step recomputes the windows
    holding them); ``[]`` when nothing was rebuilt or the rebuild failed (marked days are not
    returned: the daily rebuild takes them).

    Tag 4 (owner #134): the affected days are the payload period AND, for a post of orders
    (``order_refs``: settlements, order lines, affiliate lines, their status changes), the days
    those orders were placed on (a late settlement's period is its capture day, not its order's
    day), AND the stored days whose fee estimate used an older phí dịch vụ rate (the
    settlements just written may have moved it). The newest :data:`HOOK_MAX_DAYS` are rebuilt
    inline; the older ones are marked outdated for the daily :func:`rebuild_outdated`."""
    bump_after_commit(session, shop_id)  # B8 A8: every dataset, before the early return
    if (
        platform not in MATERIALIZED_PLATFORMS
        or dataset in IGNORED_DATASETS
        or (dataset.endswith("_period") and dataset not in PRODUCT_AD_DATASETS)
    ):
        return []
    refs = sorted(set(order_refs))
    span = days_between(start, end)
    days = span[-HOOK_MAX_DAYS:]
    try:
        async with session.begin_nested():
            if platform == "tiktok" and len(span) > HOOK_MAX_DAYS:
                # a long run without order refs: the days past the cap are marked outdated too
                await mark_outdated(session, shop_id, span[:-HOOK_MAX_DAYS])
            if refs:
                wanted = set(days) | set(await order_days(session, shop_id, refs))
                wanted |= set(await rate_stale_days(session, shop_id))
                ordered = sorted(wanted)
                days = ordered[-HOOK_MAX_DAYS:]
                await mark_outdated(session, shop_id, ordered[:-HOOK_MAX_DAYS])
        async with session.begin_nested():
            await rebuild_days(session, shop_id, days)
    except (
        SQLAlchemyError,
        RuntimeError,
        ArithmeticError,
        LookupError,
        TypeError,
        ValueError,
    ) as exc:
        # the ingest must not fail because a derived table did
        _rebuild_failed(
            "shopee_metrics_rebuild_failed", exc, shop_id, dataset=dataset, days=len(days)
        )
        await mark_failed(session, shop_id, days)
        return []
    await funnel_check.check_days(session, shop_id, days)  # logs only, never raises
    return list(days)


async def data_days(session: AsyncSession, shop_id: uuid.UUID) -> list[date]:
    """Every day the shop has order lines or daily Shopee rows for, plus (P100-A, A.3) every day
    that already has a stored row: a day built by an ingest hook over a range but holding no data
    of its own (rows stamped before the P99 spread) is rewritten too, never left stale."""
    out: set[date] = set()
    built = await session.execute(
        select(ShopeeProductMetricsDaily.day)
        .where(ShopeeProductMetricsDaily.shop_id == shop_id)
        .distinct()
    )
    out.update(built.scalars().all())
    lines = await session.execute(
        select(ShopeeOrderLine.day).where(ShopeeOrderLine.shop_id == shop_id).distinct()
    )
    out.update(lines.scalars().all())
    daily = await session.execute(
        select(PlatformDailyMetric.day)
        .where(
            PlatformDailyMetric.shop_id == shop_id,
            PlatformDailyMetric.platform.in_(MATERIALIZED_PLATFORMS),
            PlatformDailyMetric.dataset.in_(DAILY_DATASETS),
        )
        .distinct()
    )
    out.update(daily.scalars().all())
    out.update(await tiktok_days.analytics_days(session, shop_id))  # P101 W3 (TikTok only)
    return sorted(out)


#: the seller rules the stored rows are computed with (giá vốn, đóng gói, pack, VAT, exclusions):
#: a change to any of them makes every stored day stale. Targets and discount caps are not in rows.
PROFIT_RULE_KEYS: frozenset[str] = frozenset(
    {
        rules_view.SKU_COST,
        rules_view.PRODUCT_COST,
        rules_view.PACKAGING_COST,
        rules_view.PACK_COUNT,
        rules_view.PACK_COMPONENTS,
        rules_view.VAT_RATE,
        rules_view.VAT_RATE_DEFAULT,
        rules_view.PRICES_INCLUDE_VAT,
        rules_view.COST_INCLUDES_VAT,
        rules_view.EXCLUDED,
        rules_view.EXCLUDE_REASON,
    }
)


@dataclass(frozen=True)
class RuleRebuild:
    """What :func:`after_rules_change` did: ``days`` rebuilt, or ``cleared`` (the rebuild failed,
    the stale rows were removed so the screens say "đang tính lại", never the old profit)."""

    days: int = 0
    cleared: int = 0


async def _clear_days(session: AsyncSession, shop_id: uuid.UUID, days: list[date]) -> None:
    for model in (ShopeeShopMetricsDaily, ShopeeProductMetricsDaily, ShopeeSourceMetricsDaily):
        await session.execute(delete(model).where(model.shop_id == shop_id, model.day.in_(days)))
    await session.flush()


async def after_rules_change(
    session: AsyncSession, shop_id: uuid.UUID, rule_keys: Iterable[str]
) -> RuleRebuild:
    """P99c: a saved giá vốn / đóng gói / pack / VAT / exclusion rule makes the stored rows stale
    (they hold profit computed with the old rule). Rules carry no effective dates (the current
    value applies to every day), so every data day of the shop is rebuilt, synchronously in the
    caller's transaction: the new rule and the new rows commit together, no reader ever sees the
    old profit beside the new rule. A failed rebuild removes those days' rows instead (the screens
    answer ``rows_not_materialized`` "đang tính lại" until the backfill rebuilds them)."""
    if not PROFIT_RULE_KEYS.intersection(rule_keys):
        return RuleRebuild()
    days = await data_days(session, shop_id)
    if not days:
        return RuleRebuild()
    try:
        async with session.begin_nested():
            written = await rebuild_days(session, shop_id, days)
    except (
        SQLAlchemyError,
        RuntimeError,
        ArithmeticError,
        LookupError,
        TypeError,
        ValueError,
    ) as exc:
        _rebuild_failed("shopee_metrics_rule_rebuild_failed", exc, shop_id, days=len(days))
        await _clear_days(session, shop_id, days)
        return RuleRebuild(cleared=len(days))
    return RuleRebuild(days=written)


@dataclass
class BackfillReport:
    days_found: int
    days_written: int
    first: date | None
    last: date | None
    #: ``funnel_check`` findings over the rebuilt days (logged, never corrected)
    mismatches: int = 0


async def backfill_shop(
    session: AsyncSession,
    shop_id: uuid.UUID,
    *,
    start: date | None = None,
    end: date | None = None,
) -> BackfillReport:
    """Rebuild every day the shop has data for (optionally clipped to ``start``..``end``)."""
    days = [
        d
        for d in await data_days(session, shop_id)
        if (not start or d >= start) and (not end or d <= end)
    ]
    written = await rebuild_days(session, shop_id, days)
    found = await funnel_check.check_days(session, shop_id, days)
    return BackfillReport(
        len(days), written, days[0] if days else None, days[-1] if days else None, len(found)
    )


__all__ = [
    "MATERIALIZED_PLATFORMS",
    "PROFIT_RULE_KEYS",
    "AdsDay",
    "RuleRebuild",
    "SourceSplit",
    "after_ingest",
    "after_rules_change",
    "backfill_shop",
    "day_rows",
    "mark_outdated",
    "order_days",
    "outdated_days",
    "rate_stale_days",
    "rate_text",
    "rebuild_days",
    "rebuild_outdated",
    "rebuild_recent",
    "source_rows",
    "split_sources",
]
