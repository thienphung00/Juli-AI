"""Product profit and SHOP profit (contract section 4) from line contributions + ads report.

- Line contribution = buyer_paid - fees - COGS - packaging - affiliate commission
  (:mod:`.order_profit`; fixed per-order fees already charged once per order).
- **Product profit** = sum of the product's line contribution - the product's ad spend taken
  from the ads report by product (``product_ad_spend``). The line-level ad split in
  :class:`~.order_profit.ProfitBreakdown` is only a display aid; :func:`pools_from_product_spend`
  builds pools from the report spend so that it reconciles, and ``line_ads_gap`` shows what
  is left (rounding, products with no ad-attributed line).
- **Shop profit** = sum of contribution - TOTAL ad spend of ALL campaigns (including campaigns
  with no revenue) - other shop marketing costs not on orders (e.g. game prizes).
  ``unattributed_ad_spend`` = total campaign spend - sum of product ad spend ("QC khong gan
  san pham / khong ra don"), so ``sum(product profit) - unattributed - other == shop profit``.
  A negative unattributed amount (products claim more than the campaigns cost) sets
  ``ad_spend_consistent`` False -- surfaced, not hidden.
- **Margin** = profit / buyer_paid everywhere. **Cost coverage** = share of buyer_paid whose
  lines have every cost input known (giá vốn, packaging, fees, commission). Below 100 %
  (contract 9) margin = (covered contribution - (ad spend of covered products + unattributed
  ad spend x covered share of buyer_paid) - other costs x covered share) / covered buyer_paid,
  shown as "tren X % doanh thu co gia von"; a product's report spend counts in proportion to its
  covered share (so a fully covered product counts whole, an uncovered one not at all).
  Shop ``profit`` in dong is ``None`` unless coverage is 100 %; the components
  (``covered_ad_charge``, ``covered_margin_profit``) stay available. Below 100 % the one shop
  figure is :func:`known_cost_profit` (whole known orders, ETL-G1 gap 2): the per-line
  ``profit_on_covered`` field is gone.
  Nothing is extrapolated. With no covered revenue the margin is ``None``.
- Break-even ROAS = buyer_paid / contribution before ads (covered lines); ``None`` when the
  contribution is <= 0. Product checks compare it with ROAS TRUC TIEP (direct GMV / cost);
  broad ROAS (Doanh so incl. other products bought within 7 days) is exposed next to it and
  is what shop-level ads use. Both come from :class:`AdsFigures` per product / campaign.
- Orders that carry no fee and no profit (cancelled, undelivered, refund "not received") stay
  in GMV and order counts (confirmed views) but are outside buyer_paid, coverage and profit;
  an accepted "Hoan tien ngay" keeps its fee (revenue 0).
- Reconciliation: sum of order-line GMV (deal x qty) vs the export's GMV; a gap above 2 % is
  a data warning, never hidden.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from datetime import date
from decimal import ROUND_HALF_UP, Decimal

from juli_backend.facts.order_status import NOT_FINISHED_STATUSES
from juli_backend.services.shopee_profit import registry_ratios as rr
from juli_backend.services.shopee_profit.money import ZERO, pct_points, safe_div
from juli_backend.services.shopee_profit.order_profit import (
    AdsPool,
    OrderLine,
    OrderStatus,
    ProfitBreakdown,
    counts_in_product_sales,
    counts_in_sales,
)

GMV_WARN_RATE = Decimal("0.02")

#: R1 (owner 2026-11-25): Lợi nhuận ròng and everything derived from it (levels, margin, ROI) is
#: shown only when the known-cost share of the period's GMV lies in this closed range
MIN_KNOWN_GMV_SHARE_PCT = Decimal("70")
MAX_KNOWN_GMV_SHARE_PCT = Decimal("100")
#: GAP-known-cost-gmv-above-gmv: the floor of the line completeness (kept order lines / (headline
#: GMV - cancelled GMV)); the one number, 95 by the owner (D747, batch-1227-known-cost-gate).
#: No ceiling.
MIN_LINE_COMPLETENESS_PCT = Decimal("95")
#: the day-row ``detail`` keys of the gate's line figures (ROWS_VERSION 24); they are also the
#: gold-day components of ``metrics.window_sum.GATE_DAY_COMPONENTS``
DELIVERED_LINE_NET_KEY = "delivered_line_net"
COMPLETENESS_KEPT_NET_KEY = "completeness_kept_net"
COMPLETENESS_BASE_KEY = "completeness_base"
COMPLETENESS_DAYS_KEY = "completeness_days"

Pairs = Sequence[tuple[OrderLine, ProfitBreakdown]]


@dataclass(frozen=True)
class AdsFigures:
    """Shopee ads report figures (a product row of a group campaign, or a whole campaign).

    ``gmv`` = "Doanh so" (the advertised product AND other products bought within 7 days of the
    click); ``direct_gmv`` = "Doanh so truc tiep" (the advertised product only)."""

    spend: Decimal
    gmv: Decimal | None = None
    direct_gmv: Decimal | None = None

    @property
    def roas_broad(self) -> Decimal | None:
        return None if self.gmv is None else safe_div(self.gmv, self.spend)

    @property
    def roas_direct(self) -> Decimal | None:
        return None if self.direct_gmv is None else safe_div(self.direct_gmv, self.spend)


@dataclass(frozen=True)
class AdCampaign:
    campaign_id: str
    spend: Decimal
    revenue: Decimal | None = None  # broad; None = unknown; ZERO = a campaign with no revenue
    name: str = ""
    direct_revenue: Decimal | None = None

    @property
    def roas_broad(self) -> Decimal | None:
        return None if self.revenue is None else safe_div(self.revenue, self.spend)

    @property
    def roas_direct(self) -> Decimal | None:
        return None if self.direct_revenue is None else safe_div(self.direct_revenue, self.spend)


@dataclass(frozen=True)
class ProductProfit:
    product_id: str
    orders: int
    gmv: Decimal
    buyer_paid: Decimal
    buyer_paid_covered: Decimal
    #: GMV of the sale lines inside ``buyer_paid_covered`` (no cancelled / undelivered / refund
    #: order): ``buyer_paid_covered / gmv_covered`` is the covered net/GMV ratio
    gmv_covered: Decimal
    contribution: Decimal | None  # covered lines, before ads; None = unknown (TikTok, no rate)
    ad_spend: Decimal  # from the ads report by product
    #: contribution - ad_spend (partial when coverage < 100 %); None = unknown (a settlement-only
    #: shop's unsettled order with no learned fee rate, #327)
    profit: Decimal | None
    line_ads_display: Decimal  # display aid: sum of the line-level ad split
    excluded_orders: int = 0  # cancelled / undelivered: in ``gmv`` only, outside the profit base
    ads: AdsFigures | None = None  # the report row, when given
    missing: dict[str, int] = field(default_factory=dict)  # reason -> uncovered lines
    #: the covered lines' affiliate commission (already inside ``contribution``)
    affiliate_commission: Decimal = ZERO
    #: R1: the sale lines' GMV on Shopee's confirmed basis (after the seller-borne voucher), all
    #: of them and those of the known-cost (whole) orders: the product's known share
    gmv_net: Decimal = ZERO
    gmv_known_net: Decimal = ZERO
    #: owner #103 11a: ``False`` = the window has no ad data at all (not "0 spent"): no profit
    ads_known: bool = True

    @property
    def organic_contribution(self) -> Decimal | None:
        """Decision #44: Lợi nhuận đóng góp of the covered lines, before ads AND affiliate."""
        return None if self.contribution is None else self.contribution + self.affiliate_commission

    @property
    def cost_coverage_rate(self) -> Decimal | None:
        return safe_div(self.buyer_paid_covered, self.buyer_paid)

    @property
    def cost_coverage_pct(self) -> Decimal | None:
        return pct_points(self.cost_coverage_rate)

    @property
    def is_partial(self) -> bool:
        return self.buyer_paid_covered < self.buyer_paid

    @property
    def margin_rate(self) -> Decimal | None:
        return rr.margin(self.profit, self.buyer_paid_covered)

    @property
    def margin_pct(self) -> Decimal | None:
        return pct_points(self.margin_rate)

    @property
    def break_even_roas(self) -> Decimal | None:
        """ROAS hoà vốn = doanh thu thực ÷ Lợi nhuận đóng góp (registry ``roas_break_even``, the
        ladder's contribution before ads and affiliate, decision #44)."""
        return rr.break_even_roas(self.buyer_paid_covered, self.organic_contribution)

    @property
    def roas_broad(self) -> Decimal | None:
        return self.ads.roas_broad if self.ads else None

    @property
    def roas_direct(self) -> Decimal | None:
        return self.ads.roas_direct if self.ads else None

    @property
    def ads_below_break_even(self) -> bool | None:
        """Break-even check uses ROAS truc tiep (contract 10); None when either is unknown."""
        be, direct = self.break_even_roas, self.roas_direct
        return None if be is None or direct is None else direct < be

    @property
    def line_ads_gap(self) -> Decimal:
        return self.ad_spend - self.line_ads_display


@dataclass(frozen=True)
class GmvReconciliation:
    line_gmv: Decimal
    export_gmv: Decimal | None
    gap: Decimal | None  # line - export
    gap_rate: Decimal | None  # gap / export
    warn: bool  # |gap| > 2 % of export


@dataclass(frozen=True)
class ShopProfit:
    orders: int
    gmv: Decimal
    buyer_paid: Decimal
    buyer_paid_covered: Decimal
    gmv_covered: Decimal  # see ``ProductProfit.gmv_covered``
    contribution: Decimal | None  # covered lines, before ads; None = unknown (TikTok, no rate)
    total_ad_spend: Decimal  # all campaigns
    product_ad_spend: Decimal  # sum of the by-product spend
    unattributed_ad_spend: Decimal  # total - sum(product); includes zero-revenue campaigns
    zero_revenue_campaign_spend: Decimal  # informational subset of the above
    ad_spend_consistent: bool  # False when products claim more than the campaigns cost
    other_marketing_costs: Decimal
    profit: Decimal | None  # dong, ONLY at 100 % cost coverage (contract 9); else None
    covered_ad_charge: Decimal  # ads charged to covered lines (see module doc)
    covered_margin_profit: Decimal | None  # margin numerator (contract 9); None if no coverage
    reconciliation: GmvReconciliation
    missing: dict[str, int]
    products: dict[str, ProductProfit]
    #: the covered lines' affiliate commission (already inside ``contribution``)
    affiliate_commission: Decimal = ZERO

    @property
    def organic_contribution(self) -> Decimal | None:
        """Decision #44: Lợi nhuận đóng góp of the covered lines, before ads AND affiliate."""
        return None if self.contribution is None else self.contribution + self.affiliate_commission

    @property
    def cost_coverage_rate(self) -> Decimal | None:
        return safe_div(self.buyer_paid_covered, self.buyer_paid)

    @property
    def cost_coverage_pct(self) -> Decimal | None:
        return pct_points(self.cost_coverage_rate)

    @property
    def margin_is_partial(self) -> bool:
        return self.buyer_paid_covered < self.buyer_paid

    @property
    def margin_rate(self) -> Decimal | None:
        """Margin on the covered lines (never extrapolated): covered_margin_profit / covered
        buyer_paid. At 100 % coverage it is profit / buyer_paid."""
        if self.covered_margin_profit is None:
            return None
        return rr.margin(self.covered_margin_profit, self.buyer_paid_covered)

    @property
    def margin_pct(self) -> Decimal | None:
        return pct_points(self.margin_rate)

    @property
    def break_even_roas(self) -> Decimal | None:
        return rr.break_even_roas(self.buyer_paid_covered, self.organic_contribution)


def reconcile_gmv(pairs: Pairs, export_gmv: Decimal | None) -> GmvReconciliation:
    line_gmv = sum((ln.order_value for ln, _ in pairs if counts_in_sales(ln)), ZERO)
    if export_gmv is None:
        return GmvReconciliation(line_gmv, None, None, None, False)
    gap = line_gmv - export_gmv
    rate = safe_div(gap, export_gmv)
    return GmvReconciliation(line_gmv, export_gmv, gap, rate, abs(rate or ZERO) > GMV_WARN_RATE)


def pools_from_product_spend(
    lines: Iterable[OrderLine], product_ad_spend: Mapping[str, Decimal]
) -> dict[str, AdsPool]:
    """SKU ad pools whose cost is the ads-report spend of the product, spread over its SKUs
    by the list value of their ad-attributed lines (feeds the display-only line ad split)."""
    sku_rev: dict[tuple[str, str], Decimal] = defaultdict(lambda: ZERO)
    prod_rev: dict[str, Decimal] = defaultdict(lambda: ZERO)
    for ln in lines:
        if ln.ad_attributed:
            sku_rev[(ln.product_id, ln.sku)] += ln.list_value
            prod_rev[ln.product_id] += ln.list_value
    pools: dict[str, AdsPool] = {}
    for (product, sku), rev in sku_rev.items():
        spend = product_ad_spend.get(product)
        if spend is None or prod_rev[product] <= 0:
            continue
        pools[sku] = AdsPool(spend * rev / prod_rev[product], rev)
    return pools


def _product_rows(pairs: Pairs) -> dict[str, list[tuple[OrderLine, ProfitBreakdown]]]:
    out: dict[str, list[tuple[OrderLine, ProfitBreakdown]]] = defaultdict(list)
    for ln, pb in pairs:
        out[ln.product_id].append((ln, pb))
    return out


def unknown_orders(pairs: Pairs) -> set[str]:
    """Orders with any counted line whose cost is unknown: out of every profit figure whole (the
    rule of :func:`known_cost_profit`)."""
    return {
        ln.order_id for ln, pb in pairs if pb.excluded_reason is None and pb.contribution is None
    }


def unknown_order_ids(pairs: Pairs) -> set[str]:
    """The orders :func:`unknown_order_count` counts, by id (the Chat voucher cell restricts
    them to its own orders)."""
    ids = unknown_orders(pairs)
    ids |= {ln.order_id for ln, _ in pairs if getattr(ln, "status", None) is OrderStatus.UNKNOWN}
    return ids


def unknown_order_count(pairs: Pairs) -> int:
    """Sale orders whose profit is unknown (batch-1204 T8-7): an order with a counted line whose
    cost, fee or another operand is missing (:func:`unknown_orders`), plus an order whose status
    no mapping knows (``OrderStatus.UNKNOWN``). They stay in đơn and GMV, out of every profit
    figure whole; shown as a count beside the coverage, never as 0. In-transit orders are not
    in it: they have their own ids (``in_transit_orders``)."""
    return len(unknown_order_ids(pairs))


def _net_value(ln: OrderLine) -> Decimal:
    """The line's GMV on Shopee's confirmed basis: after the seller-borne voucher."""
    return ln.order_value - ln.seller_voucher


def known_cost_net_gmv(pairs: Pairs) -> Decimal:
    """The numerator of the known-cost share (:attr:`KnownCostProfit.gmv_share_pct` x the shop
    GMV / 100): the confirmed-basis GMV of the sale lines of orders whose costs are all known.
    Additive over days (an order's lines share one day), so the stored day rows carry it and a
    window's share is the sum of its days over the sum of their GMV (owner #85/#94)."""
    unknown = unknown_orders(pairs)
    return sum(
        (
            _net_value(ln)
            for ln, pb in pairs
            if pb.excluded_reason is None and ln.order_id not in unknown and counts_in_sales(ln)
        ),
        ZERO,
    )


def delivered_line_net(pairs: Pairs) -> Decimal:
    """The denominator of the cost coverage: the net GMV of the DELIVERED sale lines (the lines
    that carry profit: ``excluded_reason is None``, ``counts_in_sales``), the pool
    :func:`known_cost_net_gmv` is a part of, so the coverage cannot pass 100 %. Additive over days
    (stored in the day row, :data:`DELIVERED_LINE_NET_KEY`)."""
    return sum(
        (_net_value(ln) for ln, pb in pairs if pb.excluded_reason is None and counts_in_sales(ln)),
        ZERO,
    )


def kept_line_net(pairs: Pairs) -> Decimal:
    """The numerator of the line completeness: the net GMV of the sale lines Seller Centre keeps
    (``counts_in_product_sales``: unshipped and in-transit lines in, cancelled and refunds out),
    after the seller voucher. Additive over days (:data:`COMPLETENESS_KEPT_NET_KEY`)."""
    return sum((_net_value(ln) for ln, _ in pairs if counts_in_product_sales(ln)), ZERO)


@dataclass(frozen=True)
class Reliability:
    """The two ratios of the profit gate and their verdict (1 decimal, like the figure)."""

    cost_coverage_pct: Decimal | None  # known-cost GMV / shop GMV (the known share)
    #: kept lines / (headline GMV - cancelled GMV) over the checkable days; ``None`` = no checkable
    #: day (or no base), nothing to detect
    line_completeness_pct: Decimal | None
    passes: bool
    #: the days whose headline is an independent total (internal, never shown on a screen)
    checkable_days: int = 0


def day_completeness(
    pairs: Pairs,
    *,
    checkable: bool,
    headline_gmv: Decimal | None,
    cancelled_gmv: Decimal | None,
) -> tuple[Decimal, Decimal, int]:
    """One day's terms of the line completeness: (kept lines' net, base = headline GMV -
    cancelled GMV, checkable day count 0 or 1). A day is checkable only when its headline GMV is
    an independent total (``sources.gmv == "shop_totals"``, whatever the platform): a headline
    built from the order lines cannot show missing lines, and it keeps cancelled orders the kept
    lines leave out, so such a day is out of BOTH terms (0, 0, 0), never "100 %". So is a day
    whose Seller Centre cancelled total is not stated (``cancelled_gmv`` None, not a stated 0): the
    kept lines already leave the cancelled orders out, so dividing by the whole headline would
    read the cancelled share as missing lines. Additive over days (stored in the day row,
    ROWS_VERSION 24)."""
    if not checkable or headline_gmv is None or cancelled_gmv is None:
        return ZERO, ZERO, 0
    base = max(headline_gmv - cancelled_gmv, ZERO)
    return kept_line_net(pairs), base, 1


def profit_reliability(
    known_net: Decimal,
    shop_gmv: Decimal | None,
    *,
    kept_net: Decimal,
    base: Decimal,
    checkable_days: int,
) -> Reliability:
    """THE two-ratio gate (GAP-known-cost-gmv-above-gmv, D747; S1 under D684, 2027-01-02).

    - cost coverage = known-cost GMV / shop GMV (the shipped known share, #112 3a); floor
      :data:`MIN_KNOWN_GMV_SHARE_PCT`. No shop GMV: ``None``, fails (profit "—").
    - line completeness = kept lines / (headline GMV - Shopee's cancelled GMV), summed over the
      checkable days only (:func:`day_completeness`); floor :data:`MIN_LINE_COMPLETENESS_PCT`,
      no ceiling on the coverage (lines above the headline are not missing data).
    - a window with ZERO checkable days has no independent headline to judge completeness on
      (D747 judges it "only on days with an independent headline"): it keeps today's shipped
      rule, the 70-100 % band on the coverage (:func:`share_passes`)."""
    coverage = None
    if shop_gmv is not None and shop_gmv > 0:
        coverage = (known_net * 100 / shop_gmv).quantize(Decimal("0.1"))
    if coverage is None:
        return Reliability(None, None, False, checkable_days)
    if checkable_days > 0 and base > 0:
        completeness = (kept_net * 100 / base).quantize(Decimal("0.1"))
        passes = coverage >= MIN_KNOWN_GMV_SHARE_PCT and completeness >= MIN_LINE_COMPLETENESS_PCT
        return Reliability(coverage, completeness, passes, checkable_days)
    passes = MIN_KNOWN_GMV_SHARE_PCT <= coverage <= MAX_KNOWN_GMV_SHARE_PCT
    return Reliability(coverage, None, passes, checkable_days)


def share_passes(known: Decimal, shop_gmv: Decimal | None) -> bool:
    """The 70-100 % rule on a (known-cost GMV, shop GMV) pair, rounded like the figure. Today's
    rule: the fallback of :func:`profit_is_reliable` for a window without the two line figures
    (day rows built before ROWS_VERSION 24)."""
    if shop_gmv is None or shop_gmv <= 0:
        return False
    share = (known * 100 / shop_gmv).quantize(Decimal("0.1"))
    return MIN_KNOWN_GMV_SHARE_PCT <= share <= MAX_KNOWN_GMV_SHARE_PCT


def product_profits(
    pairs: Pairs,
    product_ad_spend: Mapping[str, Decimal],
    product_ads: Mapping[str, AdsFigures] | None = None,
) -> dict[str, ProductProfit]:
    """Per product: sum of contribution - its ad spend. Products that only appear in the ads
    report (no orders) are included with zero revenue."""
    rows = _product_rows(pairs)
    unknown = unknown_orders(pairs)
    out: dict[str, ProductProfit] = {}
    for product in [*rows, *(p for p in product_ad_spend if p not in rows)]:
        all_items = rows.get(product, [])
        items = [(ln, pb) for ln, pb in all_items if pb.excluded_reason is None]
        spend = product_ad_spend.get(product, ZERO)
        covered = [
            (ln, pb)
            for ln, pb in items
            if pb.contribution is not None and ln.order_id not in unknown
        ]
        contribution = sum((pb.contribution or ZERO for _, pb in covered), ZERO)
        missing: dict[str, int] = defaultdict(int)
        for _, pb in items:
            if pb.contribution is None:
                for m in pb.missing:
                    if m != "ads_allocation":
                        missing[m] += 1
        out[product] = ProductProfit(
            product_id=product,
            orders=len({ln.order_id for ln, _ in all_items if counts_in_product_sales(ln)}),
            gmv=sum((ln.order_value for ln, _ in all_items if counts_in_product_sales(ln)), ZERO),
            buyer_paid=sum((pb.revenue for _, pb in items), ZERO),
            buyer_paid_covered=sum((pb.revenue for _, pb in covered), ZERO),
            gmv_covered=sum(
                (ln.order_value for ln, _ in covered if counts_in_product_sales(ln)), ZERO
            ),
            contribution=contribution,
            ad_spend=spend,
            profit=contribution - spend,
            line_ads_display=sum((pb.ads or ZERO for _, pb in items), ZERO),
            missing=dict(missing),
            excluded_orders=len({ln.order_id for ln, pb in all_items if pb.excluded_reason}),
            ads=(product_ads or {}).get(product),
            affiliate_commission=sum((pb.commission or ZERO for _, pb in covered), ZERO),
            gmv_net=sum(
                (
                    _net_value(ln)
                    for ln, _ in all_items
                    # Shopee's confirmed GMV: the orders on the way in, the cancelled ones out
                    if counts_in_sales(ln)
                    and getattr(ln, "status", None) is not OrderStatus.CANCELLED
                ),
                ZERO,
            ),
            gmv_known_net=sum((_net_value(ln) for ln, _ in covered if counts_in_sales(ln)), ZERO),
        )
    return out


def product_known_share_pct(pp: ProductProfit) -> Decimal | None:
    """The product's known-cost GMV share (whole known orders, confirmed basis), 1 decimal."""
    if pp.gmv_net <= 0:
        return None
    return (pp.gmv_known_net * 100 / pp.gmv_net).quantize(Decimal("0.1"))


def product_profit_reliable(pp: ProductProfit) -> bool:
    """R1, per product: the same 70-100 % rule on the product's own known share. No GMV (a
    product that only has ads) or no known order: not reliable."""
    share = product_known_share_pct(pp)
    return (
        pp.ads_known
        and share is not None
        and pp.buyer_paid_covered > 0
        and MIN_KNOWN_GMV_SHARE_PCT <= share <= MAX_KNOWN_GMV_SHARE_PCT
    )


def product_profit_shown(pp: ProductProfit) -> Decimal | None:
    """Lợi nhuận ròng of the product as a screen shows it (``None`` = "—")."""
    return pp.profit if product_profit_reliable(pp) else None


def product_margin_pct_shown(pp: ProductProfit) -> Decimal | None:
    return pp.margin_pct if product_profit_reliable(pp) else None


def product_contribution_shown(pp: ProductProfit) -> Decimal | None:
    return pp.contribution if product_profit_reliable(pp) else None


def product_break_even_roas_shown(pp: ProductProfit) -> Decimal | None:
    return pp.break_even_roas if product_profit_reliable(pp) else None


def shop_profit(
    pairs: Pairs,
    *,
    campaigns: Sequence[AdCampaign],
    product_ad_spend: Mapping[str, Decimal],
    other_marketing_costs: Decimal = ZERO,
    export_gmv: Decimal | None = None,
    product_ads: Mapping[str, AdsFigures] | None = None,
    ads_known: bool = True,
) -> ShopProfit:
    products = {
        k: replace(p, ads_known=ads_known)
        for k, p in product_profits(pairs, product_ad_spend, product_ads).items()
    }
    total_ads = sum((c.spend for c in campaigns), ZERO)
    by_product = sum(product_ad_spend.values(), ZERO)
    unattributed = total_ads - by_product
    contribution: Decimal | None = (
        None
        if any(p.contribution is None for p in products.values())
        else sum((p.contribution or ZERO for p in products.values()), ZERO)
    )
    missing: dict[str, int] = defaultdict(int)
    for p in products.values():
        for k, v in p.missing.items():
            missing[k] += v
    paid = sum((q.buyer_paid for q in products.values()), ZERO)
    paid_covered = sum((q.buyer_paid_covered for q in products.values()), ZERO)
    share = safe_div(paid_covered, paid)
    complete = paid > 0 and paid_covered == paid
    covered_ads = ZERO
    margin_num: Decimal | None = None
    if share is not None and paid_covered > 0:
        for q in products.values():
            cs = safe_div(q.buyer_paid_covered, q.buyer_paid)
            if cs is not None:  # a product's report spend follows its covered share
                covered_ads += q.ad_spend * cs
        covered_ads += unattributed * share
        if contribution is not None:
            margin_num = contribution - covered_ads - other_marketing_costs * share
    on_covered = None if contribution is None else contribution - total_ads - other_marketing_costs
    return ShopProfit(
        orders=len({ln.order_id for ln, _ in pairs if counts_in_sales(ln)}),
        gmv=sum((ln.order_value for ln, _ in pairs if counts_in_sales(ln)), ZERO),
        buyer_paid=sum((p.buyer_paid for p in products.values()), ZERO),
        buyer_paid_covered=sum((p.buyer_paid_covered for p in products.values()), ZERO),
        gmv_covered=sum((p.gmv_covered for p in products.values()), ZERO),
        contribution=contribution,
        total_ad_spend=total_ads,
        product_ad_spend=by_product,
        unattributed_ad_spend=unattributed,
        zero_revenue_campaign_spend=sum((c.spend for c in campaigns if c.revenue == 0), ZERO),
        ad_spend_consistent=unattributed >= 0,
        other_marketing_costs=other_marketing_costs,
        profit=on_covered if complete else None,
        covered_ad_charge=covered_ads,
        covered_margin_profit=margin_num,
        reconciliation=reconcile_gmv(pairs, export_gmv),
        missing=dict(missing),
        products=products,
        affiliate_commission=sum((p.affiliate_commission for p in products.values()), ZERO),
    )


def scope_margin_pct(profit: ShopProfit, item_ids: Sequence[str] = ()) -> Decimal | None:
    """ADR-122 d.12, one margin math on every screen (P99): the shop's margin for ``()``, else the
    products' :attr:`ProductProfit.margin_pct` math -- (covered contribution - the products' ad
    spend from the ads report) ÷ covered buyer_paid, summed over the products. Luồng sản phẩm,
    the builder's product list, its "hôm nay" and Kế hoạch all read this; ``None`` when no
    product of the scope has covered revenue."""
    items = tuple(dict.fromkeys(i for i in item_ids if i))
    if not items:
        return profit.margin_pct
    rows = [profit.products[i] for i in items if i in profit.products]
    if len(rows) == 1:
        return rows[0].margin_pct
    covered = sum((p.buyer_paid_covered for p in rows), ZERO)
    known = [p.profit for p in rows]
    if any(v is None for v in known):  # one product's profit is unknown: so is the scope's
        return None
    return pct_points(rr.margin(sum((v for v in known if v is not None), ZERO), covered))


NO_KNOWN_COST_LABEL = "chưa có đơn nào có đủ chi phí"


def _money(value: Decimal | None) -> int | float | None:
    """Whole đồng as int, otherwise 2 decimals (the analytics ``fmt.num`` shape)."""
    if value is None:
        return None
    if value == value.to_integral_value():
        return int(value)
    return float(value.quantize(Decimal("0.01")))


def _vn_pct(value: Decimal) -> str:
    return f"{value:.1f}".replace(".", ",")


#: where the ad spend charged to the profit (all of it, owner 02/12) comes from
ADS_SHARE_DAILY = "daily"  # the sum of the per-day spend (ads_days)
ADS_SHARE_WINDOW = "window"  # the ads report's total (no daily spend)


#: R11 (retired 02/12): the payload label of the always-0 ``ads_no_order_days`` line
NO_ORDER_DAYS_ADS_LABEL = "Quảng cáo ngày không có đơn"


@dataclass(frozen=True)
class KnownCostProfit:
    """P100 B.5: THE shop profit -- the profit of the ORDERS whose costs are all known, with its
    coverage ("trên N đơn có chi phí, X % GMV"). Tổng quan, Sản phẩm, Phân tích and Kế hoạch all
    show this one figure (:func:`known_cost_profit`); nothing is scaled to the shop GMV.

    The bridge on Tổng quan adds up exactly: ``product_profit`` (known orders' contribution minus
    the ads charged to the products) - ``ads_unattributed_charged`` - ``other_marketing_charged``
    = ``profit``, each part a whole đồng."""

    profit: Decimal | None  # known orders' contribution - their ads share - their other costs
    margin_pct: Decimal | None  # profit ÷ those orders' buyer paid (1 decimal)
    orders: int  # orders whose every counted line has its costs
    gmv: Decimal  # those orders' GMV
    gmv_share_pct: Decimal | None  # of the shop GMV (1 decimal)
    buyer_paid: Decimal = ZERO  # those orders' buyer paid (the margin base)
    ads_charged: Decimal = ZERO  # the ad spend charged to them
    ads_basis: str = ADS_SHARE_WINDOW
    product_profit: Decimal | None = None  # bridge: contribution - ads charged to products
    ads_unattributed_charged: Decimal = ZERO  # bridge: "QC không gắn sản phẩm" charged
    other_marketing_charged: Decimal = ZERO  # bridge: "chi marketing khác" charged
    ads_total: Decimal = ZERO  # all the ad spend of the window (owner 02/12: all charged)
    #: R11, retired 02/12 (every day's spend is in the ads lines): always 0, kept for the payload
    ads_no_order_days: Decimal = ZERO
    #: R1: the reliability gate withheld profit / margin (the raw figure: ``shop_profit_raw``)
    withheld: bool = False
    #: owner #99: ``False`` = no ad-cost data for the window (no daily rows, no report): every ads
    #: line of the bridge reads ``None`` ("—"), never 0. Profit itself is gated by
    #: :func:`profit_is_reliable`, which does not look at ads (reported to the owner).
    ads_known: bool = True
    #: why the gate withheld the profit when it is not the known-cost share (internal, not shown)
    withheld_reason: str | None = None
    #: T8-7: the orders in GMV whose profit is unknown (a missing operand, or an unknown status)
    unknown_orders: int = 0
    #: B10-profit-gate-r1: a shop GMV was given (the response shows one, 0 included); with it a
    #: share that cannot be computed withholds the profit instead of passing on known orders
    shop_gmv_shown: bool = False
    #: the two-ratio verdict (:func:`profit_reliability`); ``None`` = the window's days lack the
    #: line figures (rows before ROWS_VERSION 24), so :func:`profit_is_reliable` keeps today's rule
    reliability: Reliability | None = None

    @property
    def label(self) -> str:
        if self.orders == 0 or (self.profit is None and not self.withheld):
            return NO_KNOWN_COST_LABEL
        if self.gmv_share_pct is None:
            return f"trên {self.orders} đơn có chi phí"
        return f"trên {self.orders} đơn có chi phí, {_vn_pct(self.gmv_share_pct)} % GMV"

    @property
    def ads_label(self) -> str:
        """What the ads line charged (owner 02/12): all the window's ad spend."""
        charged, total = _vn_money(self.ads_charged), _vn_money(self.ads_total)
        if self.ads_basis == ADS_SHARE_DAILY:
            return f"QC đã tính theo ngày: {charged}đ / tổng chi QC {total}đ"
        return f"QC tính theo tỷ lệ doanh thu đơn có chi phí: {charged}đ / tổng chi QC {total}đ"

    def _ads(self, value: Decimal) -> int | float | None:
        return _money(value) if self.ads_known else None

    def json(self) -> dict[str, object]:
        return {
            "profit": _money(self.profit),
            "margin_pct": None if self.margin_pct is None else float(self.margin_pct),
            "orders": self.orders,
            "gmv": _money(self.gmv),
            "gmv_share_pct": None if self.gmv_share_pct is None else float(self.gmv_share_pct),
            # T8 round 3: the orders in the GMV whose profit is unknown, a number beside coverage
            "unknown_orders": self.unknown_orders,
            "net_revenue": _money(self.buyer_paid),  # no "buyer" key in any payload
            "ads_charged": self._ads(self.ads_charged),
            "ads_basis": self.ads_basis,
            "label": self.label,
            "bridge": {
                "product_profit": _money(self.product_profit),
                "ads_unattributed": self._ads(self.ads_unattributed_charged),
                "ads_no_order_days": self._ads(self.ads_no_order_days),
                "ads_no_order_days_label": NO_ORDER_DAYS_ADS_LABEL,
                "other_marketing": _money(self.other_marketing_charged),
                "profit": _money(self.profit),
                "ads_charged": self._ads(self.ads_charged),
                "ads_total": self._ads(self.ads_total),
                "ads_label": self.ads_label,
            },
        }


#: owner #103 11a: the internal reason when the window has no ad data (never shown on a screen)
NO_ADS_DATA_REASON = "chưa có dữ liệu quảng cáo"


def profit_is_reliable(kp: KnownCostProfit) -> bool:
    """THE reliability rule. With the two-ratio verdict (:func:`profit_reliability`, D747: profit
    shows only if cost coverage >= 70 % and line completeness passes), that verdict decides; no
    shop GMV means no coverage, so it withholds (S1 under D684, 2027-01-02). Without a verdict:
    share known, today's ``70 <= share <= 100``; share unknown, withheld when a shop GMV is shown
    (0 or less, e.g. stored totals of 0 -- B10-profit-gate-r1), and with no shop GMV at all,
    reliable only when there are known-cost orders. The share shown ("X % GMV") stays known /
    headline."""
    if kp.profit is None or not kp.ads_known:
        return False
    if kp.reliability is not None:
        return kp.reliability.passes
    if kp.gmv_share_pct is None:
        return not kp.shop_gmv_shown and kp.orders > 0
    return MIN_KNOWN_GMV_SHARE_PCT <= kp.gmv_share_pct <= MAX_KNOWN_GMV_SHARE_PCT


def gate_profit(kp: KnownCostProfit) -> KnownCostProfit:
    """``kp`` with the profit, its margin and the bridge profit withheld (``None``) when
    :func:`profit_is_reliable` says no; the coverage, GMV, ads and costs stay."""
    if kp.profit is None or profit_is_reliable(kp):
        return kp
    return replace(
        kp,
        profit=None,
        margin_pct=None,
        product_profit=None,
        withheld=True,
        withheld_reason=None if kp.ads_known else NO_ADS_DATA_REASON,
    )


def stored_day_profit_trusted(
    pairs: Pairs,
    day: date,
    day_gmv: Decimal | float | None = None,
    *,
    check_share: bool = True,
    reliability: Reliability | None = None,
) -> bool:
    """R1: may a STORED day profit (``shop_metrics_daily`` / ``product_metrics_daily``) be shown?
    Rows written before the in-transit fix hold ``-ads`` for a day of in-transit orders. Not
    trusted: the day has an in-transit order, or (``check_share``) its known-cost share of the
    day's GMV (``day_gmv``, else the day's lines) is outside the 70-100 % range. A day without a
    line is trusted (a zero-order day's stored profit is its ads). The share check is the same
    rule as the window's (ONE-CALC): with the day's two-ratio verdict (``reliability``, from the
    day row's line figures) it is that verdict; without one (a row before ROWS_VERSION 24) it is
    today's known / day GMV in 70-100 %."""
    day_pairs = [(ln, pb) for ln, pb in pairs if ln.order_date == day]
    if any(getattr(ln, "status", None) in NOT_FINISHED_STATUSES for ln, _ in day_pairs):
        return False
    if not check_share or not day_pairs:
        return True
    if reliability is not None:
        return reliability.passes
    counted = [(ln, pb) for ln, pb in day_pairs if pb.excluded_reason is None]
    unknown = {ln.order_id for ln, pb in counted if pb.contribution is None}
    known = sum(
        (_net_value(ln) for ln, _ in counted if ln.order_id not in unknown and counts_in_sales(ln)),
        ZERO,
    )
    whole = (
        Decimal(str(day_gmv))
        if day_gmv is not None and day_gmv > 0
        else sum((_net_value(ln) for ln, _ in counted if counts_in_sales(ln)), ZERO)
    )
    if whole <= 0:
        return True
    return MIN_KNOWN_GMV_SHARE_PCT <= known * 100 / whole <= MAX_KNOWN_GMV_SHARE_PCT


def _vn_money(value: Decimal) -> str:
    return f"{int(value.quantize(Decimal(1), rounding=ROUND_HALF_UP)):,}".replace(",", ".")


def _whole(value: Decimal) -> Decimal:
    return value.quantize(Decimal(1), rounding=ROUND_HALF_UP)


def known_cost_profit(
    profit: ShopProfit,
    pairs: Pairs,
    shop_gmv: Decimal | None,
    daily_spend: Mapping[date, Decimal] | None = None,
    ads_known: bool = True,
    cancelled_gmv: Decimal | None = ZERO,
    headline_checkable: bool = True,
) -> KnownCostProfit:
    """The one shop profit (P100 B.5), ORDER-based. An order is "có chi phí" only when every one
    of its counted lines (cancelled / undelivered ones are outside the profit base) has its
    costs; every line of any other order is left out of the profit and the margin base, and counts
    against the coverage. ``None`` (never 0) without a known-cost order.

    Ads (owner 02/12, "only real ad spend"): the profit charges ALL the ad spend of the window --
    with ``daily_spend`` (:data:`ADS_SHARE_DAILY`) the sum of the one per-day spend of
    :mod:`.ads_days`, every day counted (with or without orders, known costs or not, in transit,
    cancelled, order data missing); without it (:data:`ADS_SHARE_WINDOW`) the report's total
    spend. It is split between the products' report spend and the spend not tied to a product in
    the report's proportion, so the bridge adds up. This replaces the 25/11 C1 share and the R11
    no-order-day line (``ads_no_order_days`` stays 0). Other marketing costs follow the known
    orders' share of the buyer paid (in-transit orders counted in the whole)."""
    counted = [(ln, pb) for ln, pb in pairs if pb.excluded_reason is None]
    unknown = {ln.order_id for ln, pb in counted if pb.contribution is None}
    known = [(ln, pb) for ln, pb in counted if ln.order_id not in unknown]
    known_orders = {ln.order_id for ln, _ in known}
    moving = [(ln, pb) for ln, pb in pairs if getattr(ln, "status", None) in NOT_FINISHED_STATUSES]
    paid_all = sum((pb.revenue for _, pb in counted + moving), ZERO)
    paid_known = sum((pb.revenue for _, pb in known), ZERO)
    contribution = sum((pb.contribution or ZERO for _, pb in known), ZERO)
    # the coverage ("trên N đơn có chi phí, X % GMV") measures sales: a refund line in the profit
    # base (its settlement cost) is no sale (owner 2026-11-18), so it adds to neither N nor GMV
    known_sales = [(ln, pb) for ln, pb in known if counts_in_sales(ln)]
    gmv = sum((ln.order_value for ln, _ in known_sales), ZERO)
    # the share is on Shopee's confirmed basis (GMV after the seller-borne voucher)
    gmv_net = sum((_net_value(ln) for ln, _ in known_sales), ZERO)
    share = safe_div(paid_known, paid_all) or ZERO

    spend_total = sum((s for s in (daily_spend or {}).values() if s > 0), ZERO)
    basis = ADS_SHARE_DAILY if spend_total > 0 else ADS_SHARE_WINDOW
    ads_total = spend_total if spend_total > 0 else profit.total_ad_spend
    product_total = profit.product_ad_spend
    pool = product_total + profit.unattributed_ad_spend
    ads_products = ads_total * product_total / pool if pool > 0 else ZERO
    ads_unattributed = ads_total - ads_products
    no_order_days = ZERO
    other = profit.other_marketing_costs * share
    ads = ads_products + ads_unattributed
    value = None
    product_profit = None
    if known_orders:
        # whole đồng per bridge line, so the lines add up exactly to the figure every screen shows
        product_profit = _whole(contribution - ads_products)
        ads_unattributed, other = _whole(ads_unattributed), _whole(other)
        value = product_profit - ads_unattributed - other
    margin = None if value is None else pct_points(rr.margin(value, paid_known))
    gmv_share = None
    if shop_gmv is not None and shop_gmv > 0:
        gmv_share = (gmv_net * 100 / shop_gmv).quantize(Decimal("0.1"))
    # headline_checkable: the window's GMV is Seller Centre's total, not the lines themselves
    completeness = day_completeness(
        pairs, checkable=headline_checkable, headline_gmv=shop_gmv, cancelled_gmv=cancelled_gmv
    )
    return KnownCostProfit(
        profit=value,
        margin_pct=None if margin is None else margin.quantize(Decimal("0.1")),
        orders=len({ln.order_id for ln, _ in known_sales}),
        gmv=gmv,
        gmv_share_pct=gmv_share,
        shop_gmv_shown=shop_gmv is not None,
        reliability=profit_reliability(
            gmv_net,
            shop_gmv,
            kept_net=completeness[0],
            base=completeness[1],
            checkable_days=completeness[2],
        ),
        buyer_paid=paid_known,
        ads_charged=ads,
        ads_basis=basis,
        product_profit=product_profit,
        ads_unattributed_charged=ads_unattributed,
        other_marketing_charged=other,
        ads_total=ads_total,
        ads_no_order_days=no_order_days,
        ads_known=ads_known,
        unknown_orders=unknown_order_count(pairs),
    )
