"""Canonical components: the sums every metric formula is built from (doc §4).

A component is one platform-neutral quantity per platform, per day, per scope (shop, product,
SKU, channel, KOL). Components are sums, so a window's component is the sum of its days and a
shop's the sum of its products -- metrics are never summed, components are.

This module only declares them. Reading them from the layer-4 tables is a later step; until
then a caller hands :class:`Components` (id -> ``Decimal`` or ``None``) to
:func:`~juli_backend.services.metrics.compute.evaluate`. ``None`` means "no data", never 0.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from decimal import Decimal
from types import MappingProxyType

from juli_backend.services.metrics.registry import (
    OrderBasis,
    Platform,
    SourceSpec,
    Unit,
    source_available,
)

#: one scope's components for one window: id -> value, ``None`` (or absent) = no data
Components = Mapping[str, Decimal | None]

_C = OrderBasis.confirmed
_K = OrderBasis.known_cost
_N = OrderBasis.none


@dataclass(frozen=True)
class ComponentDef:
    id: str
    unit: Unit
    description: str
    sources: Mapping[Platform, SourceSpec] = field(default_factory=dict)
    summable: bool = True
    #: the components this one stands in for on a platform that lacks them (a reported lump)
    lump_of: tuple[str, ...] = ()
    #: in doc §4 (``False``: added by the registry for a §5 metric; see MODULE.md)
    in_doc: bool = True


def _c(
    id: str,
    unit: Unit,
    description: str,
    dataset: str,
    basis: OrderBasis,
    fld: str | None = None,
    *,
    summable: bool = True,
    in_doc: bool = True,
) -> ComponentDef:
    return ComponentDef(
        id=id,
        unit=unit,
        description=description,
        sources=MappingProxyType({Platform.shopee: SourceSpec(dataset, basis, fld)}),
        summable=summable,
        in_doc=in_doc,
    )


V, N = Unit.vnd, Unit.items

#: TikTok reports only the seller-funded discount lump, not promo / voucher / combo apart.
_OFFER_LUMP = ComponentDef(
    id="offer_seller_total",
    unit=V,
    description="seller-funded discount lump (platform gives no promo / voucher / combo split)",
    sources=MappingProxyType(
        {Platform.tiktok: SourceSpec("order_lines", _C, "seller_discount", "lump")}
    ),
    lump_of=("offer_promo", "offer_voucher", "offer_combo"),
    in_doc=False,
)

_ALL = (
    # platform shop totals (T8)
    _c("gmv", V, "platform-reported shop GMV", "shop_overview", _C, "gmv"),
    _c("orders", N, "platform-reported orders", "shop_overview", _C, "orders"),
    _c("units", N, "platform-reported units sold", "shop_overview", _C, "units"),
    # order outcomes (batch-1204 T2): Shopee's day totals (shop_overview JSONB extra), not columns
    _c(
        "cancelled_gmv",
        V,
        "cancelled after confirmation: Shopee day totals (extra.cancelled_sales); no total is "
        "unknown, never a line-based guess (resolve_cancelled)",
        "shop_overview",
        _C,
        "extra.cancelled_sales",
        in_doc=False,
    ),
    _c(
        "cancelled_orders",
        N,
        "cancelled orders of Shopee's day totals (extra.cancelled_orders)",
        "shop_overview",
        _C,
        "extra.cancelled_orders",
        in_doc=False,
    ),
    _c(
        "returned_gmv",
        V,
        "refund / return sales of Shopee's day totals (extra.returned_sales); None until fed",
        "shop_overview",
        _C,
        "extra.returned_sales",
        in_doc=False,
    ),
    _c(
        "returned_orders",
        N,
        "refund / return orders of Shopee's day totals (extra.returned_orders); None until fed",
        "shop_overview",
        _C,
        "extra.returned_orders",
        in_doc=False,
    ),
    _c(
        "in_transit_gmv",
        V,
        "GMV of the in-transit order lines (confirmed, not delivered)",
        "order_lines",
        _C,
        "in_transit_gmv",
        in_doc=False,
    ),
    _c(
        "in_transit_orders",
        N,
        "in-transit orders",
        "order_lines",
        _C,
        "in_transit_orders",
        in_doc=False,
    ),
    _c(
        "unknown_status_gmv",
        V,
        "GMV of the order lines whose status no rule maps (NULL status): in the GMV, in no outcome",
        "order_lines",
        _C,
        "unknown_status_gmv",
        in_doc=False,
    ),
    _c(
        "payout",
        V,
        "Shopee payout of the orders with an income row",
        "order_income",
        _C,
        "payout",
        in_doc=False,
    ),
    # order lines, confirmed, GMT+7 day
    _c("line_gmv", V, "GMV of confirmed order lines", "order_lines", _C, "gmv"),
    _c("line_orders", N, "distinct confirmed orders in the lines", "order_lines", _C, "order_id"),
    _c("line_units", N, "units in confirmed order lines", "order_lines", _C, "qty"),
    _c(
        "net_revenue",
        V,
        "buyer paid: deal×qty − seller voucher − combo − output VAT; 0 for an accepted refund",
        "order_lines",
        _C,
        "buyer_paid",
    ),
    _c(
        "net_revenue_known",
        V,
        "net_revenue of the known-cost orders (the profit base)",
        "order_lines",
        _K,
        "buyer_paid_known",
        in_doc=False,
    ),
    _c("cogs", V, "cost of goods of the known-cost lines", "order_lines", _K, "cogs"),
    _c("cogs_known_gmv", V, "line GMV whose cost is known", "order_lines", _C, "gmv"),
    _c("packaging", V, "packaging (no rule: 0, flagged)", "shop_rules", _K, "packaging"),
    _c("fees", V, "platform fees (actual, else formula)", "order_income", _C, "fees"),
    _c("shipping_net", V, "shipping paid by the seller, net", "order_income", _C, "shipping"),
    _c("ads_spend", V, "ads spend, one resolver (ads days)", "ads_report", _N, "expense"),
    _c(
        "ads_spend_product",
        V,
        "a product's ad cost: the campaigns that advertise it, from the ads report by product",
        "ads_report_by_product",
        _N,
        "expense",
    ),
    _c("ads_gmv_platform", V, "ads GMV, broad, placed", "ads_report", OrderBasis.placed, "gmv"),
    _c(
        "ads_gmv_direct",
        V,
        "ads GMV, direct",
        "ads_report",
        OrderBasis.placed,
        "direct_gmv",
        in_doc=False,
    ),
    _c(
        "ads_gmv_confirmed",
        V,
        "ads-attributed confirmed GMV (overlay / confirmed share)",
        "traffic_overview",
        _C,
        "ads_overlay.gmv",
        in_doc=False,
    ),
    _c(
        "ads_views",
        N,
        "ads views (days with both counts)",
        "traffic_overview",
        _N,
        "ads_views",
        in_doc=False,
    ),
    _c(
        "ads_clicks",
        N,
        "ads clicks (days with both counts)",
        "traffic_overview",
        _N,
        "ads_clicks",
        in_doc=False,
    ),
    _c(
        "ads_orders",
        N,
        "ads orders (days with both counts)",
        "traffic_overview",
        _C,
        "ads_orders",
        in_doc=False,
    ),
    _c(
        "ads_orders_platform",
        N,
        "ads orders, broad, placed (the ads report's own count)",
        "ads_report",
        OrderBasis.placed,
        "orders",
        in_doc=False,
    ),
    # D695 rule 1: the settlement deduction of every line of the known orders, flagged or not
    _c(
        "affiliate_commission",
        V,
        "affiliate commission deducted in settlement",
        "order_income",
        _C,
        "affiliate_commission",
    ),
    _c(
        "affiliate_orders",
        N,
        "orders with a flagged affiliate line (D696 rule 9)",
        "order_lines",
        _C,
        "affiliate",
        in_doc=False,
    ),
    _c(
        "ads_orders_capped",
        N,
        "the ads orders the channel rule kept per day (the stored Quảng cáo cell, v10 §6.7)",
        "channel_days",
        _C,
        "orders",
        in_doc=False,
    ),
    _c(
        "affiliate_gmv",
        V,
        "GMV of affiliate-attributed confirmed lines, scaled to shop totals",
        "affiliate_lines",
        _C,
        "gmv",
        in_doc=False,
    ),
    _c(
        "offer_promo",
        V,
        "seller promotion on non-cancelled confirmed lines",
        "order_lines",
        _C,
        "promo",
    ),
    _c("offer_voucher", V, "seller voucher", "order_lines", _C, "seller_voucher"),
    _c("offer_combo", V, "combo discount", "order_lines", _C, "combo"),
    _c(
        "other_marketing",
        V,
        "other marketing costs (shop rules)",
        "shop_rules",
        _N,
        "other_marketing_costs",
    ),
    _c("views", N, "product views (per source)", "traffic_overview", _N, "views"),
    _c("clicks", N, "product clicks (per source)", "traffic_overview", _N, "product_clicks"),
    _c(
        "add_to_cart",
        N,
        "add-to-cart count (per source)",
        "traffic_overview",
        _N,
        "add_cart_count",
        in_doc=False,
    ),
    _c("samples_cost", V, "KOL sample cost", "kol_samples", _N, "sample_cost"),
    _c(
        "stock_units",
        N,
        "stock on hand on the anchor day (sums over products, not over days)",
        "stock_history",
        _N,
        "stock",
    ),
    _c("kol_gmv", V, "GMV of a KOL's orders", "affiliate_lines", _C, "gmv", in_doc=False),
    _c(
        "kol_commission",
        V,
        "commission paid to a KOL",
        "affiliate_lines",
        _C,
        "commission",
        in_doc=False,
    ),
    _c(
        "kol_net",
        V,
        "net profit of a KOL's orders after commission",
        "affiliate_lines",
        _K,
        "net_profit",
        in_doc=False,
    ),
    _c("card_delta_gmv", V, "a card's measured ΔGMV", "measurement", _C, "delta_gmv", in_doc=False),
    _c("card_cost", V, "a card's cost", "measurement", _N, "cost", in_doc=False),
    _c("window_days", Unit.days, "days in the window", "derived", _N, None, in_doc=False),
    _c(
        "discount_amount",
        V,
        "one discount type's amount in the window (ETL-G1 gap 21: metrics.discounts)",
        "derived",
        _C,
        None,
        summable=True,
        in_doc=False,
    ),
    # one unit at the selling price (margin_sale): per-unit values, never summed
    _c(
        "sale_revenue_after_vat",
        V,
        "one unit: selling price after VAT",
        "catalog",
        _N,
        "price",
        summable=False,
        in_doc=False,
    ),
    _c(
        "sale_fees",
        V,
        "one unit: platform fees",
        "fee_table",
        _N,
        None,
        summable=False,
        in_doc=False,
    ),
    _c(
        "sale_cogs",
        V,
        "one unit: cost of goods",
        "catalog",
        _N,
        "cost",
        summable=False,
        in_doc=False,
    ),
    _c(
        "sale_packaging",
        V,
        "one unit: packaging",
        "shop_rules",
        _N,
        "packaging",
        summable=False,
        in_doc=False,
    ),
    # batch 8 A7 (Connector 0.3.40): per programme / per Flash Sale slot, Seller Centre's figures
    _c(
        "promo_programme_gmv",
        V,
        "a promotion programme's gmv (Seller Centre, batch 8 A7)",
        "promotion_programme_daily",
        _C,
        "sales",
        summable=False,  # batch 9 (G3): programmes overlap, no order id to dedupe by
        in_doc=False,
    ),
    _c(
        "promo_programme_orders",
        N,
        "a promotion programme's orders (Seller Centre, batch 8 A7)",
        "promotion_programme_daily",
        _C,
        "orders",
        summable=False,  # batch 9 (G3): programmes overlap, no order id to dedupe by
        in_doc=False,
    ),
    _c(
        "promo_programme_units",
        N,
        "a promotion programme's units (Seller Centre, batch 8 A7)",
        "promotion_programme_daily",
        _C,
        "units",
        summable=False,  # batch 9 (G3): programmes overlap, no order id to dedupe by
        in_doc=False,
    ),
    _c(
        "promo_programme_buyers",
        N,
        "a promotion programme's buyers (Seller Centre, batch 8 A7)",
        "promotion_programme_daily",
        _C,
        "buyers",
        summable=False,
        in_doc=False,
    ),
    _c(
        "flash_sale_slot_gmv",
        V,
        "a Flash Sale slot's gmv (Seller Centre, batch 8 A7)",
        "flash_sale_slot_daily",
        OrderBasis.placed,
        "sales",
        in_doc=False,
    ),
    _c(
        "flash_sale_slot_orders",
        N,
        "a Flash Sale slot's orders (Seller Centre, batch 8 A7)",
        "flash_sale_slot_daily",
        OrderBasis.placed,
        "orders",
        in_doc=False,
    ),
    _c(
        "flash_sale_slot_units",
        N,
        "a Flash Sale slot's units (Seller Centre, batch 8 A7)",
        "flash_sale_slot_daily",
        OrderBasis.placed,
        "units",
        in_doc=False,
    ),
    _c(
        "flash_sale_slot_buyers",
        N,
        "a Flash Sale slot's buyers (Seller Centre, batch 8 A7)",
        "flash_sale_slot_daily",
        OrderBasis.placed,
        "buyers",
        summable=False,
        in_doc=False,
    ),
    _c(
        "flash_sale_slot_impressions",
        N,
        "a Flash Sale slot's impressions (Seller Centre, batch 8 A7)",
        "flash_sale_slot_daily",
        OrderBasis.placed,
        "product_impression",
        in_doc=False,
    ),
    _c(
        "flash_sale_slot_clicks",
        N,
        "a Flash Sale slot's clicks (Seller Centre, batch 8 A7)",
        "flash_sale_slot_daily",
        OrderBasis.placed,
        "product_clicks",
        in_doc=False,
    ),
    _c(
        "flash_sale_product_gmv",
        V,
        "a Flash Sale product's gmv, one level only (promo_rows.flash_product_totals)",
        "flash_sale_product_daily",
        OrderBasis.placed,
        "sales",
        in_doc=False,
    ),
    _c(
        "flash_sale_product_orders",
        N,
        "a Flash Sale product's orders, one level only (promo_rows.flash_product_totals)",
        "flash_sale_product_daily",
        OrderBasis.placed,
        "orders",
        in_doc=False,
    ),
    _c(
        "flash_sale_product_units",
        N,
        "a Flash Sale product's units, one level only (promo_rows.flash_product_totals)",
        "flash_sale_product_daily",
        OrderBasis.placed,
        "units",
        in_doc=False,
    ),
    _c(
        "flash_sale_product_impressions",
        N,
        "a Flash Sale product's impressions, one level only (promo_rows.flash_product_totals)",
        "flash_sale_product_daily",
        OrderBasis.placed,
        "product_impression",
        in_doc=False,
    ),
    _c(
        "flash_sale_product_clicks",
        N,
        "a Flash Sale product's clicks, one level only (promo_rows.flash_product_totals)",
        "flash_sale_product_daily",
        OrderBasis.placed,
        "product_clicks",
        in_doc=False,
    ),
    _c(
        "voucher_gmv",
        V,
        "a voucher's sales, shop-funded vouchers only (promo_rows.voucher_totals)",
        "voucher_daily",
        OrderBasis.placed,
        "sales",
        in_doc=False,
    ),
    _c(
        "voucher_orders",
        N,
        "a voucher's orders, shop-funded vouchers only (promo_rows.voucher_totals)",
        "voucher_daily",
        OrderBasis.placed,
        "orders",
        in_doc=False,
    ),
    _c(
        "voucher_units",
        N,
        "a voucher's units, shop-funded vouchers only (promo_rows.voucher_totals)",
        "voucher_daily",
        OrderBasis.placed,
        "units",
        in_doc=False,
    ),
    _c(
        "voucher_claims",
        N,
        "a voucher's claims, shop-funded vouchers only (promo_rows.voucher_totals)",
        "voucher_daily",
        OrderBasis.placed,
        "claims",
        in_doc=False,
    ),
    _c(
        "voucher_cost",
        V,
        "a voucher's cost, shop-funded vouchers only (promo_rows.voucher_totals)",
        "voucher_daily",
        OrderBasis.placed,
        "cost",
        in_doc=False,
    ),
)

COMPONENTS: Mapping[str, ComponentDef] = MappingProxyType({c.id: c for c in (*_ALL, _OFFER_LUMP)})


def component_available(platform: Platform, component_id: str) -> bool:
    """Does ``platform`` have a source for this component? (No source: "—", never 0.)"""
    return platform in COMPONENTS[component_id].sources


def resolve_components(platform: Platform, components: Components) -> Components:
    """The components to hand ``evaluate`` for ``platform``: a lump replaces the parts it stands in
    for when the platform has none of them (``cost_offers`` = ``offer_seller_total`` on TikTok).

    The lump is carried in the first part and the others are 0, so their sum is the lump; a
    missing lump leaves the parts missing (``None``). Nothing changes on a platform that has the
    parts (Shopee).
    """
    out = dict(components)
    for lump in COMPONENTS.values():
        if not lump.lump_of or not component_available(platform, lump.id):
            continue
        if any(component_available(platform, part) for part in lump.lump_of):
            continue
        total = components.get(lump.id)
        first, *rest = lump.lump_of
        out[first] = total
        for part in rest:
            out[part] = None if total is None else Decimal(0)
    return out


def gate_source(platform: Platform, source: str, components: Components) -> Components:
    """One traffic source's components: all ``None`` when the platform has no such source.

    ``evaluate`` over the result gives ``None`` (rendered "—"), never 0.
    """
    if source_available(platform, source):
        return components
    return {cid: None for cid in components}


@dataclass(frozen=True)
class Resolved:
    """A figure and whether it is unknown (``value`` is 0 then: a dash, never a guess)."""

    value: Decimal
    unknown: bool


def resolve_cancelled(total: Decimal | None) -> Resolved:
    """THE cancelled formula (owner #316, rule 05/12): Shopee's day total of the window, nothing
    else. Order lines are NOT a fallback: a cancelled line may sit outside Shopee's total (its day
    total already leaves the order out), so scaling or summing lines would present orders as
    "cancelled after confirm" that the total never held. No total = unknown (a dash)."""
    if total is None:
        return Resolved(Decimal(0), True)
    return Resolved(total, False)


def resolve_refund(total: Decimal | None, line_refunds: Decimal | None) -> Decimal | None:
    """The refund figure (registry ``refund_gmv``). Per-order refund-status lines (the returns list,
    ``order_returns``) come FIRST. Then Shopee's returned day total, a stated 0 included (owner
    Q95: a stated 0 is a known 0). ``None`` (a dash, never 0) when neither exists.
    ``line_refunds`` is ``None`` when the window has no refund-status line at all."""
    if line_refunds is not None:
        return line_refunds
    return total
