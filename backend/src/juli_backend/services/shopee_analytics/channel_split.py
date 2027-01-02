"""P100 S1 (Tổng quan): the channel split -- Organic / Quảng cáo / Tiếp thị liên kết -- of the shop
or of one product, from the stored source funnel and the two ad bases.

The split arithmetic is pure (:func:`split_rows`, :func:`weakest_metric`); the loaders below only
read a window and hand the numbers to it.

Rules (the owner's, client shop B 11/10-09/11 as the sanity shape):

- Sources (Seller Centre): Thẻ sản phẩm (``the_san_pham_khac``), Trang shop (``trang_shop``), Live,
  Video, Tiếp thị liên kết (``lien_ket``) and the residual ``chenh_lech_nguon``.
- **Quảng cáo, traffic-overview base** = the "trong đó Quảng cáo" overlay of Thẻ sản phẩm
  (``AdShare``: views, clicks, orders, GMV). It sits inside the sources, never beside them.
  P100 B.4b -- **one order basis, confirmed**: the sources' đơn / GMV are WindowTotals
  (confirmed), so the stored overlay is too (``materialize.ads_overlay``: Shopee's confirmed ads
  row, else the placed row times the card's own confirmed ÷ placed ratio).
- P100 B.4a -- **which report each cell comes from** (shop level; one basis per CTR):

  ===========================  ===============================  ==============================
  cell                         overlay has clicks               overlay has no clicks
  ===========================  ===============================  ==============================
  Quảng cáo views / clicks     overlay (traffic overview)       ads report: impressions /
                                                                clicks of product ads (every
                                                                ``ad_type_class`` product)
  Quảng cáo orders / GMV       overlay (confirmed basis)        overlay (confirmed basis)
  Thẻ sản phẩm (organic) views card - overlay views            card - overlay views; card -
                                                                report impressions when the
                                                                overlay has no views either
  Thẻ sản phẩm (organic) clicks card - overlay clicks           card - report clicks
  ===========================  ===============================  ==============================

  Every derived organic cell is clamped at 0. No report counts: the Quảng cáo clicks stay None.
- **Organic = sources - Quảng cáo - Tiếp thị liên kết.** Its four children add up to it: Thẻ sản
  phẩm (organic) = Thẻ sản phẩm + residual - the ads overlay, each cell clamped at 0 (P100 B.4b:
  a derived organic cell is never negative); Trang shop = the ``trang_shop`` segment; Video;
  Live.
- Every row carries ``prev`` (the same cells over the previous period of the same length) and
  ``share`` (of the total GMV on the traffic-overview base; ``None`` for ads-report rows).
- **Quảng cáo children, ads-report base** (never added to the traffic-overview figure): DVHT Sản
  phẩm and DVHT Shop+ = the ad types ``loaders.ad_type_class`` says so (C3; a livestream or
  unknown type is in neither row; owner #99: those have their own Livestream / Khác rows, shown
  only with spend, and the ad rows' ``spend`` adds up to the shop's ads total). The ads report
  of a day is the Connector's ``ads_campaign_daily`` wherever it has the day, else the daily file
  report. P100
  B.4c: Lượt xem = the report's impressions, CTR = clicks ÷ impressions, CTOR = orders ÷ clicks
  (broad orders, the report's own basis); a type whose days lack the counts (a day covered only
  by a period file) leaves them ``None``. At Sản phẩm level there is no Shop+ row
  and the Quảng cáo row itself is the ads-report base (per-product ad GMV and spend only).
- Tiếp thị liên kết has no views (``None``); clicks and orders only.
- The KPI marketing costs (Quảng cáo, Tiếp thị liên kết, Ưu đãi, Chi phí marketing) follow
  ``cost_rules``, as the Tổng quan workbook does: unknown stays unknown (never a partial sum), 0
  only when truly 0 (the zeros on Shopee; "runs no ads" is judged over both periods read).
- A figure with no data is ``None``, never 0. An ad overlay that is missing at shop level makes
  Organic ``None`` (nothing to subtract); so does a window with a selling day that has no ad
  figures (``funnel.ADS_UNKNOWN``), for Organic and Quảng cáo alike.
"""

from __future__ import annotations

import logging
import statistics
import uuid
from collections.abc import Mapping, Sequence
from dataclasses import replace
from datetime import UTC, date, datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from juli_backend.core.money import ZERO, rate_div
from juli_backend.facts import channel_days
from juli_backend.facts.channel_days import ChannelCells
from juli_backend.models.ingest import IngestDatasetStatus, IngestRawPayload
from juli_backend.models.shopee_metrics import ShopChannelMetricsDaily, ShopeeShopMetricsDaily
from juli_backend.services.metrics import allocation, discounts
from juli_backend.services.metrics.compute import ratio_value, raw_value
from juli_backend.services.metrics.discounts import (
    STRUCTURAL_REASONS as DISCOUNT_STRUCTURAL_REASONS,
)
from juli_backend.services.metrics.discounts import discount_amounts
from juli_backend.services.metrics.registry import (
    CHANNEL_ADS_GMV,
    CHANNEL_ADS_ORDERS,
    METRICS,
    REASON_SOURCE_BREAKDOWN_MISSING,
    Platform,
    counts_in_total,
    metric_reason,
)
from juli_backend.services.shopee_analytics import ads_gate, cost_rules, funnel, loaders, service
from juli_backend.services.shopee_analytics.catalog import UNMATCHED_LABEL, Catalog
from juli_backend.services.shopee_analytics.compute import PeriodView
from juli_backend.services.shopee_analytics.data_through import ads_last_day, data_through
from juli_backend.services.shopee_analytics.fmt import frac, num
from juli_backend.services.shopee_analytics.gold_window import gold_ladder, gold_window, offers_of
from juli_backend.services.shopee_analytics.shared import shop_profit_of
from juli_backend.services.shopee_analytics.stored import RowsNotMaterialized
from juli_backend.services.shopee_analytics.windows import Window
from juli_backend.services.shopee_builder.engine.contract import (
    RESIDUAL,
    AdShare,
    FunnelBase,
    SourceFunnel,
)
from juli_backend.services.shopee_profit import shop_profit
from juli_backend.services.shopee_profit.ladder import (
    Ladder,
    affiliate_cost,
    components_of,
    covered,
    ladder_of,
    offers_cost,
    unflagged_commission_orders,
    unknown_orders,
)
from juli_backend.services.shopee_profit.order_profit import counts_in_product_sales
from juli_backend.services.shopee_profit.shop_profit import product_profit_reliable

LOG = logging.getLogger(__name__)
SHOP_PLUS_KIND = "ads_shop"
CARD, SHOP_PAGE, LIVE, VIDEO, AFFILIATE = (
    "the_san_pham_khac",
    "trang_shop",
    "live",
    "video",
    "lien_ket",
)
PLAN_PERIOD = "plan"
MIN_PRODUCTS_FOR_MEDIAN = 3
MAX_PRODUCTS = 200
_METRICS = ("views", "ctr", "ctor", "aov")
_CELL_METRICS = ("views", "clicks", "ctr", "ctor", "aov", "gmv", "orders")
#: row key -> the traffic source it stands for (reason codes of a "—", W3 R-2)
_ROW_SOURCE = {
    "organic_card": CARD,
    "organic_shop": SHOP_PAGE,
    "organic_video": VIDEO,
    "organic_live": LIVE,
    "ads": "ads",
    "ads_product": "ads",
    "ads_shop": "ads",
    "ads_livestream": "ads",
    "ads_other": "ads",
    "affiliate": AFFILIATE,
}
#: owner #99 (3): the two ad-type rows beside DVHT Sản phẩm / DVHT Shop+, shown only with spend
AD_ROW_LABELS = {"ads_livestream": "Livestream", "ads_other": "Khác"}
#: v10 §6.7 rule 2: the named overlap line of the channel rows (registry ``channel_overlap_gmv``)
OVERLAP = "channel_overlap"
#: v10 §6.7 rule 2 (G-ONE-CALC): the stored capped Quảng cáo cell, carried on the Quảng cáo row
#: as ``capped_gmv`` (additive) so the ads' profit share is read, never platform − overlap
ADS_CAPPED = "ads_capped"
CAPPED_GMV = "capped_gmv"
#: v10 §6.7 rule 6 (GAP-ov-ads-other-label): every row's label comes from the backend, the
#: registry's for the overlap line; per platform (TikTok has no DVHT, its Trang shop is the
#: Tab cửa hàng and its live LIVE)
ROW_LABELS: Mapping[str, Mapping[str, str]] = {
    "shopee": {
        "organic": "Organic",
        "organic_card": "Thẻ sản phẩm",
        "organic_shop": "Trang shop",
        "organic_video": "Video",
        "organic_live": "Live",
        "ads": "Quảng cáo",
        "ads_product": "DVHT Sản phẩm",
        "ads_shop": "DVHT Shop+",
        **AD_ROW_LABELS,
        "affiliate": "Tiếp thị liên kết",
        "chenh_lech_nguon": "Chênh lệch nguồn",
    },
    "tiktok": {
        "organic": "Organic",
        "organic_card": "Thẻ sản phẩm",
        "organic_shop": "Tab cửa hàng",
        "organic_video": "Video",
        "organic_live": "LIVE",
        "ads": "Quảng cáo",
        "ads_product": "Quảng cáo",
        "ads_shop": "Quảng cáo",
        **AD_ROW_LABELS,
        "affiliate": "Tiếp thị liên kết",
        "chenh_lech_nguon": "Chênh lệch nguồn",
    },
}


def row_label(platform: str, key: str) -> str:
    """The Vietnamese label of a channel row (rule 6). The overlap line is the registry's own."""
    if key == OVERLAP:
        return METRICS["channel_overlap_gmv"].short_vi
    table = ROW_LABELS["tiktok" if platform != Platform.shopee else "shopee"]
    return table[key]


def with_labels(rows: list[dict[str, Any]], platform: str) -> list[dict[str, Any]]:
    for r in rows:
        r["label"] = row_label(platform, r["key"])
    return rows


def flagged_affiliate(
    pairs: Sequence[tuple[Any, Any]], item_id: str | None = None
) -> tuple[Decimal, int]:
    """(GMV, đơn) of the flagged affiliate lines (D696 rule 9: THE affiliate orders / GMV on every
    surface), the product sales lines (cancelled out), of ``item_id`` or the whole scope."""
    lines = [
        ln
        for ln, _ in pairs
        if ln.affiliate
        and counts_in_product_sales(ln)
        and (item_id is None or ln.product_id == item_id)
    ]
    return sum((ln.order_value for ln in lines), ZERO), len({ln.order_id for ln in lines})


def _lines_of(view: PeriodView, item_id: str | None) -> tuple[Decimal, Decimal]:
    gmv, orders = flagged_affiliate(view.pairs, item_id)
    return gmv, Decimal(orders)


def channel_ads_input(view: PeriodView) -> dict[str, Decimal | None]:
    """Q276 (v10 Q16 open): the figures the registry's named ads input (:data:`CHANNEL_ADS_GMV`
    / :data:`CHANNEL_ADS_ORDERS`) stands on: the ads report of the view's days (placed basis).
    The channel-split materializer feeds the channel rule with it per day and every surface
    reads Quảng cáo through it; ``None`` when no day of the view has an ads figure."""
    daily = view.data.ads_daily
    known = bool(daily.source_by_day)
    return {
        CHANNEL_ADS_GMV: daily.gmv if known else None,
        CHANNEL_ADS_ORDERS: daily.orders if known else None,
    }


def channel_figures(
    cells: ChannelCells | None, view: PeriodView
) -> dict[str, tuple[Decimal | None, Decimal | None]] | None:
    """v10 §6.7 rule 2: ``{channel: (GMV, đơn)}`` of the window from the stored channel days,
    the ONE figure the funnel, tiles, table, export and Chat show: Organic and TTLK as stored,
    Quảng cáo the platform figure (the stored capped part + the overlap the cap took off), and
    :data:`OVERLAP` the named line, so organic + ads + TTLK − overlap = the shop total. The
    đơn overlap is the platform đơn less the capped đơn (registry ``channel_overlap_orders``,
    per day in the materializer). ``None`` without stored days (the caller keeps its rows)."""
    if cells is None:
        return None
    capped_g, capped_o = cells.gmv.get("ads"), cells.orders.get("ads")
    ads_orders = channel_ads_input(view)[CHANNEL_ADS_ORDERS]
    over_g = cells.overlap_gmv
    # G-ONE-CALC: the registry's channel_overlap_orders, evaluated on the window's sums
    got = raw_value(
        "channel_overlap_orders",
        {CHANNEL_ADS_ORDERS: ads_orders, "ads_orders_capped": capped_o},
    )
    over_o = got if isinstance(got, Decimal) else None  # a count: never a date
    ads = (
        None if capped_g is None or over_g is None else capped_g + over_g,
        None if capped_o is None or over_o is None else capped_o + over_o,
    )
    if cells.affiliate_unknown:
        # GAP-ttlk-flags-stale: the capped part needs TTLK; Quảng cáo is the ads report's own
        # figure (= capped + overlap on a known day), which does not
        report = channel_ads_input(view)
        ads = (report[CHANNEL_ADS_GMV], report[CHANNEL_ADS_ORDERS])
    return {
        "organic": (cells.gmv.get("organic"), cells.orders.get("organic")),
        "ads": ads,
        "affiliate": (cells.gmv.get("affiliate"), cells.orders.get("affiliate")),
        # GAP-ttlk-flags-stale: ads + TTLK − shop needs TTLK
        OVERLAP: (None, None) if cells.affiliate_unknown else (over_g, over_o),
        ADS_CAPPED: (capped_g, capped_o),
    }


def no_ads_figures(
    figures: Mapping[str, tuple[Decimal | None, Decimal | None]],
    gmv: Decimal | None,
    orders: Decimal | None,
) -> dict[str, tuple[Decimal | None, Decimal | None]]:
    """b1201a: a shop that runs no ads (``cost_rules.runs_no_ads``, a window fact the per-day
    writer cannot know) keeps Quảng cáo unknown, and its Organic is the registry's channel rule
    with a 0 ads figure: the total less TTLK. Only an unknown Organic is filled."""
    out = dict(figures)
    if out.get("organic", (None, None)) != (None, None):
        return out
    aff_g, aff_o = out.get("affiliate", (None, None))
    day = allocation.channel_day(
        {
            "gmv": gmv,
            "orders": orders,
            "affiliate_gmv": aff_g,
            "affiliate_orders": aff_o,
            CHANNEL_ADS_GMV: Decimal(0),
            CHANNEL_ADS_ORDERS: Decimal(0),
        }
    )
    out["organic"] = (day.gmv["organic"], day.orders["organic"])
    return out


def on_channel_days(
    rows: list[dict[str, Any]],
    figures: Mapping[str, tuple[Decimal | None, Decimal | None]] | None,
    total: Decimal | None,
) -> list[dict[str, Any]]:
    """The funnel's Organic / Quảng cáo / TTLK parent rows take :func:`channel_figures` (rule
    2, 5, 9: one ads basis, one window from the stored days, TTLK = the flagged lines) and the
    overlap line follows TTLK. Views / clicks stay the traffic report's (funnel-only). The
    Quảng cáo parent is now on the ads report's basis: no % GMV (rule 3)."""
    if figures is None:
        return rows
    out = []
    for r in rows:
        if r["parent"] is None and r["key"] in figures:
            gmv, orders = figures[r["key"]]
            base = "ads_report" if r["key"] == "ads" else r["ad_base"]
            r = {
                **_row(r["key"], None, _dec(r["views"]), _dec(r["clicks"]), orders, gmv, base),
                **{k: v for k, v in r.items() if k not in _ROW_KEYS},
            }
        if r["key"] == "ads" and r["parent"] is None and ADS_CAPPED in figures:
            r[CAPPED_GMV] = num(figures[ADS_CAPPED][0])
        if r["key"] == "affiliate" and r["parent"] is None and "affiliate" in figures:
            r = {**r, "ctor": None}  # (2d) đơn are the flagged lines, clicks the report's
        out.append(r)
        if r["key"] == "affiliate" and r["parent"] is None and OVERLAP in figures:
            gmv, orders = figures[OVERLAP]
            out.append(_row(OVERLAP, None, None, None, orders, gmv))
    if "organic" in figures:
        out = _card_is_the_organic_rest(out)
    return with_share(out, total)


#: the Organic sub-rows read from the traffic report (Thẻ sản phẩm is the derived one)
_ORGANIC_REPORT_KIDS = ("organic_shop", "organic_video", "organic_live")


def _card_is_the_organic_rest(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """(2c option A) The Organic parent's GMV / đơn are the one-calc figure; its sub-rows add up
    to it: Thẻ sản phẩm (already the derived residual child) is the parent less Trang shop, Video
    and LIVE, clamped at 0 (a derived organic cell is never negative). Views / clicks stay the
    traffic report's (funnel-only)."""
    by_key = {r["key"]: r for r in rows}
    parent, card = by_key.get("organic"), by_key.get("organic_card")
    if parent is None or card is None:
        return rows
    rest: dict[str, Decimal | None] = {}
    for field in ("gmv", "orders"):
        whole = _dec(parent[field])
        kids = [_dec(by_key[k][field]) for k in _ORGANIC_REPORT_KIDS if k in by_key]
        rest[field] = (
            None if whole is None else max(whole - sum((v for v in kids if v), ZERO), ZERO)
        )
    new_card = {
        **_row(
            "organic_card",
            card["parent"],
            _dec(card["views"]),
            _dec(card["clicks"]),
            rest["orders"],
            rest["gmv"],
            card["ad_base"],
        ),
        **{k: v for k, v in card.items() if k not in _ROW_KEYS},
    }
    return [new_card if r is card else r for r in rows]


def _dec(v: Any) -> Decimal | None:
    return None if v is None else Decimal(str(v))


# -- pure arithmetic ------------------------------------------------------------------------


def _sum(values: Sequence[Decimal | None]) -> Decimal | None:
    known = [v for v in values if v is not None]
    return sum(known, Decimal(0)) if known else None


def _minus(a: Decimal | None, b: Decimal | None) -> Decimal | None:
    return None if a is None or b is None else a - b


def _row(
    key: str,
    parent: str | None,
    views: Decimal | None,
    clicks: Decimal | None,
    orders: Decimal | None,
    gmv: Decimal | None,
    ad_base: str | None = None,
) -> dict[str, Any]:
    return {
        "key": key,
        "parent": parent,
        "views": None if views is None else int(views),
        "clicks": None if clicks is None else int(clicks),
        "ctr": frac(ratio_value("ctr", clicks=clicks, views=views)),
        "ctor": frac(ratio_value("ctor", orders=orders, clicks=clicks)),
        "aov": num(ratio_value("aov", gmv=gmv, orders=orders)),
        "gmv": num(gmv),
        "orders": num(orders),
        "ad_base": ad_base,
    }


_ROW_KEYS = frozenset(_row("k", None, None, None, None, None))


def _as_float(value: Decimal | None) -> float | None:
    return None if value is None else float(value)


def _by_source(base: FunnelBase) -> dict[str, SourceFunnel]:
    return {s.source: s for s in base.sources}


AdTypes = Mapping[str, Mapping[str, Decimal | None]]
_COUNTS = ("impressions", "clicks")


def _ad_report(
    ad_types: AdTypes | None,
) -> tuple[dict[str, Decimal | None] | None, dict[str, Decimal | None] | None]:
    """(DVHT Sản phẩm, DVHT Shop+) of the ads report (:func:`ad_report_by_class`); a livestream or
    unknown type is in neither."""
    by = ad_report_by_class(ad_types)
    return by.get(loaders.AD_PRODUCT), by.get(loaders.AD_SHOP_PLUS)


def ad_report_by_class(ad_types: AdTypes | None) -> dict[str, dict[str, Decimal | None]]:
    """C3: the ads report per ``loaders.ad_type_class`` (only the classes present): ``{"gmv",
    "orders", "spend", "impressions", "clicks"}`` each; the classes add up to the report. A count
    one of the summed types lacks is ``None``."""
    empty: dict[str, Decimal | None] = {
        "gmv": Decimal(0), "orders": Decimal(0), "spend": Decimal(0),
        "impressions": Decimal(0), "clicks": Decimal(0),
        "rate_impressions": Decimal(0), "rate_clicks": Decimal(0), "rate_orders": Decimal(0),
    }  # fmt: skip
    out: dict[str, dict[str, Decimal | None]] = {}
    for kind, cell in (ad_types or {}).items():
        target = out.setdefault(loaders.ad_type_class(kind), dict(empty))
        for k in target:
            value, have = cell.get(k), target[k]
            if k in _COUNTS:
                target[k] = None if value is None or have is None else have + Decimal(value)
            else:
                target[k] = Decimal(have or 0) + Decimal(value or 0)
    return out


def partition_channels(
    total: Decimal | None, ads: Decimal | None, affiliate: Decimal | None
) -> tuple[Decimal | None, Decimal | None, Decimal | None]:
    """C4: ``(ads, affiliate, organic)`` that add up to ``total``, affiliate first (the registry's
    ``channel_gmv_*`` order, decree 2026-11-15): affiliate is capped at the total, ads (a
    placed-order overlay) at what is left, organic = the rest. An unknown ads figure leaves ads
    and organic unknown; an unknown total, everything."""
    if total is None or ads is None:
        return ads, affiliate, None
    aff_part = min(max(affiliate or Decimal(0), Decimal(0)), total)
    ads_part = min(max(ads, Decimal(0)), total - aff_part)
    return ads_part, aff_part, total - ads_part - aff_part


def channel_overlap(
    total: Decimal | None, ads: Decimal | None, affiliate: Decimal | None
) -> Decimal | None:
    """T5-3: the excess ``partition_channels`` drops, from the registry's ``channel_overlap_gmv``
    (via :func:`allocation.channel_overlap`); ``None`` when any figure is unknown."""
    return allocation.channel_overlap(total, affiliate, ads)


def _rest(a: Decimal | None, b: Decimal | None) -> Decimal | None:
    """``a - b`` clamped at 0 (a derived organic cell is never negative); ``None`` unknown."""
    return None if a is None or b is None else max(a - b, Decimal(0))


Quad = tuple[Decimal | None, Decimal | None, Decimal | None, Decimal | None]


def card_total(base: FunnelBase) -> Quad:
    """Thẻ sản phẩm + residual (views, clicks, orders, GMV), before the ads overlay comes off."""
    src = _by_source(base)
    parts = [x for x in (src.get(CARD), src.get(RESIDUAL)) if x is not None]
    return (
        _sum([x.views for x in parts]),
        _sum([x.clicks for x in parts]),
        _sum([x.orders for x in parts]),
        _sum([x.gmv for x in parts]),
    )


def overlay_cells(
    card: Quad, a: AdShare | None, product_ads: Mapping[str, Decimal | None] | None
) -> tuple[Quad | None, Quad | None]:
    """(Thẻ sản phẩm organic, Quảng cáo) cells on ONE basis (P100 B.4a, the module table):
    without overlay clicks the Quảng cáo views AND clicks come from the ads report's product
    ads; organic views = card - overlay views (else - report impressions), organic clicks =
    card - the Quảng cáo clicks; every organic cell clamped at 0. Shared by Tổng quan
    (:func:`split_rows`) and Phân tích (``metric_view``), so both show the same cells.
    No overlay, or one that does not speak for the window (``funnel.ADS_UNKNOWN``): both
    unknown, and the ads report never stands in."""
    if a is None or a == funnel.ADS_UNKNOWN:
        return None, None
    report_imp = product_ads.get("impressions") if product_ads else None
    report_clk = product_ads.get("clicks") if product_ads else None
    ad_views, ad_clicks = a.views, a.clicks
    if ad_clicks is None and report_clk is not None:
        ad_views, ad_clicks = report_imp, report_clk
    organic = (
        _rest(card[0], a.views if a.views is not None else report_imp),
        _rest(card[1], ad_clicks),
        _rest(card[2], a.orders),
        _rest(card[3], a.gmv),
    )
    return organic, (ad_views, ad_clicks, a.orders, a.gmv)


def total_base(base: FunnelBase, platform: str = "shopee") -> FunnelBase:
    """The base whose sums are the shop (or product) total: on TikTok without the sources the
    registry keeps out of it (Tab cửa hàng overlaps the others, decision #7). Shopee: ``base``.
    A source the registry does not know is left out of the total and logged, never an error."""
    if platform == Platform.shopee:
        return base
    plat = Platform(platform)

    def counts(source: str) -> bool:
        try:
            return counts_in_total(plat, source)
        except KeyError:
            LOG.warning("unknown traffic source %r left out of the %s total", source, platform)
            return False

    return replace(base, sources=tuple(s for s in base.sources if counts(str(s.source))))


def with_reasons(rows: list[dict[str, Any]], platform: str) -> list[dict[str, Any]]:
    """R-2: a cell the platform does not give is ``None`` and the row names why
    (``unavailable``: metric -> registry reason code). Shopee rows are left untouched."""
    if platform == Platform.shopee:
        return rows
    plat = Platform(platform)
    for r in rows:
        source = _ROW_SOURCE.get(r["key"])
        if source is None:
            continue
        gaps = {
            m: reason
            for m in _CELL_METRICS
            if (reason := metric_reason(plat, source, m)) is not None
        }
        if gaps:
            for m in gaps:
                r[m] = None
            r["unavailable"] = gaps
    return rows


def split_rows(
    base: FunnelBase,
    *,
    ad_types: AdTypes | None = None,
    ads_known: bool = True,
    ads_fallback: Mapping[str, Decimal] | None = None,
    affiliate_fallback: Mapping[str, Decimal] | None = None,
    affiliate_lines: tuple[Decimal, Decimal] | None = None,
    platform: str = "shopee",
    ads_total: Decimal | None = None,
) -> list[dict[str, Any]]:
    """The channel table rows for ``base`` (the shop, or one product).

    ``ads_total`` (shop level, owner #99): the shop's ads total (Tổng quan's ``cost_ads``). The
    Livestream row and the Khác row (unknown types + the spend no type explains) follow DVHT
    Sản phẩm / DVHT Shop+ only when they spent something, so the ad rows' ``spend`` adds up to it.

    ``platform`` "tiktok" (W3, decision #7): Organic = Thẻ sản phẩm + Video + LIVE (no ads to
    take off, Tab cửa hàng shown but outside the sum, its orders / CTOR / AOV "—"), Quảng cáo
    "—" with its reason code. The default is the unchanged Shopee arithmetic.

    ``ads_fallback`` / ``affiliate_fallback`` (product level): ``{"gmv", "orders"?}`` taken from
    the ads report / the order lines when the product's funnel rows carry no ad overlay or no
    Tiếp thị liên kết source (TTLK has none: no report figure, no cell); Organic then is the
    total minus both, never below 0.

    ``affiliate_lines`` (product level, Shopee): (GMV, đơn) of the product's flagged lines, the
    TTLK đơn / GMV (D696 rule 9); the report keeps only the views / clicks (funnel-only).

    ``ad_types``: the ads report by type (shop level only). ``ads_known`` (product level): the
    shop has ad data at all, so a product without an ad figure has 0 ads instead of "no data"."""
    if platform != Platform.shopee:
        return _split_rows_tiktok(base, platform)
    src = _by_source(base)
    product_level = base.scope == "products"
    card, shop_page, aff = src.get(CARD), src.get(SHOP_PAGE), src.get(AFFILIATE)
    ads: AdShare | None = card.ads if card is not None else None
    if (ads is None or not ads.gmv) and product_level and ads_fallback is not None:
        ads = AdShare(None, None, ads_fallback.get("orders"), ads_fallback["gmv"], None)
    if ads is None and product_level and ads_known:
        ads = AdShare(Decimal(0), Decimal(0), None, Decimal(0), Decimal(0))
    if (aff is None or not aff.gmv) and product_level and affiliate_fallback is not None:
        aff = SourceFunnel(
            "lien_ket",
            None,
            None,
            affiliate_fallback.get("orders") or Decimal(0),
            affiliate_fallback["gmv"],
            None,
        )
    if product_level and affiliate_lines is not None:
        l_gmv, l_orders = affiliate_lines
        aff = (
            SourceFunnel("lien_ket", None, None, l_orders, l_gmv, None)
            if aff is None
            else replace(aff, orders=l_orders, gmv=l_gmv)
        )

    a = ads
    product_ads, shop_ads = (None, None) if product_level else _ad_report(ad_types)
    org_cell, ad_cell = overlay_cells(card_total(base), a, product_ads)
    org_card = _row("organic_card", "organic", *(org_cell or (None, None, None, None)))

    def child(key: str, s: SourceFunnel | None) -> dict[str, Any]:
        return _row(
            key,
            "organic",
            s.views if s else None,
            s.clicks if s else None,
            s.orders if s else None,
            s.gmv if s else None,
        )

    org_shop = child("organic_shop", shop_page)
    org_video = child("organic_video", src.get(VIDEO))
    org_live = child("organic_live", src.get(LIVE))
    kids = (org_card, org_shop, org_video, org_live)

    def organic(field: str) -> Decimal | None:
        values = [None if k[field] is None else Decimal(str(k[field])) for k in kids]
        # a child without data does not blank the parent unless it is the only one that could count
        return None if org_card[field] is None else _sum(values)

    org_views, org_clicks = organic("views"), organic("clicks")
    org_orders, org_gmv = organic("orders"), organic("gmv")
    if (
        product_level
        and not (card and card.gmv)
        and (ads_fallback is not None or affiliate_fallback)
    ):
        # no source breakdown at all: Organic = the product's total - ads - affiliate (>= 0)
        total_gmv = base.total("gmv")
        if total_gmv is not None:
            taken = (a.gmv if a and a.gmv is not None else Decimal(0)) + (
                aff.gmv if aff and aff.gmv is not None else Decimal(0)
            )
            org_gmv = max(total_gmv - taken, Decimal(0))
            org_card = _row("organic_card", "organic", None, None, None, org_gmv)
    rows = [_row("organic", None, org_views, org_clicks, org_orders, org_gmv), org_card]
    if not product_level or shop_page is not None:
        rows.append(org_shop)
    if not product_level or VIDEO in src:
        rows.append(org_video)
    if not product_level or LIVE in src:
        rows.append(org_live)
    base_name = "ads_report" if product_level else "traffic_overview"
    rows.append(
        _row(
            "ads",
            None,
            *(ad_cell or (None, None, None, None)),
            base_name,
        )
    )
    if not product_level:
        rows.append(_ad_row("ads_product", product_ads))
        rows.append(_ad_row("ads_shop", shop_ads))
        rows.extend(_extra_ad_rows(ad_types, ads_total))
    rows.append(
        _row(
            "affiliate",
            None,
            None,
            aff.clicks if aff else None,
            aff.orders if aff else None,
            aff.gmv if aff else None,
        )
    )
    if product_level and affiliate_lines is not None:
        # (2d) the TTLK đơn are the flagged lines and its clicks the report's: two bases, no rate
        rows = [{**r, "ctor": None} if r["key"] == "affiliate" else r for r in rows]
    if product_level:
        _partition_product_rows(rows, base.total("gmv"), base.total("orders"))
    return with_share(rows, base.total("gmv"))


#: W3.1: the rows whose figures come from the A-34 source breakdown (the sum rows included)
_BREAKDOWN_ROWS = (
    "organic",
    "organic_card",
    "organic_shop",
    "organic_video",
    "organic_live",
    "affiliate",
)
#: the sources a day with the A-34 blocks stores (the residual alone is stored without them)
BREAKDOWN_SOURCES = (CARD, SHOP_PAGE, LIVE, VIDEO, AFFILIATE)


def breakdown_missing(base: FunnelBase, platform: str) -> bool:
    """W3.1 (decision #28 Q2/Q3): a TikTok shop whose window has no day with the A-34 source
    breakdown -- no source reports any traffic, yet the residual holds the days' đơn / GMV. Every
    source is then "—" (never 0) and the gap is the whole total. A window with even one breakdown
    day is mixed: each source is the sum over the days that have it. Product scopes and Shopee
    never are."""
    if platform == Platform.shopee or base.scope != "shop":
        return False
    src = _by_source(base)
    gap = src.get(RESIDUAL)
    if gap is None or not (gap.orders or gap.gmv):
        return False
    return all(src[k].views is None for k in BREAKDOWN_SOURCES if k in src)


def gap_row(base: FunnelBase) -> dict[str, Any] | None:
    """The TikTok Chênh lệch nguồn row: the total minus the four sources, only when it is not
    0 (a window with the breakdown on every day has none)."""
    gap = _by_source(base).get(RESIDUAL)
    if gap is None or not (gap.orders or gap.gmv):
        return None
    return _row(RESIDUAL, None, None, None, gap.orders, gap.gmv)


def _blank_missing(rows: list[dict[str, Any]]) -> None:
    for r in rows:
        if r["key"] in _BREAKDOWN_ROWS:
            for m in _CELL_METRICS:
                r[m] = None
            r["share"] = None
            r["unavailable"] = {m: REASON_SOURCE_BREAKDOWN_MISSING for m in _CELL_METRICS}


def _split_rows_tiktok(base: FunnelBase, platform: str) -> list[dict[str, Any]]:
    """The TikTok channel table (decision #7): the four A-34 sources add up to the total, Tab cửa
    hàng is a row beside them, Quảng cáo is "—". No ads overlay, residual or fallback exists."""
    src = _by_source(base)
    product_level = base.scope == "products"
    total = total_base(base, platform)

    def child(key: str, s: SourceFunnel | None) -> dict[str, Any]:
        return _row(
            key,
            "organic",
            s.views if s else None,
            s.clicks if s else None,
            s.orders if s else None,
            s.gmv if s else None,
        )

    org_card = child("organic_card", src.get(CARD))
    org_shop = child("organic_shop", src.get(SHOP_PAGE))
    org_video = child("organic_video", src.get(VIDEO))
    org_live = child("organic_live", src.get(LIVE))
    in_sum = (org_card, org_video, org_live)

    def organic(field: str) -> Decimal | None:
        values = [None if k[field] is None else Decimal(str(k[field])) for k in in_sum]
        return None if org_card[field] is None else _sum(values)

    aff = src.get(AFFILIATE)
    rows = [
        _row(
            "organic",
            None,
            organic("views"),
            organic("clicks"),
            organic("orders"),
            organic("gmv"),
        ),
        org_card,
    ]
    if not product_level or SHOP_PAGE in src:
        rows.append(org_shop)
    if not product_level or VIDEO in src:
        rows.append(org_video)
    if not product_level or LIVE in src:
        rows.append(org_live)
    base_name = "ads_report" if product_level else "traffic_overview"
    rows.append(_row("ads", None, None, None, None, None, base_name))
    if not product_level:
        rows.append(_ad_row("ads_product", None))
        rows.append(_ad_row("ads_shop", None))
    # rule 9 (coordinator ruling 2026-12-26): TTLK đơn / GMV are flagged affiliate order lines;
    # TikTok's figure here is the analytics traffic source (A-34 lien_ket), so they read unknown,
    # as Chat does. Views / clicks stay the traffic report's (funnel-only)
    rows.append(
        _row(
            "affiliate",
            None,
            aff.views if aff else None,
            aff.clicks if aff else None,
            None,
            None,
        )
    )
    gap = gap_row(base) if not product_level else None
    if gap is not None:
        rows.append(gap)
    rows = with_reasons(with_share(rows, total.total("gmv")), platform)
    if breakdown_missing(base, platform):
        _blank_missing(rows)
    return rows


def _partition_product_orders(
    ads: dict[str, Any],
    aff: dict[str, Any],
    org: dict[str, Any],
    total: Decimal | None,
) -> None:
    """Batch 7 D1 guard: the đơn of Organic / Quảng cáo / TTLK never add up past the total and
    Organic is never negative, the same affiliate-first cap as the GMV (an order with a TTLK marker
    is TTLK's only). Skipped (left as read) while any figure is unknown."""
    cells = [r["orders"] for r in (ads, aff, org)]
    if total is None or ads["orders"] is None or org["orders"] is None:
        return
    a_part, f_part, o_part = partition_channels(
        total,
        Decimal(str(ads["orders"])),
        None if aff["orders"] is None else Decimal(str(aff["orders"])),
    )
    if a_part is None or o_part is None or cells[0] is None:
        return
    ads["overlay_orders"] = ads["orders"]
    ads["orders"] = num(a_part)
    if aff["orders"] is not None:
        aff["orders"] = num(f_part)
    org["orders"] = num(o_part)


def _partition_product_rows(
    rows: list[dict[str, Any]], total: Decimal | None, total_orders: Decimal | None = None
) -> None:
    """C4: a product's Organic / Quảng cáo / Tiếp thị liên kết GMV add up to its GMV. The
    sources are read from different bases (the ads report is placed orders), so their sum can pass
    the GMV (prod: 105 %); Quảng cáo is capped, Tiếp thị liên kết takes what is left of the
    cap, Organic is the rest. The raw ads figure stays on the row as ``overlay_gmv``."""
    by = {r["key"]: r for r in rows}
    ads, aff, org = by.get("ads"), by.get("affiliate"), by.get("organic")
    if total is None or ads is None or aff is None or org is None or ads["gmv"] is None:
        return
    a_part, f_part, o_part = partition_channels(
        total, Decimal(str(ads["gmv"])), None if aff["gmv"] is None else Decimal(str(aff["gmv"]))
    )
    if a_part is None or o_part is None:
        return
    ads["overlay_gmv"] = ads["gmv"]
    ads["overlap_gmv"] = num(
        channel_overlap(
            total,
            Decimal(str(ads["gmv"])),
            None if aff["gmv"] is None else Decimal(str(aff["gmv"])),
        )
    )
    ads["gmv"] = num(a_part)
    if aff["gmv"] is not None:
        aff["gmv"] = num(f_part)
    org["gmv"] = num(o_part)
    _partition_product_orders(ads, aff, org, total_orders)
    kids = [by[k] for k in ("organic_shop", "organic_video", "organic_live") if k in by]
    card = by.get("organic_card")
    if card is not None:
        # the Thẻ sản phẩm child is the drill-down remainder of Organic
        rest = o_part - sum(
            (Decimal(str(k["gmv"])) for k in kids if k["gmv"] is not None), Decimal(0)
        )
        card["gmv"] = num(max(rest, Decimal(0)))


def with_share(rows: list[dict[str, Any]], total: Decimal | None) -> list[dict[str, Any]]:
    """Each row's ``share`` of the total GMV (traffic-overview base); ``None`` for ads-report rows
    and when the total is unknown or 0."""
    for r in rows:
        r["share"] = (
            frac(Decimal(str(r["gmv"])) / total)
            if total is not None
            and total > 0
            and r["gmv"] is not None
            and r["ad_base"] != "ads_report"
            else None
        )
    return rows


def ad_rate_basis(
    cell: Mapping[str, Decimal | None],
) -> tuple[Decimal | None, Decimal | None, Decimal | None]:
    """(impressions, clicks, orders) the DVHT CTR / CTOR stand on: the days that carry both
    impressions and clicks (every day has them -> the window's own totals). No such day (or a
    cell built without them) -> the window totals, whose ``None`` clicks leave the rates unknown."""
    imp = cell.get("rate_impressions")
    if imp is None or imp <= 0:
        orders = cell.get("orders")
        return cell.get("impressions"), cell.get("clicks"), orders
    return imp, cell.get("rate_clicks"), cell.get("rate_orders")


def _extra_ad_rows(ad_types: AdTypes | None, ads_total: Decimal | None) -> list[dict[str, Any]]:
    """Owner #99 (3): the Livestream and Khác rows, each only when its spend is above 0. Khác =
    the unknown types plus whatever of ``ads_total`` no type of the report explains."""
    by = ad_report_by_class(ad_types)
    live = by.get(loaders.AD_LIVESTREAM)
    other = dict(by.get(loaders.AD_UNKNOWN) or {})
    typed = sum(
        (Decimal(c.get("spend") or 0) for k, c in by.items() if k != loaders.AD_UNKNOWN),
        Decimal(0),
    )
    if ads_total is not None:
        other["spend"] = ads_total - typed
        other.setdefault("gmv", Decimal(0))
        other.setdefault("orders", Decimal(0))
    out = []
    for key, cell in (("ads_livestream", live), ("ads_other", other or None)):
        if cell is None or Decimal(cell.get("spend") or 0) <= 0:
            continue
        row = _ad_row(key, cell)
        row["label"] = AD_ROW_LABELS[key]
        out.append(row)
    return out


def _ad_row(key: str, cell: Mapping[str, Decimal | None] | None) -> dict[str, Any]:
    """A DVHT row on the ads report's own basis: Lượt xem = impressions, CTR = clicks ÷
    impressions, CTOR = orders ÷ clicks (broad orders, the report's basis). The rates use
    :func:`ad_rate_basis` (days with both counts), so a day without clicks leaves them known."""
    if cell is None:
        return {**_row(key, "ads", None, None, None, None, "ads_report"), "spend": None}
    row = _row(
        key,
        "ads",
        cell.get("impressions"),
        cell.get("clicks"),
        cell["orders"],
        cell["gmv"],
        "ads_report",
    )
    imp, clk, orders = ad_rate_basis(cell)
    row["ctr"] = frac(rate_div(clk, imp))
    row["ctor"] = frac(rate_div(orders, clk))
    row["spend"] = num(cell.get("spend"))
    return row


def weakest_metric(values: Mapping[str, Mapping[str, float | None]], product_id: str) -> str | None:
    """The funnel metric of ``product_id`` furthest below the shop's own median.

    ``values``: product id -> {views, ctr, ctor, aov}. For each metric the median is taken over
    the products that have a value (at least :data:`MIN_PRODUCTS_FOR_MEDIAN` of them, else the
    metric is skipped); the product's gap is ``value / median``. The weakest metric is the one
    with the smallest ratio strictly under 1; ``None`` when no metric is below its median or none
    can be compared. Lượt xem × CTR × CTOR = đơn, so "orders" is never named separately."""
    mine = values.get(product_id, {})
    worst: tuple[float, str] | None = None
    for metric in _METRICS:
        have = [x for v in values.values() if (x := v.get(metric)) is not None]
        value = mine.get(metric)
        if value is None or len(have) < MIN_PRODUCTS_FOR_MEDIAN:
            continue
        median = statistics.median(have)
        if median <= 0:
            continue
        ratio = value / median
        if ratio < 1 and (worst is None or ratio < worst[0]):
            worst = (ratio, metric)
    return None if worst is None else worst[1]


# -- loaders --------------------------------------------------------------------------------


async def _updated_at(session: AsyncSession, shop_id: uuid.UUID) -> str | None:
    stamp = (
        await session.execute(
            select(
                func.max(
                    func.coalesce(
                        IngestDatasetStatus.last_captured_at, IngestDatasetStatus.last_ingest_at
                    )
                )
            ).where(IngestDatasetStatus.shop_id == shop_id)
        )
    ).scalar()
    if stamp is None:
        return None
    return stamp.isoformat() if isinstance(stamp, datetime) else str(stamp)


async def _load(
    session: AsyncSession,
    shop_id: uuid.UUID,
    *,
    period: str,
    month: str | None,
    start: date | None,
    end: date | None,
    as_of: date | None,
) -> tuple[Any, PeriodView, Window]:
    ctx, view, window, _ = await _load_pick(
        session, shop_id, period=period, month=month, start=start, end=end, as_of=as_of
    )
    return ctx, view, window


async def _load_pick(
    session: AsyncSession,
    shop_id: uuid.UUID,
    *,
    period: str,
    month: str | None,
    start: date | None,
    end: date | None,
    as_of: date | None,
) -> tuple[Any, PeriodView, Window, Any]:
    """The window's view; the fourth item is the default period's pick (``period`` ``auto``)."""
    from juli_backend.services.shopee_analytics.queries import NoShopeeData, resolve_screen_window

    window, pick = await resolve_screen_window(
        session, shop_id, period=period, month=month, start=start, end=end, as_of=as_of
    )
    if window is None:
        raise NoShopeeData(str(shop_id))
    ctx = await loaders.load_context(session, shop_id)
    ctx = replace(ctx, rules=ctx.rules.for_month(f"{window.end:%Y-%m}"))
    view = await service.load_view(session, shop_id, ctx, window, funnel=True)
    return ctx, view, window, pick


def _product_ads(
    view: PeriodView, product_id: str | None, ads_known: bool
) -> dict[str, Decimal] | None:
    """The product's DVHT figures of the ads report (by item id), for a product whose funnel rows
    carry no ad overlay. ``None`` without a product, without ad data, or without a report row."""
    if product_id is None or not ads_known:
        return None
    fig = view.ads.product_figures.get(product_id)
    return None if fig is None or fig.gmv is None else {"gmv": fig.gmv}


def _offers_cost(view: PeriodView, product_id: str | None) -> Decimal | None:
    """Ưu đãi, one combined cost (#46): Chương Trình Của Shop (khuyến mãi / flash sale) + combo /
    Deal Sốc + the shop voucher the SELLER bore (settlement ``seller_voucher_borne``, never the
    buyer-side voucher share; ``ProfitBreakdown.offer_cost``). ``None`` without order lines."""
    pairs = [(ln, pb) for ln, pb in view.pairs if product_id is None or ln.product_id == product_id]
    if not pairs:
        return None
    return offers_cost(pairs, basis=view.pairs)


# -- P7 (#42 / #46 / #49): the profit split Organic / Quảng cáo / TTLK ---------------------------

#: the split's columns (registry ids where one exists); every one adds up over the channels
SPLIT_COLUMNS = (
    "gmv", "orders", "net_revenue", "cost_offers", "contribution", "cost_ads", "cost_affiliate",
    "profit",
)  # fmt: skip
#: GAP-ttlk-flags-stale: the split columns computed from the TTLK partition (the sources' own
#: costs, ``cost_ads`` and ``cost_affiliate``, are not)
TTLK_SPLIT_COLUMNS = tuple(c for c in SPLIT_COLUMNS if c not in ("cost_ads", "cost_affiliate"))
SPLIT_CHANNELS = ("organic", "ads", "affiliate")
#: the Organic and Quảng cáo cells that are unknown while an advertised product has no ad sales
#: figure (owner 01/12); Quảng cáo keeps its cost, a channel's own zero costs stay 0. GMV and đơn
#: are not in it: they are Shopee's traffic report figures, the same cells as the workbook
UNKNOWN_WITHOUT_AD_SALES = (
    "net_revenue", "cost_offers", "contribution", "profit",
)  # fmt: skip
#: the shop's remainder no product owns: ads of no product, other marketing (its own row)
UNATTRIBUTED = "unattributed"
KHAC = "khac"  # a product's own total less its channel rows (registry basis only)


def _zero_row() -> dict[str, Decimal]:
    return dict.fromkeys(SPLIT_COLUMNS, ZERO)


def _sums(
    pairs: Sequence[tuple[Any, Any]], basis: Sequence[tuple[Any, Any]] | None = None
) -> dict[str, Decimal]:
    """GMV and đơn of the sale lines; doanh thu thực and Lợi nhuận đóng góp of the covered lines
    (every cost known); Ưu đãi (the combined seller cost, ``ProfitBreakdown.offer_cost``) of the
    known orders; the affiliate commission of the covered lines."""
    sale = [ln for ln, _ in pairs if counts_in_product_sales(ln)]
    unknown = unknown_orders(pairs if basis is None else basis)
    known = [pb for ln, pb in pairs if covered(pb) and ln.order_id not in unknown]
    return {
        "gmv": sum((ln.order_value for ln in sale), ZERO),
        "orders": Decimal(len({ln.order_id for ln in sale})),
        "net_revenue": sum((pb.revenue for pb in known), ZERO),
        "cost_offers": offers_cost(pairs, basis=basis) or ZERO,
        "contribution": sum((pb.organic_contribution or ZERO for pb in known), ZERO),
        "cost_affiliate": affiliate_cost(pairs, basis=basis) or ZERO,
    }


def split_scope(
    pairs: Sequence[tuple[Any, Any]],
    *,
    ads_gmv: Decimal | None,
    ads_spend: Decimal | None,
    basis: Sequence[tuple[Any, Any]] | None = None,
) -> dict[str, dict[str, Decimal]]:
    """One scope (a product, or lines no product owns) split into Organic / Quảng cáo / TTLK
    (owner decision #49):

    - TTLK = the affiliate lines, exactly (their GMV, đơn, doanh thu thực, Ưu đãi, đóng góp,
      commission).
    - The rest (N): s = min(1, GMV_QC ÷ GMV_N), GMV_QC = the ads report's GMV of the scope (the M
      rule); Quảng cáo = s x each of N's columns (GMV, đơn, doanh thu thực, Ưu đãi, đóng góp)
      plus the scope's ads spend; Organic = N − Quảng cáo. No ads report row: s = 0.
    - Lợi nhuận ròng of a channel = its đóng góp − its QC − its AFF; TTLK's AFF is the scope's
      whole settlement commission (D695 rule 1 / 7).
    Every column adds up to the scope's total exactly."""
    aff = _sums([(ln, pb) for ln, pb in pairs if ln.affiliate], basis or pairs)
    rest = _sums([(ln, pb) for ln, pb in pairs if not ln.affiliate], basis or pairs)
    s = ZERO
    if ads_gmv is not None and ads_gmv > 0 and rest["gmv"] > 0:
        s = min(Decimal(1), ads_gmv / rest["gmv"])
    ads = {k: v * s for k, v in rest.items() if k != "cost_affiliate"}
    organic = {k: rest[k] - ads[k] for k in ads}
    out = {
        "organic": {**_zero_row(), **organic},
        "ads": {**_zero_row(), **ads, "cost_ads": ads_spend or ZERO},
        "affiliate": {**_zero_row(), **aff},
    }
    # an affiliate line's commission is TTLK's cost; a non-affiliate line carries none
    out["organic"]["cost_affiliate"] = ZERO
    out["ads"]["cost_affiliate"] = ZERO
    # D695 rule 1 / 7: TTLK's cost is the scope's whole settlement deduction, the commission of
    # orders without the affiliate flag included (their GMV stays in the rest)
    out["affiliate"]["cost_affiliate"] = affiliate_cost(pairs, basis=basis or pairs) or ZERO
    for row in out.values():
        row["profit"] = row["contribution"] - row["cost_ads"] - row["cost_affiliate"]
    return out


def _add_rows(a: dict[str, Decimal], b: Mapping[str, Decimal]) -> dict[str, Decimal]:
    return {k: a[k] + b.get(k, ZERO) for k in SPLIT_COLUMNS}


def has_profit(platform: str) -> bool:
    """Does ``platform`` have Lợi nhuận ròng at all (a registry source)? D23: a platform
    without one gets ``profit_split`` ``None``, never a split of zeros. A platform whose ads spend
    is unknown (TikTok until the Business API scope) has none either: the one ads gate."""
    return platform in METRICS["profit"].sources and ads_gate.ads_unknown(platform) is None


def _reconcile_to_kpi(
    rows: dict[str, dict[str, Decimal]],
    pairs: Sequence[tuple[Any, Any]],
    kpi_gmv: Decimal | None,
    kpi_orders: Decimal | None,
) -> None:
    """Decision #55 Q1: the GMV and đơn columns add up to the Tổng quan KPI totals. TTLK = the
    affiliate sale lines (đơn deduplicated per order); Quảng cáo = the ads-report share of the
    rest (``rows['ads']``, the M rule, as built per product); both capped by
    :func:`partition_channels`; Organic = the KPI total minus them. Profit columns are untouched
    (line based). A KPI total that is ``None`` leaves that column on the lines."""
    sale = [(ln, pb) for ln, pb in pairs if counts_in_product_sales(ln)]
    aff = [ln for ln, _ in sale if ln.affiliate]
    rest = [ln for ln, _ in sale if not ln.affiliate]
    aff_gmv = sum((ln.order_value for ln in aff), ZERO)
    aff_orders = Decimal(len({ln.order_id for ln in aff}))
    rest_gmv = sum((ln.order_value for ln in rest), ZERO)
    rest_orders = Decimal(len({ln.order_id for ln in rest}))
    share = ZERO if rest_gmv <= 0 else min(Decimal(1), rows["ads"]["gmv"] / rest_gmv)
    ads_gmv = rows["ads"]["gmv"]
    ads_orders = (rest_orders * share).to_integral_value()
    for col, total, ads, a in (
        ("gmv", kpi_gmv, ads_gmv, aff_gmv),
        ("orders", kpi_orders, ads_orders, aff_orders),
    ):
        if total is None:
            continue
        ads_part, aff_part, organic = partition_channels(total, ads, a)
        rows["ads"][col] = ads_part or ZERO
        rows["affiliate"][col] = aff_part or ZERO
        rows["organic"][col] = organic or ZERO


def _ad_sales(view: PeriodView, product_id: str) -> Decimal | None:
    """The product's ads-report sales (direct, else broad); ``None`` = the report gives none."""
    fig = view.ads.product_figures.get(product_id)
    if fig is None:
        return None
    return fig.direct_gmv if fig.direct_gmv is not None else fig.gmv


def _ad_sales_unknown(view: PeriodView, product_id: str | None) -> bool:
    """A product of the scope (sold or not) has ad spend and no ad sales figure, so how much of
    the non-affiliate sales its ads brought is unknown. A figure of 0 is known."""
    return any(
        pp.ad_spend > 0 and _ad_sales(view, pid) is None
        for pid, pp in view.profit.products.items()
        if product_id is None or pid == product_id
    )


def _shop_ads_gmv(view: PeriodView) -> Decimal | None:
    """The shop's whole ads GMV (the daily ads report) -- the stand-in at shop level while a
    product's own ad sales are unknown. Only when every day of the window has an ad figure
    (``missing_days`` empty); otherwise ``None`` and the cells stay unknown."""
    daily = getattr(getattr(view, "data", None), "ads_daily", None)
    if daily is None or daily.missing_days or daily.gmv is None:
        return None
    return Decimal(daily.gmv)


def profit_split(
    view: PeriodView,
    product_id: str | None = None,
    *,
    kpi_gmv: Decimal | None = None,
    kpi_orders: Decimal | None = None,
    streams: Mapping[str, tuple[Decimal | None, Decimal | None]] | None = None,
) -> dict[str, Any]:
    """Tổng quan's Organic / Quảng cáo / TTLK split (P7) of the shop or one product.

    Product level: :func:`split_scope` on its lines, its ads report GMV (direct, else broad) and
    its ad cost (``ProductProfit.ad_spend``, the M rule). Shop level: the SUM of every product's
    split (so Σ products = shop per channel) plus the ``unattributed`` row -- the ads no product
    owns (total campaign spend − the products' ad cost) and the other marketing costs -- stated
    as its own row, never dropped. ``total`` = the rows' sum. With ``kpi_gmv`` / ``kpi_orders``
    (the Tổng quan KPI totals of the same scope) the GMV and đơn columns are reconciled to them
    (:func:`_reconcile_to_kpi`).

    ``streams`` (the screen and the workbook): ``{channel: (gmv, đơn)}``, the channel cards of the
    same scope, i.e. Shopee's traffic report. The GMV and đơn cells of the three channels are
    those figures (``None`` = the report gives none: a dash); commission and profit stay line
    based, the total stays the scope's own.

    At shop level, while a product's ad sales are unknown but the daily ads report covers every
    day of the window, the shop's Quảng cáo is split by that report's GMV (:func:`_shop_ads_gmv`)
    in one scope and the cells are known; a product level answer keeps its null.

    While a product of the scope has ad spend and no ad sales figure, Organic and Quảng cáo are
    ``None`` in :data:`UNKNOWN_WITHOUT_AD_SALES` (never a share of 0). TTLK, the unattributed row
    and the total are unaffected."""
    by_product: dict[str, list[tuple[Any, Any]]] = {}
    for ln, pb in view.pairs:
        if product_id is None or ln.product_id == product_id:
            by_product.setdefault(ln.product_id, []).append((ln, pb))
    if product_id is not None and product_id not in by_product:
        by_product[product_id] = []
    rows = {ch: _zero_row() for ch in SPLIT_CHANNELS}
    claimed = ZERO
    shop_ads = _shop_ads_gmv(view) if product_id is None and _ad_sales_unknown(view, None) else None
    for pid, pairs in sorted(by_product.items()):
        gmv = _ad_sales(view, pid)
        pp = view.profit.products.get(pid)
        spend = None if pp is None else pp.ad_spend
        claimed += spend or ZERO
        if shop_ads is not None:
            continue
        for ch, row in split_scope(pairs, ads_gmv=gmv, ads_spend=spend, basis=view.pairs).items():
            rows[ch] = _add_rows(rows[ch], row)
    if shop_ads is not None:
        every = [pb for pairs in by_product.values() for pb in pairs]
        rows = split_scope(every, ads_gmv=shop_ads, ads_spend=claimed, basis=view.pairs)
    if kpi_gmv is not None or kpi_orders is not None:
        scope = [p for p in view.pairs if product_id is None or p[0].product_id == product_id]
        _reconcile_to_kpi(rows, scope, kpi_gmv, kpi_orders)
    unattributed = _zero_row()
    if product_id is None:
        ads_rest = view.profit.total_ad_spend - claimed
        other = view.profit.other_marketing_costs
        unattributed["cost_ads"] = ads_rest
        unattributed["profit"] = -ads_rest - other
        unattributed["other_marketing"] = other
    total = _zero_row()
    for row in (*rows.values(), unattributed):
        total = _add_rows(total, row)

    def js(row: Mapping[str, Decimal]) -> dict[str, Any]:
        return {k: num(v) for k, v in row.items()}

    shown = {ch: js(r) for ch, r in rows.items()}
    for ch, (s_gmv, s_orders) in (streams or {}).items():
        if ch in shown:
            shown[ch]["gmv"], shown[ch]["orders"] = num(s_gmv), num(s_orders)
    if shop_ads is not None and shown["ads"]["gmv"] is None:
        shown["ads"]["gmv"] = num(shop_ads)
    if shop_ads is None and _ad_sales_unknown(
        view, product_id
    ):  # after the totals, so they are the known figures
        for ch in ("organic", "ads"):
            shown[ch].update(dict.fromkeys(UNKNOWN_WITHOUT_AD_SALES))
    return {
        "level": "shop" if product_id is None else "product",
        "columns": list(SPLIT_COLUMNS),
        "rows": shown,
        UNATTRIBUTED: None if product_id is not None else js(unattributed),
        "total": js(total),
    }


#: ETL-G1 gap 1 (Q233 (1)): Ưu đãi is shown as its own line, never inside Tổng chi phí: the
#: revenue (doanh thu thực) is already after the offers
OFFERS_DISPLAY_LABEL = "Ưu đãi (đã trừ trong DT thực)"


def kpis_of(
    gmv: Decimal | None,
    orders: Decimal | None,
    profit: Decimal | None,
    cost_ads: Decimal | None,
    cost_affiliate: Decimal | None,
    cost_offers: Decimal | None,
    ladder: Ladder | None = None,
) -> dict[str, Any]:
    """Tổng quan's KPIs (decision #44). ``cost_marketing`` = Quảng cáo (ads report) + Tiếp thị
    liên kết + Ưu đãi (``None`` when any of the three is unknown). With the scope's ``ladder``
    (the registry's ladder on its covered lines): Lợi nhuận gộp / đóng góp, the three margins,
    ``cost_total`` = Tổng chi phí (giá vốn + đóng gói + phí + vận chuyển + QC + AFF + khác; no
    Ưu đãi, already out of doanh thu thực: ETL-G1 gap 1, shown apart under
    :data:`OFFERS_DISPLAY_LABEL`) and ROI = Lợi nhuận ròng ÷ Tổng chi phí. No ladder:
    ``cost_total`` / ROI are ``None`` (never ÷ the marketing costs)."""
    marketing = cost_rules.marketing_cost(cost_ads, cost_affiliate, cost_offers)

    def lv(mid: str) -> Decimal | None:
        return None if ladder is None else ladder.get(mid)

    total = lv("cost_total")
    roi = None if profit is None or total is None else rate_div(profit, total)
    out = {
        "gmv": num(gmv),
        "orders": num(orders),
        "profit": num(profit),
        "cost_total": num(total),
        "cost_marketing": num(marketing),
        "cost_ads": num(cost_ads),
        "cost_affiliate": num(cost_affiliate),
        "cost_offers": num(cost_offers),
        "cost_offers_label": OFFERS_DISPLAY_LABEL,
        "roi": frac(roi, 4),
    }
    for mid in ("cost_cogs", "cost_packaging", "cost_fees", "cost_shipping", "cost_other"):
        out[mid] = num(lv(mid))
    for mid in ("gross_profit", "contribution"):
        out[mid] = num(lv(mid))
    for mid in ("margin_gross", "margin_contribution", "margin"):
        v = lv(mid)
        out[f"{mid}_pct"] = None if v is None else float(v * 100)
    return out


def gold_commission(view: PeriodView, product_id: str | None = None) -> Decimal | None:
    """THE affiliate cost of a scope on a stored window (GAP-walk-n1..n3, D695 rule 1): the
    settlement commission of its gold days (the shop's ``shop_metrics_daily`` sum, a product's
    own ``product_metrics_daily`` rows), the one figure the TTLK tile, the channel table's Hoa
    hồng TTLK column and the profit take. ``None`` when the view keeps the line computation
    (:func:`gold_window` is ``None``) or no stored day states it: the caller's line figure then
    stands. A stored 0 states nothing either (a day or product with no known order stores 0
    everywhere, ``materialize.product_components``): unknown vs 0 stays the lines' fact
    (``cost_rules``). A view without loaded data (an allocation over bare lines) has no gold
    days."""
    if getattr(view, "data", None) is None:
        return None
    gold = gold_window(view)
    if gold is None:
        return None
    if product_id is None:
        got = gold.get("affiliate_commission")
    else:
        stored = view.data.stored
        row = None if stored is None else stored.products.get(product_id)
        got = None if row is None else row.affiliate_commission
    return got if got is not None and got > 0 else None


def _on_gold_commission(split: dict[str, Any], commission: Decimal | None) -> None:
    """The split's TTLK row (and its total) take the scope's gold commission
    (:func:`gold_commission`); its profit moves by the same difference, so the rows still add
    up to the total."""
    if commission is None:
        return
    for row in (split["rows"]["affiliate"], split["total"]):
        old = row.get("cost_affiliate")
        if old is None:
            continue
        delta = commission - Decimal(str(old))
        row["cost_affiliate"] = num(commission)
        if row.get("profit") is not None:
            row["profit"] = num(Decimal(str(row["profit"])) - delta)


#: R1: every profit level of a KPI block that is "—" outside the 70-100 % known share
WITHHELD_KPIS = (
    "profit", "gross_profit", "contribution", "margin_gross_pct", "margin_contribution_pct",
    "margin_pct", "roi",
)  # fmt: skip


def _kpis(
    view: PeriodView,
    base: FunnelBase,
    product_id: str | None,
    platform: str = "shopee",
    *,
    no_ads: bool = False,
    quiet: bool = False,
) -> dict[str, Any]:
    """The KPIs of one scope. ``no_ads`` / ``quiet``: the true-zero facts of ``cost_rules`` (the
    shop runs no ads; a product without an order). The ladder (Tổng chi phí, ROI, margins) keeps
    its own inputs: the rule is about the four marketing figures."""
    base = total_base(base, platform)
    withheld = False
    if product_id is None:
        fig = shop_profit_of(view)
        profit, withheld = fig.profit, fig.withheld
        ads_cost: Decimal | None = view.profit.total_ad_spend
        other: Decimal | None = view.profit.other_marketing_costs
    else:
        pp = view.profit.products.get(product_id)
        profit = None if pp is None else pp.profit
        withheld = pp is not None and not product_profit_reliable(pp)  # R1: its own known share
        ads_cost = None if pp is None else pp.ad_spend
        other = ZERO
    pairs = [(ln, pb) for ln, pb in view.pairs if product_id is None or ln.product_id == product_id]
    gold = gold_window(view) if product_id is None else None
    ladder = (
        None
        if not pairs
        else ladder_of(
            pairs, ads_spend=ads_cost, other_marketing=other, profit=profit, basis=view.pairs
        )
        if gold is None
        # R3 (D468b): the shop window's ladder is the registry over its summed gold days
        else gold_ladder(gold, ads_spend=ads_cost, other_marketing=other, profit=profit)
    )
    shown_ads = cost_rules.read_ads_cost(view, ads_cost)
    shown_affiliate = affiliate_cost(pairs, basis=view.pairs)
    shown_offers = _offers_cost(view, product_id)
    settled = gold_commission(view, product_id)
    if settled is not None:  # GAP-walk-n1 / n3: the gold days' commission, never the lines'
        shown_affiliate = settled
    if gold is not None and shown_offers is not None:
        # the amounts are the gold days'; unknown vs 0 stays the lines' fact (cost_rules)
        shown_offers = offers_of(gold)
    if platform == Platform.shopee:  # the zeros stand on Shopee's affiliate mark and ads report
        shown_ads, shown_affiliate, shown_offers = cost_rules.true_zero_costs(
            shown_ads, shown_affiliate, shown_offers, pairs,
            zero=ZERO, no_ads=no_ads, quiet=quiet,
        )  # fmt: skip
    out = kpis_of(
        base.total("gmv"),
        base.total("orders"),
        profit,
        shown_ads,
        shown_affiliate,
        shown_offers,
        ladder,
    )
    if withheld:  # R1: the ladder would recompute its own net profit, margin and ROI
        out.update(dict.fromkeys(WITHHELD_KPIS))
    return out


def plan_block_of(r: Mapping[str, Any]) -> dict[str, Any]:
    """The Tổng quan ``plan`` block of a ``month_plan.range_plan`` answer."""

    def bar(key: str) -> dict[str, Any]:
        return {
            "now": r[f"actual_{key}"],
            "goal": r[f"goal_{key}"],
            "baseline": r[f"baseline_{key}"],
            "uplift": r[f"uplift_{key}"],
            "ahead": r[f"ahead_{key}"],
        }

    return {
        "product_id": r.get("product_id"),
        "from": r["from"],
        "to": r["to"],
        "days": r["days"],
        "day": r["day"],
        "today_marker": r["today_marker"],
        "gmv": bar("gmv"),
        "profit": bar("profit"),
    }


async def _plan_block(
    session: AsyncSession,
    shop_id: uuid.UUID,
    view: PeriodView | None,
    window: Window,
    product_id: str | None = None,
    plan_last: date | None = None,
    now: datetime | None = None,
) -> dict[str, Any] | None:
    """The Kế hoạch card of the selected period: actual vs the goal built from the RUNNING cards
    of Kế hoạch (``month_plan.range_plan``; no goal when no card is running)."""
    from juli_backend.services.shopee_recommendations import month_plan

    try:
        r = await month_plan.range_plan(
            session,
            shop_id,
            window.start,
            plan_last or window.end,
            scope=month_plan.SCOPE_RUNNING,
            # the request's own clock, so the plans it already read are reused (request memo)
            now=now or datetime.now(UTC),
            actual_to=window.end,
            view=view,
            product_id=product_id,
        )
    except RowsNotMaterialized:
        return None
    return plan_block_of(r)


async def _funnel_rows(
    session: AsyncSession, shop_id: uuid.UUID, view: PeriodView, window: Window
) -> funnel.FunnelRows:
    rows = view.data.funnel
    return rows if rows is not None else await funnel.load_rows(session, shop_id, window)


def _figures(
    shop_id: uuid.UUID,
    view: PeriodView,
    rows: funnel.FunnelRows,
    product_id: str | None,
    platform: str = "shopee",
    *,
    no_ads: bool = False,
    cells: ChannelCells | None = None,
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """The channel rows and KPIs of a scope. ``cells`` (the shop scope): the window's stored
    channel days, whose figures the Organic / Quảng cáo / TTLK rows and the overlap line show
    (:func:`on_channel_days`)."""
    ids = (product_id,) if product_id else ()
    base = funnel.base_from_rows(
        rows, str(shop_id), item_ids=ids, day_totals=platform == Platform.shopee
    )
    shop_card = _by_source(funnel.base_from_rows(rows, str(shop_id))).get(CARD)
    ads_known = shop_card is not None and shop_card.ads is not None
    ad_types = view.data.ads_daily.by_type
    body = split_rows(
        base,
        ad_types=None if product_id else ad_types,
        ads_known=ads_known,
        ads_fallback=_product_ads(view, product_id, ads_known),
        affiliate_lines=_lines_of(view, product_id) if product_id else None,
        platform=platform,
        ads_total=None if product_id else view.profit.total_ad_spend,
    )
    if product_id is None and platform == Platform.shopee:
        figures = channel_figures(cells, view)
        if figures is None:  # no stored days: TTLK is still the flagged lines (rule 9)
            aff_gmv, aff_orders = flagged_affiliate(view.pairs)
            figures = {"affiliate": (aff_gmv, Decimal(aff_orders))}
        whole = total_base(base, platform)
        if no_ads:
            figures = no_ads_figures(figures, whole.total("gmv"), whole.total("orders"))
        body = on_channel_days(body, figures, whole.total("gmv"))
    quiet = product_id is not None and cost_rules.product_without_order(view, rows, product_id)
    kpis = _kpis(view, base, product_id, platform, no_ads=no_ads, quiet=quiet)
    return with_labels(body, platform), kpis


async def shop_channel_cells(
    session: AsyncSession, shop_id: uuid.UUID, window: Window, platform: str
) -> ChannelCells | None:
    """The window's stored channel days (Shopee; ``None`` elsewhere or without stored days)."""
    if platform != Platform.shopee:
        return None
    return await load_channel_window(session, shop_id, window.start, window.end)


async def split_figures(
    session: AsyncSession,
    shop_id: uuid.UUID,
    view: PeriodView,
    window: Window,
    product_id: str | None = None,
    platform: str = "shopee",
    *,
    no_ads: bool = False,
    allocate: bool = True,
) -> dict[str, Any]:
    """``{"rows", "kpis"}`` of ``channel_split`` for a view the caller already loaded (no second
    read of the window, no previous period, no plan block): what a per-product loop needs.
    ``no_ads``: the caller's :func:`cost_rules.runs_no_ads` over the periods it reads.
    ``allocate=False``: a product's channel rows stay on #49 (a caller that never shows them)."""
    rows = await _funnel_rows(session, shop_id, view, window)
    cells = await shop_channel_cells(session, shop_id, window, platform)
    body_rows, kpis = _figures(
        shop_id, view, rows, product_id, platform, no_ads=no_ads, cells=cells
    )
    shop = (
        _figures(shop_id, view, rows, None, platform, no_ads=no_ads, cells=cells)
        if product_id and allocate
        else None
    )  # a product's channel rows are allocated from the shop's (:func:`allocate_to_products`)
    split = _split_of(
        view,
        product_id,
        kpis,
        platform,
        body_rows,
        shop,
        old_rule=_old_rule(cells),
        affiliate_unknown=_affiliate_unknown(cells),
    )
    return {"rows": body_rows, "kpis": kpis, "profit_split": split}


def _on_registry_basis(view: PeriodView, split: dict[str, Any], gmv: Decimal | None) -> bool:
    """Owner 2026-12-03: the shop's channel profit is the registry's ``channel_profit_*`` (what
    Chat answers), not the #49 line split. Per channel the doanh thu thực, đóng góp, QC and lợi
    nhuận ròng cells are replaced (Ưu đãi stays the #49 allocation: the registry has no channel
    Ưu đãi); the whole ads spend sits on Quảng cáo, so the unattributed row keeps only the other
    marketing costs; ``total`` is untouched (the channels still add up to the shop). Organic and
    Quảng cáo stay as they are while unknown (an advertised product without an ad sales
    figure). ``True`` = the split is now on the registry basis (the guards below leave it on
    #49 and answer ``False``)."""
    if split["rows"]["ads"]["profit"] is None:  # unknown ad sales: #49 cells stay
        return False
    new = registry_channel_rows(view, split, gmv)
    if any(
        cells[col] is None
        for cells in new.values()
        for col in ("net_revenue", "contribution", "profit")
    ):
        # the registry cannot give a channel (a missing Quảng cáo / TTLK GMV): never blank a
        # cell, the whole split stays on the #49 basis so the rows still add up to the total
        return False
    for ch, cells in new.items():
        for col, val in cells.items():
            if val is not None:
                split["rows"][ch][col] = num(val)
    rest = split[UNATTRIBUTED]
    if rest is not None:
        rest["cost_ads"] = 0
        rest["profit"] = num(-(view.profit.other_marketing_costs or ZERO))
    return True


def channel_components(
    view: PeriodView, split: dict[str, Any], gmv: Decimal | None
) -> dict[str, Decimal | None]:
    """The registry components of the shop's channel figures, from what the view and the split
    already hold (no read): the known-order lines' components, the shop GMV, the channel cards'
    Quảng cáo / TTLK GMV, the placed ad GMV and the whole ads spend. ONE place for the Theo kênh
    table, the export and Chat (`analytics_agent.data_service._ads_components`): the Quảng cáo
    share is the stored capped cell (:data:`CAPPED_GMV`), never computed here."""

    def dec(v: Any) -> Decimal | None:
        return None if v is None else Decimal(str(v))

    comps: dict[str, Decimal | None] = dict(components_of(view.pairs))
    settled = gold_commission(view)
    if settled is not None:  # GAP-walk-n2: the column and the profit take the tile's figure
        comps["affiliate_commission"] = settled
    comps["gmv"] = gmv
    ads_row = split["rows"]["ads"]
    # the stored capped cell when the window has stored days (:data:`CAPPED_GMV`); else the row
    # itself, which then has no overlap line
    comps["ads_gmv_confirmed"] = dec(
        ads_row[CAPPED_GMV] if CAPPED_GMV in ads_row else ads_row["gmv"]
    )
    comps["ads_gmv_platform"] = (  # registry placed_ad_gmv: the placed basis, own source
        view.data.ads_daily.gmv if view.data.ads_daily.days_covered else None
    )
    comps["affiliate_gmv"] = dec(split["rows"]["affiliate"]["gmv"])
    comps["ads_spend"] = view.profit.total_ad_spend
    return comps


#: gap 21: the whole before-discount block is "—" because the D98 cost-coverage gate withheld the
#: shop's profit (the only cause whose note, "chưa đủ giá vốn", is true)
BEFORE_DISCOUNT_WITHHELD = discounts.REASON_PROFIT_WITHHELD


def cost_gate_withheld(view: PeriodView) -> bool:
    """The shop's profit is withheld by the D98 cost-coverage gate itself (the known-cost share
    outside 70-100 %), not for missing ads data (``withheld_reason``) or anything else."""
    shown = shop_profit_of(view)
    return shown.withheld and shown.withheld_reason is None


def before_discount(
    view: PeriodView,
    split: dict[str, Any] | None,
    gmv: Decimal | None,
    *,
    cost_gate: bool = False,
) -> dict[str, Any]:
    """ETL-G1 gap 21 (Q219, D609): each channel's profit before each discount type, the registry's
    ``channel_profit_before_discount_<ch>`` with the type as a dimension (``metrics.discounts``),
    and the reason of every type whose amount is unknown. ``split`` ``None`` (not on the registry
    basis, or withheld by R1): every cell is ``None`` ("—" on the screen, never 0); a readable
    type's note is ``profit_withheld`` only when ``cost_gate`` (the D98 cost-coverage gate is the
    cause), else it has no note (no approved wording names the other causes). Computed from
    components the view already holds: no read."""
    comps = None if split is None else channel_components(view, split, gmv)
    amounts = discount_amounts(comps or {})
    cells: dict[str, dict[str, Any]] = {}
    for ch in SPLIT_CHANNELS:
        cells[ch] = {}
        for kind, amount in amounts.items():
            value = None
            if comps is not None and amount.value is not None:
                got = raw_value(
                    f"channel_profit_before_discount_{ch}",
                    {**comps, "discount_amount": amount.value},
                )
                value = got if isinstance(got, Decimal) else None
            cells[ch][kind] = num(value)
    reasons = {k: a.reason for k, a in amounts.items() if a.reason is not None}
    if split is None:  # a readable type is "—" because the profit is, not for its amount
        reasons = {
            k: r if r in DISCOUNT_STRUCTURAL_REASONS else BEFORE_DISCOUNT_WITHHELD
            for k, r in reasons.items()
            if r in DISCOUNT_STRUCTURAL_REASONS or cost_gate
        }
    return {
        "rows": cells,
        "reasons": reasons,
        "labels": dict(discounts.DISCOUNT_TYPE_LABELS_VI),
        "reason_text": {k: discounts.REASON_TEXT_VI[r] for k, r in reasons.items()},
    }


def registry_channel_rows(
    view: PeriodView, split: dict[str, Any], gmv: Decimal | None
) -> dict[str, dict[str, Decimal | None]]:
    """The shop's Organic / Quảng cáo / TTLK money columns from the registry's ``channel_profit_*``
    (the one basis Chat, the screen and the workbook share): ``net_revenue`` =
    ``channel_net_revenue_<ch>``, ``profit`` = ``channel_profit_<ch>``, ``contribution`` = profit +
    the channel's own QC / AFF (the registry's net revenue x ``contribution_rate``), ``cost_ads``
    = the shop's whole ads spend on Quảng cáo (the registry gives the whole spend to that
    channel, there is no unassigned ads component). ``split`` = a :func:`profit_split` answer
    whose GMV cells are already the channel cards' (the registry reads Quảng cáo and TTLK GMV
    from them). A figure the registry cannot give is ``None``."""

    comps = channel_components(view, split, gmv)
    out: dict[str, dict[str, Decimal | None]] = {}
    for ch in SPLIT_CHANNELS:
        net = raw_value(f"channel_net_revenue_{ch}", comps)
        profit = raw_value(f"channel_profit_{ch}", comps)
        own = {
            "organic": ZERO,
            "ads": comps["ads_spend"],
            "affiliate": comps["affiliate_commission"],
        }[ch]
        out[ch] = {
            "net_revenue": net if isinstance(net, Decimal) else None,
            "profit": profit if isinstance(profit, Decimal) else None,
            "cost_ads": comps["ads_spend"] if ch == "ads" else ZERO,
            # D695 rule 1: TTLK's cell is the settlement deduction its profit already takes off
            "cost_affiliate": comps["affiliate_commission"] if ch == "affiliate" else ZERO,
            "contribution": profit + own
            if isinstance(profit, Decimal) and own is not None
            else None,
        }
    return out


def _split_of(
    view: PeriodView,
    product_id: str | None,
    kpis: Mapping[str, Any],
    platform: str,
    body_rows: Sequence[Mapping[str, Any]] = (),
    shop: tuple[Sequence[Mapping[str, Any]], Mapping[str, Any]] | None = None,
    *,
    old_rule: bool = False,
    affiliate_unknown: bool = False,
) -> dict[str, Any] | None:
    """The profit split of a scope, its totals reconciled to the scope's KPIs (#55 Q1); the GMV /
    đơn of each channel are the channel cards' (Shopee's traffic report, ``body_rows``).

    ``old_rule`` (GAP-rebuild-22-23): the window's stored channel days include a day an older
    rule built (``ChannelCells.old_rule``): every channel row is "—" (never the #49 split shown
    as current, never figures of two rules), the total row stays the scope's own.

    ``shop`` = the shop's ``_figures`` answer ``(body_rows, kpis)``, for a product: while the
    shop's split is on the registry basis, the product's money columns are its allocation of the
    shop's channel figures (:func:`allocate_to_products`); without it, or on the #49 basis, the
    product stays on #49."""
    if not has_profit(platform):
        return None

    def dec(v: Any) -> Decimal | None:
        return None if v is None else Decimal(str(v))

    by = {r["key"]: r for r in body_rows}
    streams = {
        ch: (dec(by[ch].get("gmv")), dec(by[ch].get("orders"))) for ch in SPLIT_CHANNELS if ch in by
    }
    split = _with_capped(_plain_split(view, product_id, kpis, streams), by)
    _on_gold_commission(split, gold_commission(view, product_id))
    scope = [p for p in view.pairs if product_id is None or p[0].product_id == product_id]
    # E20 (D695 rule 7): the orders whose settlement commission TTLK carries without the flag
    split["rows"]["affiliate"]["unflagged_orders"] = unflagged_commission_orders(
        scope, basis=view.pairs
    )
    over = by.get(OVERLAP)
    split[OVERLAP] = None if over is None else {"gmv": over["gmv"], "orders": over["orders"]}
    on_registry = False
    if product_id is None:
        on_registry = _on_registry_basis(view, split, dec(kpis.get("gmv")))
    elif shop is not None and not shop_profit_of(view).withheld:
        base = _shop_registry_split(view, shop[1], shop[0])
        if base is not None:
            _apply_allocation(split, product_id, allocate_to_products(view, base, product_id))
    pp = None if product_id is None else view.profit.products.get(product_id)
    if (product_id is None and shop_profit_of(view).withheld) or (
        pp is not None and not product_profit_reliable(pp)
    ):
        # R1: the channels' profits add up to the scope's: withheld with it
        for row in (*split["rows"].values(), split[UNATTRIBUTED], split["total"]):
            if row is not None:
                row["profit"] = None
        split.pop(KHAC, None)
        on_registry = False
    if affiliate_unknown and not old_rule:
        # GAP-ttlk-flags-stale: every row figure computed from TTLK is unknown in the window (the
        # partition is affiliate-first, so Quảng cáo's capped share too); the costs each source
        # reports (ads spend, commission) and the total row, the scope's own, stay
        for ch in ("affiliate", "organic", "ads"):
            if ch in split["rows"]:
                split["rows"][ch].update(dict.fromkeys(TTLK_SPLIT_COLUMNS))
        split[OVERLAP] = None
        _whole_spend_on_ads(split)
    if old_rule:
        for row in split["rows"].values():
            row.update(dict.fromkeys(SPLIT_COLUMNS))
        split[OVERLAP] = None
        split.pop(KHAC, None)
        on_registry = False
        # the total row is the scope's card, not the #49 split's own sum
        own = ("gmv", "orders", "contribution", "cost_ads", "cost_affiliate", "cost_offers")
        split["total"].update({c: kpis.get(c) for c in (*own, "profit") if c in kpis})
    if product_id is None:
        close_total(split)
        split["before_discount"] = before_discount(
            view,
            split if on_registry else None,
            dec(kpis.get("gmv")),
            cost_gate=not on_registry and cost_gate_withheld(view),
        )
    return split


def _whole_spend_on_ads(split: dict[str, Any]) -> None:
    """GAP-ttlk-flags-stale: a stale window cannot take the registry basis (it reads TTLK GMV),
    and the pairs basis leaves the spend no campaign ties to a product on the unattributed line.
    The registry gives the shop's whole ads spend to Quảng cáo (:func:`registry_channel_rows`),
    so it stays there: moved off the unattributed line, the total unchanged."""
    ads, rest = split["rows"].get("ads"), split.get(UNATTRIBUTED)
    if ads is None or rest is None or ads.get("cost_ads") is None:
        return
    moved = Decimal(str(rest.get("cost_ads") or 0))
    if not moved:
        return
    ads["cost_ads"] = num(Decimal(str(ads["cost_ads"])) + moved)
    rest["cost_ads"] = num(Decimal(0))
    if rest.get("profit") is not None:
        rest["profit"] = num(Decimal(str(rest["profit"])) + moved)


def _old_rule(cells: ChannelCells | None) -> bool:
    return cells is not None and cells.old_rule


def _affiliate_unknown(cells: ChannelCells | None) -> bool:
    return cells is not None and cells.affiliate_unknown


def close_total(split: dict[str, Any]) -> None:
    """E13: the shop table's total row = the sum of its rows (and the unattributed row) for every
    money column, and Σ rows − the overlap line for GMV and đơn (= the headline); a column one
    row leaves unknown keeps the split's own total (never a partial sum)."""
    rows = [*split["rows"].values(), split.get(UNATTRIBUTED) or {}]
    total = split["total"]
    for col in SPLIT_COLUMNS:
        if col in ("gmv", "orders"):
            parts: list[Any] = [r.get(col) for r in split["rows"].values()]
            over = split.get(OVERLAP)
            if over is not None:
                parts.append(None if over[col] is None else -Decimal(str(over[col])))
        else:
            parts = [r.get(col, 0) for r in rows]
        if all(v is not None for v in parts):
            total[col] = num(sum(Decimal(str(v)) for v in parts))


def _plain_split(
    view: PeriodView,
    product_id: str | None,
    kpis: Mapping[str, Any],
    streams: Mapping[str, tuple[Decimal | None, Decimal | None]],
) -> dict[str, Any]:
    def dec(v: Any) -> Decimal | None:
        return None if v is None else Decimal(str(v))

    return profit_split(
        view,
        product_id,
        kpi_gmv=dec(kpis.get("gmv")),
        kpi_orders=dec(kpis.get("orders")),
        streams=streams,
    )


def _with_capped(split: dict[str, Any], by: Mapping[str, Mapping[str, Any]]) -> dict[str, Any]:
    """The profit split's Quảng cáo row carries the funnel row's stored capped cell (additive)."""
    ads = by.get("ads") or {}
    if CAPPED_GMV in ads and "ads" in split["rows"]:
        split["rows"]["ads"][CAPPED_GMV] = ads[CAPPED_GMV]
    return split


def _shop_registry_split(
    view: PeriodView, kpis: Mapping[str, Any], body_rows: Sequence[Mapping[str, Any]]
) -> dict[str, Any] | None:
    """The shop's profit split on the registry basis, or ``None`` while it stays on #49 (the
    registry cannot give a channel): the one answer a product's allocation starts from."""
    by = {r["key"]: r for r in body_rows}

    def dec(v: Any) -> Decimal | None:
        return None if v is None else Decimal(str(v))

    streams = {
        ch: (dec(by[ch].get("gmv")), dec(by[ch].get("orders"))) for ch in SPLIT_CHANNELS if ch in by
    }
    split = _with_capped(_plain_split(view, None, kpis, streams), by)
    _on_gold_commission(split, gold_commission(view))
    return split if _on_registry_basis(view, split, dec(kpis.get("gmv"))) else None


#: the columns a product takes from the allocation of the shop's registry channel figures
ALLOCATED = ("net_revenue", "contribution", "cost_ads", "cost_affiliate", "profit")


def _product_weights(
    view: PeriodView, product_id: str | None
) -> dict[str, dict[str, tuple[Decimal, Decimal]]]:
    """Per product (every product with a sale line or a profit row, and ``product_id``) and
    channel: ``(the product's #49 channel GMV, its OWN cost)``. The own cost is its ads spend
    (Quảng cáo) or its affiliate commission (TTLK), Organic has none. The weights add up over
    the products to the shop's lines, the basis of the pro rata shares."""
    by_product: dict[str, list[tuple[Any, Any]]] = {}
    for ln, pb in view.pairs:
        by_product.setdefault(ln.product_id, []).append((ln, pb))
    for pid in (*view.profit.products, *([product_id] if product_id else [])):
        by_product.setdefault(pid, [])
    out: dict[str, dict[str, tuple[Decimal, Decimal]]] = {}
    for pid, pairs in by_product.items():
        pp = view.profit.products.get(pid)
        scope = split_scope(
            pairs,
            ads_gmv=_ad_sales(view, pid),
            ads_spend=None if pp is None else pp.ad_spend,
            basis=view.pairs,
        )
        settled = gold_commission(view, pid)
        if settled is not None:  # GAP-walk-n3: a product's TTLK cost is its gold commission
            scope["affiliate"]["cost_affiliate"] = settled
        out[pid] = {
            ch: (max(scope[ch]["gmv"], ZERO), scope[ch]["cost_ads"] + scope[ch]["cost_affiliate"])
            for ch in SPLIT_CHANNELS
        }
    return out


def allocate_to_products(
    view: PeriodView, shop_split: Mapping[str, Any], product_id: str | None = None
) -> dict[str, Any]:
    """Owner 2026-12-03: the registry's channel formulas are not additive over products, so the
    shop's registry channel figure (``shop_split``: a split already on the registry basis) is
    ALLOCATED down, never recomputed per product. Per channel and product:

    - doanh thu thực and đóng góp = the shop channel's figure x the product's share of the
      channel's GMV (its #49 channel GMV over the products' sum);
    - its own cost = its ads spend (Quảng cáo) / its affiliate commission (TTLK);
    - lợi nhuận ròng = đóng góp - own cost. Ưu đãi and GMV / đơn stay as they are.

    Answer ``{"products": {pid: {channel: {column: Decimal}}}, "khac": {pid: Decimal},
    "unassigned": {...}}``; ``khac`` = a product's own profit (its KPI profit) less its channel
    rows' profits, the "Khác" row that makes the rows add up to the product's total row. The shop's
    ads spend that no product owns is the explicit ``unassigned`` row (``cost_ads``,
    ``other_marketing``, ``profit`` = the shop's total - the products', so products + the row =
    the shop's total by construction). A channel with no GMV in any product keeps its whole figure
    in that row's profit (nothing to share it by)."""

    def dec(v: Any) -> Decimal:
        return ZERO if v is None else Decimal(str(v))

    weights = _product_weights(view, product_id)
    rows = shop_split["rows"]
    products: dict[str, dict[str, dict[str, Decimal]]] = {pid: {} for pid in weights}
    for ch in SPLIT_CHANNELS:
        whole = sum((g for g, _ in (weights[p][ch] for p in weights)), ZERO)
        for pid in weights:
            g, own = weights[pid][ch]
            share = g / whole if whole > 0 else ZERO
            contribution = dec(rows[ch]["contribution"]) * share
            products[pid][ch] = {
                "net_revenue": dec(rows[ch]["net_revenue"]) * share,
                "contribution": contribution,
                "cost_ads": own if ch == "ads" else ZERO,
                "cost_affiliate": own if ch == "affiliate" else ZERO,
                "profit": contribution - own,
            }
    khac: dict[str, Decimal] = {}
    for pid, chans in products.items():
        pp = view.profit.products.get(pid)
        if pp is not None and pp.profit is not None:  # a withheld one: ``_split_of`` drops it
            # option (iii): the product's own total (its KPI profit) less its channel rows, so
            # the rows and this one add up to the total row
            khac[pid] = pp.profit - sum((c["profit"] for c in chans.values()), ZERO)
    owned = sum((c["cost_ads"] for p in products.values() for c in p.values()), ZERO)
    shared = sum((c["profit"] for p in products.values() for c in p.values()), ZERO)
    return {
        "products": products,
        "khac": khac,
        "unassigned": {
            "cost_ads": dec(rows["ads"]["cost_ads"]) - owned,
            "other_marketing": view.profit.other_marketing_costs or ZERO,
            "profit": dec(shop_split["total"]["profit"]) - shared,
        },
        # GAP-walk-n4: the products whose ad sales are unknown (their Quảng cáo share is 0 by
        # weight, not by fact): their Quảng cáo row is shown "—" past its cost
        "ads_unknown": frozenset(p for p in products if _ad_sales_unknown(view, p)),
    }


def view_profit_split(
    view: PeriodView,
    product_id: str | None,
    *,
    kpi_gmv: Decimal | None = None,
    kpi_orders: Decimal | None = None,
    platform: str = "shopee",
    cells: ChannelCells | None = None,
) -> dict[str, Any] | None:
    """The screen's profit split of a scope from a view alone (the plan card's ``today``): the
    same :func:`_split_of` as the Tổng quan table, on the channel cards of the view's stored
    funnel rows. A view without them falls back to the line split (:func:`profit_split`).
    ``cells``: the window's stored channel days (:func:`shop_channel_cells`), the same the
    screen's Organic / Quảng cáo / TTLK rows show (G-ONE-CALC)."""
    rows = getattr(getattr(view, "data", None), "funnel", None)
    if rows is None:
        return profit_split(view, product_id, kpi_gmv=kpi_gmv, kpi_orders=kpi_orders)
    label = uuid.UUID(int=0)  # only names the base; no figure reads it
    if product_id is None:
        body, kpis = _figures(label, view, rows, None, platform, cells=cells)
        shop = None
    else:
        body, kpis = _figures(label, view, rows, product_id, platform)
        shop = _figures(label, view, rows, None, platform, cells=cells)
    return _split_of(
        view,
        product_id,
        kpis,
        platform,
        body,
        shop,
        old_rule=_old_rule(cells),
        affiliate_unknown=_affiliate_unknown(cells),
    )


def _apply_allocation(split: dict[str, Any], product_id: str, alloc: Mapping[str, Any]) -> None:
    """Put one product's allocated money columns on its split (its total row stays its own)."""
    for ch, cells in alloc["products"][product_id].items():
        for col in ALLOCATED:
            split["rows"][ch][col] = num(cells[col])
    if product_id in alloc.get("ads_unknown", ()):
        # GAP-walk-n4: DT thực and what is read from it are unknown; the own cost stays, Khác
        # and the totals keep the allocated figures
        split["rows"]["ads"].update(dict.fromkeys(("net_revenue", "contribution", "profit")))
    if product_id in alloc["khac"]:
        split[KHAC] = {col: None for col in SPLIT_COLUMNS} | {
            "profit": num(alloc["khac"][product_id])
        }


_CELLS = ("views", "clicks", "ctr", "ctor", "aov", "gmv", "orders")


async def channel_split(
    session: AsyncSession,
    shop_id: uuid.UUID,
    *,
    period: str = "30d",
    month: str | None = None,
    start: date | None = None,
    end: date | None = None,
    as_of: date | None = None,
    product_id: str | None = None,
    platform: str = "shopee",
) -> dict[str, Any]:
    from juli_backend.services.shopee_recommendations import month_plan

    now = datetime.now(UTC)
    span = await month_plan.running_range(session, shop_id, product_id, now=now)
    plan_last: date | None = None
    if period == PLAN_PERIOD:
        # "Cả kế hoạch": the running cards' span, cut at the newest data day (no rows beyond it)
        from juli_backend.facts.anchor import anchor_day

        anchor = as_of or await anchor_day(session, shop_id)
        if span is not None and anchor is not None and span[0] <= anchor:
            period, start, end, plan_last = "custom", span[0], min(span[1], anchor), span[1]
        else:
            period = "30d"
    loaded = await _load_pick(
        session, shop_id, period=period, month=month, start=start, end=end, as_of=as_of
    )
    ctx, view, window, pick = loaded
    rows = await _funnel_rows(session, shop_id, view, window)
    prev: tuple[PeriodView, funnel.FunnelRows] | None = None
    prev_window = window.previous()
    try:
        prev_view = await service.load_view(session, shop_id, ctx, prev_window, funnel=True)
        prev = prev_view, await _funnel_rows(session, shop_id, prev_view, prev_window)
    except RowsNotMaterialized:
        prev = None
    # "the shop runs no ads" is one fact of the periods read: both periods' costs use it
    no_ads = cost_rules.runs_no_ads((view, rows), prev or (None, None))
    cells = await shop_channel_cells(session, shop_id, window, platform)
    body_rows, kpis = _figures(
        shop_id, view, rows, product_id, platform, no_ads=no_ads, cells=cells
    )
    prev_rows: dict[str, dict[str, Any]] = {}
    prev_kpis: dict[str, Any] | None = None
    if prev is not None:
        prev_cells = await shop_channel_cells(session, shop_id, prev_window, platform)
        p_rows, prev_kpis = _figures(
            shop_id, *prev, product_id, platform, no_ads=no_ads, cells=prev_cells
        )
        prev_rows = {r["key"]: r for r in p_rows}
    for r in body_rows:
        before = prev_rows.get(r["key"])
        r["prev"] = None if before is None else {k: before[k] for k in (*_CELLS, "share")}
    plan = await _plan_block(session, shop_id, view, window, product_id, plan_last, now=now)
    through = data_through(
        await loaders.load_freshness(session, shop_id, platform=platform, read_record=False),
        window.end,
        ads_last=ads_last_day(view.data.ads_daily.source_by_day),
    )
    from juli_backend.services.shopee_analytics import queries

    unsettled = await queries.unsettled_freshness(session, shop_id, platform)
    body: dict[str, Any] = {
        "level": "product" if product_id else "shop",
        "product_id": product_id,
        **({} if unsettled is None else {"freshness": {"unsettled_orders": unsettled}}),
        "from": window.start.isoformat(),
        "to": window.end.isoformat(),
        "days": window.days,
        "plan_range": None
        if span is None
        else {"from": span[0].isoformat(), "to": span[1].isoformat()},
        "updated_at": await _updated_at(session, shop_id),
        # P100 B.5: "Số liệu đến dd/mm" per section (kpis / channels / plan)
        "data_through": through,
        "rows": body_rows,
        "kpis": kpis,
        "kpis_prev": prev_kpis,
        "plan": plan,
        # P7 (#42 / #49): Organic / Quảng cáo / TTLK of GMV, đơn, doanh thu thực, Ưu đãi, đóng góp,
        # QC, AFF and lợi nhuận ròng; None where the platform has no profit (D23)
        "profit_split": _split_of(
            view,
            product_id,
            kpis,
            platform,
            body_rows,
            _figures(shop_id, view, rows, None, platform, no_ads=no_ads, cells=cells)
            if product_id
            else None,
            old_rule=_old_rule(cells),
            affiliate_unknown=_affiliate_unknown(cells),
        ),
    }
    if pick is not None:  # owner #85/#94: the screen opened on the default period names it
        body["default_period"] = pick.json()
    return body


async def channel_split_products(
    session: AsyncSession,
    shop_id: uuid.UUID,
    *,
    period: str = "30d",
    month: str | None = None,
    start: date | None = None,
    end: date | None = None,
    as_of: date | None = None,
    platform: str = "shopee",
) -> dict[str, Any]:
    """The product picker: each product with GMV, margin, its GMV by channel and the weakest
    funnel metric (:func:`weakest_metric`), biggest GMV first."""
    loaded = await _load_pick(
        session, shop_id, period=period, month=month, start=start, end=end, as_of=as_of
    )
    _ctx, view, window, pick = loaded
    rows = view.data.funnel
    if rows is None:
        rows = await funnel.load_rows(session, shop_id, window)
    shop_card = _by_source(funnel.base_from_rows(rows, shop_id.hex)).get(CARD)
    ads_known = shop_card is not None and shop_card.ads is not None
    seen = {d.item_id for d in rows.product_days if d.item_id and (d.gmv or d.orders or d.views)}
    seen -= set(view.excluded)
    # C4: order lines matching no listing are not a product: no row, no selection (reported below)
    unmatched_ids = sorted(i for i in seen if Catalog.is_unmatched(i))
    item_ids = sorted(seen - set(unmatched_ids))
    shopee = platform == Platform.shopee
    bases = {
        i: funnel.base_from_rows(rows, str(shop_id), item_ids=(i,), day_totals=shopee)
        for i in item_ids
    }
    values: dict[str, dict[str, float | None]] = {}
    for item, b in bases.items():
        views, clicks = funnel.known_total(b, "views"), funnel.known_total(b, "clicks")
        orders, gmv = b.total("orders"), b.total("gmv")
        values[item] = {
            "views": None if views is None else float(views),
            "ctr": _as_float(ratio_value("ctr", clicks=clicks, views=views)),
            "ctor": _as_float(ratio_value("ctor", orders=orders, clicks=clicks)),
            "aov": _as_float(ratio_value("aov", gmv=gmv, orders=orders)),
        }
    snaps = await loaders.load_listing_sources(session, shop_id, item_ids)
    products: list[dict[str, Any]] = []
    for item, b in bases.items():
        src = _by_source(b)
        total = b.total("gmv")
        aff = src.get(AFFILIATE)
        card = src.get(CARD)
        ads = card.ads if card is not None else None
        ads_gmv = ads.gmv if ads is not None else (Decimal(0) if ads_known else None)
        aff_gmv = (
            flagged_affiliate(view.pairs, item)[0]  # D696 rule 9: the flagged lines
            if shopee
            else (aff.gmv if aff is not None else Decimal(0))
        )
        if ads is None or not ads.gmv:
            fallback = _product_ads(view, item, ads_known)
            if fallback is not None:
                ads_gmv = fallback["gmv"]
        if platform != Platform.shopee:
            # decision #7: card + video + LIVE + affiliate are the total; no ads (None, reason in
            # the registry); Tab cửa hàng is not a channel here
            total = total_base(b, platform).total("gmv")
            ads_gmv = None
            tiktok_aff = None  # rule 9: no flagged lines on TikTok, the traffic figure is not TTLK
            organic_gmv = _sum(
                [x.gmv for k in (CARD, VIDEO, LIVE) if (x := src.get(k)) is not None]
            )
        margin = shop_profit.scope_margin_pct(view.profit, (item,))
        header = snaps[item].header if item in snaps else None
        images = list(header.image_urls) if header and header.image_urls else []
        # C4: the three channels partition the product's GMV (sum = GMV, 100 %). The ads report
        # is a placed-order overlay, so it is capped at the GMV; the raw figure stays in ads_overlay
        if platform != Platform.shopee:
            ads_part, aff_part, organic_part = None, tiktok_aff, organic_gmv
        else:
            ads_part, aff_part, organic_part = partition_channels(total, ads_gmv, aff_gmv)
        products.append(
            {
                "product_id": item,
                "name": view.names.get(item) or (header.title if header else None) or item,
                "image_url": images[0] if images else None,
                "gmv": num(total),
                "margin": None if margin is None else float(margin),
                "organic_gmv": num(organic_part),
                "ads_gmv": num(ads_part),
                "affiliate_gmv": num(aff_part),
                "ads_overlay_gmv": num(ads_gmv),
                "channel_overlap_gmv": num(channel_overlap(total, ads_gmv, aff_gmv))
                if platform == Platform.shopee
                else None,
                "weakest_metric": weakest_metric(values, item),
            }
        )
    products.sort(key=lambda p: -(p["gmv"] or 0))
    unmatched_gmv = [
        t
        for i in unmatched_ids
        if (t := funnel.base_from_rows(rows, str(shop_id), item_ids=(i,)).total("gmv")) is not None
    ]
    out: dict[str, Any] = {
        "from": window.start.isoformat(),
        "to": window.end.isoformat(),
        "products": products[:MAX_PRODUCTS],
        # not a product: not selectable, shown (if at all) as a note so the totals reconcile
        "unmatched": {
            "label": UNMATCHED_LABEL,
            "gmv": num(sum(unmatched_gmv, Decimal(0))) if unmatched_gmv else None,
            "selectable": False,
        },
    }
    if pick is not None:
        out["default_period"] = pick.json()
    return out


async def load_channel_days(
    session: AsyncSession, shop_id: uuid.UUID, start: date, end: date
) -> dict[date, ChannelCells]:
    """Each stored day's channel cells in [start, end] (``shop_channel_metrics_daily``, written
    only by the materializer): the ONE read path of the stored channel days."""
    rows = await session.execute(
        select(ShopChannelMetricsDaily).where(
            ShopChannelMetricsDaily.shop_id == shop_id,
            ShopChannelMetricsDaily.day >= start,
            ShopChannelMetricsDaily.day <= end,
        )
    )
    return channel_days.cells_by_day(rows.scalars().all())


async def load_channel_day_cells(
    session: AsyncSession, shop_id: uuid.UUID, start: date, end: date
) -> dict[date, ChannelCells] | None:
    """The data days' channel cells in [start, end]: ONE per-day answer the screen's window
    (:func:`load_channel_window`) and the export's Theo ngày days read (G-ONE-CALC, GAP-walk-e3).
    ``None`` when no day of it is stored. A data day is a stored shop row with a known gold
    ``gmv`` (D712). A data day without a cell is absent (unknown, never re-split on another
    basis).

    GAP-walk-n5 / K2: a day built before its ads report arrived has a TTLK cell and no Organic /
    Quảng cáo cell. While the ads report now has that day (``loaders.load_ad_days``, the input
    the materializer feeds the channel rule), its cells are the registry's channel rule over the
    gold day's total, its TTLK cell and that day's ads figure: what the materializer writes when
    it rebuilds the day."""
    from juli_backend.services.shopee_analytics.materialize import ROWS_VERSION, ROWS_VERSION_KEY

    rows = await session.execute(
        select(
            ShopeeShopMetricsDaily.day,
            ShopeeShopMetricsDaily.gmv,
            ShopeeShopMetricsDaily.orders,
            ShopeeShopMetricsDaily.detail,
            _affiliate_coverage(shop_id),  # GAP-ttlk-flags-stale: no extra statement (G-SPEED)
        ).where(
            ShopeeShopMetricsDaily.shop_id == shop_id,
            ShopeeShopMetricsDaily.order_type == "confirmed",
            ShopeeShopMetricsDaily.day >= start,
            ShopeeShopMetricsDaily.day <= end,
            ShopeeShopMetricsDaily.gmv.is_not(None),
        )
    )
    found = rows.all()
    if not found:
        return None
    totals = {d: (g, o) for d, g, o, _, _ in found}
    covered = found[0][4]
    # GAP-rebuild-22-23: a day an older rule built (``rows_v`` below the materializer's) has no
    # current channel cell, whatever its table holds: it stays absent (unknown) until rebuilt
    current = {
        d for d, _, _, detail, _ in found if (detail or {}).get(ROWS_VERSION_KEY) == ROWS_VERSION
    }
    stored = await load_channel_days(session, shop_id, start, end)
    cells = {d: stored[d] for d in totals if d in stored and d in current}
    late = [d for d, c in cells.items() if _late_ads(c)]
    if late:
        ad_days = await loaders.load_ad_days(session, shop_id, Window(min(late), max(late)))
        for d in late:
            got = ad_days.get(d)
            if got is not None:
                gmv, orders = totals[d]
                cells[d] = _with_ads_day(cells[d], gmv, orders, got.gmv, got.orders, got.spend)
    return _mark_affiliate_unknown(cells, covered)


#: GAP-ttlk-flags-stale: the per-order affiliate report, the one input of the TTLK flag
#: (``order_lines.affiliate``, :func:`~juli_backend.services.ingest.writers.write_affiliate_lines`)
AFFILIATE_FLAG_DATASET = "affiliate_order_lines"


def _affiliate_coverage(shop_id: uuid.UUID) -> Any:
    """The last day the shop's per-order affiliate report (:data:`AFFILIATE_FLAG_DATASET`)
    covered, as a scalar column (``None`` = never posted)."""
    return (
        select(func.max(IngestRawPayload.period_end))
        .where(
            IngestRawPayload.shop_id == shop_id,
            IngestRawPayload.dataset == AFFILIATE_FLAG_DATASET,
        )
        .scalar_subquery()
    )


def _mark_affiliate_unknown(
    cells: dict[date, ChannelCells], covered: date | None
) -> dict[date, ChannelCells]:
    """GAP-ttlk-flags-stale (S1 under D684, the unknown-vs-0 rule + D163): a day whose TTLK flags
    are not in yet has every figure computed from TTLK unknown, never 0 and never −commission:
    TTLK, Organic and the CAPPED Quảng cáo part (the partition is affiliate-first). That is a day
    after ``covered`` (the latest period the shop's per-order affiliate report covered), or, for a
    shop with no such report, a day with affiliate commission. A shop with no affiliate activity
    keeps its cells. What stays: the ads report's own figures (:func:`channel_figures` reads
    Quảng cáo from it), ads spend, commission and the shop totals."""
    out = dict(cells)
    for d, c in cells.items():
        stale = (
            d > covered
            if covered is not None
            else (c.affiliate_commission is not None and c.affiliate_commission > 0)
        )
        if stale:
            unknown = dict.fromkeys(("affiliate", "organic", "ads"))
            out[d] = replace(
                c,
                gmv={**c.gmv, **unknown},
                orders={**c.orders, **unknown},
                affiliate_unknown=True,
            )
    return out


def _late_ads(cells: ChannelCells) -> bool:
    """A day with its TTLK cell and neither Organic nor Quảng cáo (no ads figure when built)."""
    return (
        cells.gmv.get("affiliate") is not None
        and cells.gmv.get("organic") is None
        and cells.gmv.get("ads") is None
    )


def _with_ads_day(
    cells: ChannelCells,
    gmv: Decimal | None,
    orders: int | None,
    ads_gmv: Decimal,
    ads_orders: Decimal,
    ads_spend: Decimal | None,
) -> ChannelCells:
    """The day's cells by the registry's channel rule with the day's ads figure (pure)."""
    day = allocation.channel_day(
        {
            "gmv": gmv,
            "orders": None if orders is None else Decimal(orders),
            "affiliate_gmv": cells.gmv.get("affiliate"),
            "affiliate_orders": cells.orders.get("affiliate"),
            CHANNEL_ADS_GMV: ads_gmv,
            CHANNEL_ADS_ORDERS: ads_orders,
        }
    )
    if any(day.gmv.get(ch) is None or day.orders.get(ch) is None for ch in ("organic", "ads")):
        return cells
    return ChannelCells(
        gmv={**cells.gmv, "organic": day.gmv["organic"], "ads": day.gmv["ads"]},
        orders={**cells.orders, "organic": day.orders["organic"], "ads": day.orders["ads"]},
        overlap_gmv=day.overlap_gmv,
        ads_spend=ads_spend,
        affiliate_commission=cells.affiliate_commission,
    )


async def load_channel_window(
    session: AsyncSession, shop_id: uuid.UUID, start: date, end: date
) -> ChannelCells | None:
    """The window's channels: the sum of :func:`load_channel_day_cells` over the window's data
    days; ``None`` when no day of it is stored. A data day without a cell makes that channel
    unknown (never a partial sum), so the channels cover the headline's days and add up to it."""
    from juli_backend.services.shopee_analytics.materialize import ROWS_VERSION, ROWS_VERSION_KEY

    cells = await load_channel_day_cells(session, shop_id, start, end)
    if cells is None:
        return None
    rows = await session.execute(
        select(ShopeeShopMetricsDaily.day, ShopeeShopMetricsDaily.detail).where(
            ShopeeShopMetricsDaily.shop_id == shop_id,
            ShopeeShopMetricsDaily.order_type == "confirmed",
            ShopeeShopMetricsDaily.day >= start,
            ShopeeShopMetricsDaily.day <= end,
            ShopeeShopMetricsDaily.gmv.is_not(None),
        )
    )
    found = rows.all()
    old = any((detail or {}).get(ROWS_VERSION_KEY) != ROWS_VERSION for _, detail in found)
    window = channel_days.window_of(cells, sorted({d for d, _ in found}))
    return replace(window, old_rule=old) if old else window
