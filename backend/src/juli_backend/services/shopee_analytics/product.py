"""Sản phẩm: one product's page payload (header, KPI by period, Nguồn, Chi phí & giá sàn, từ khoá).

Everything is read from the same :class:`PeriodView` the overview uses, so a product shows the
same numbers here, on Tổng quan and in Xếp hạng. The header comes from the newest
``platform_item_snapshots`` row (``platform_items`` for the name and SKU); a field the platform
has not given is ``None`` and listed in ``missing_fields``.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Sequence
from datetime import date
from decimal import Decimal
from typing import Any

from juli_backend.services.metrics.registry import Platform
from juli_backend.services.shopee_analytics import funnel
from juli_backend.services.shopee_analytics.catalog import ItemInfo, Variation
from juli_backend.services.shopee_analytics.compute import SOURCE_REPORT, PeriodView
from juli_backend.services.shopee_analytics.fee_table import fold
from juli_backend.services.shopee_analytics.fmt import (
    ASSUMED_COST_LABEL,
    delta_pct,
    num,
    pct,
    ratio,
)
from juli_backend.services.shopee_analytics.funnel import CTOR_NOTE
from juli_backend.services.shopee_analytics.loaders import (
    ItemHeader,
    KeywordSeed,
    ShopContext,
)
from juli_backend.services.shopee_analytics.margins import Rates, final_margin, measured_rates
from juli_backend.services.shopee_analytics.matrix import (
    BASIS_UNKNOWN,
    ads_overlay,
    product_row,
)
from juli_backend.services.shopee_analytics.shared import five_for, five_json
from juli_backend.services.shopee_analytics.stored import ROWS_MISSING_CODE
from juli_backend.services.shopee_profit import registry_ratios as rr
from juli_backend.services.shopee_profit.floor import FloorInputs, compute_floor
from juli_backend.services.shopee_profit.ladder import affiliate_cost
from juli_backend.services.shopee_profit.money import ZERO, pct_points, safe_div
from juli_backend.services.shopee_profit.order_profit import (
    LineCosts,
    OrderLine,
    ProfitBreakdown,
    SkuCost,
    counts_in_product_sales,
    profit_lines,
    sku_cost,
    sku_cost_is_real,
)
from juli_backend.services.shopee_profit.pack import SOURCE_UNKNOWN

KEYWORD_ROLE_LABELS = {
    "chinh": "Chính",
    "phu": "Phụ",
    "thuong_hieu": "Thương hiệu",
    "loai_tru": "Loại trừ",
}
MAX_CORE_KEYWORDS = 5
TITLE_COUNTED_CHARS = 100


def _lines_of(view: PeriodView, product_id: str) -> list[tuple[OrderLine, ProfitBreakdown]]:
    return [(ln, pb) for ln, pb in view.pairs if ln.product_id == product_id]


PRICE_MARGIN_NAME = "Biên ở giá bán"
FINAL_MARGIN_NAME = "Biên cuối"
FINAL_FROM_PRODUCT = "theo tỉ lệ của sản phẩm"
NOT_COUNTED = "chưa tính"
#: dictionary.md `analytics.pack.unknown`
PACK_UNKNOWN_LABEL = "Chưa rõ hệ số gói"
#: the product page states no assumed giá vốn (ADR-122 d.12, as the builder, P92 B-7.1)
COST_MISSING_LABEL = "Chưa tính"
RATES_DAYS = 30


def _rates(view: PeriodView, product_id: str, sku: str | None) -> Rates | None:
    """The 30-day rates of one SKU (``sku``) or the whole product (None); None without sales.
    One math with the builder (``shopee_analytics.margins``, ADR-122 d.12)."""
    pairs = list(_lines_of(view, product_id))
    product_rates, by_sku = measured_rates(
        pairs,
        view.ads.product_spend.get(product_id, ZERO),
        affiliate_cost_basis=True,
        order_basis=view.pairs,
        ads_unknown=view.ads.known_spend is None,
    )
    return product_rates if sku is None else by_sku.get(sku)


def _selling_price(
    snap: ItemHeader | None, variation_id: str | None, items: list[tuple[OrderLine, Any]]
) -> tuple[Decimal | None, Decimal | None]:
    """(list, selling) price today: the variation snapshot, else the newest line, else the item."""
    for v in (snap.snapshot_variations if snap else []) or []:
        if variation_id and str(v.get("variation_id") or "") == variation_id:
            now = _dec(v.get("current_price")) or _dec(v.get("list_price"))
            listed = _dec(v.get("list_price")) or now
            if now is not None:
                return listed, now
    newest = max((ln for ln, _ in items), key=lambda ln: ln.order_date, default=None)
    if newest is not None:
        return newest.original_price, newest.deal_price
    if snap is not None and snap.current_price is not None:
        return snap.list_price or snap.current_price, snap.current_price
    return None, None


def _dec(value: Any) -> Decimal | None:
    if value is None:
        return None
    d = value if isinstance(value, Decimal) else Decimal(str(value))
    return d if d > 0 else None


def page_sku_cost(
    view: PeriodView, sku: str, lines: Sequence[OrderLine]
) -> tuple[SkuCost | None, bool]:
    """The giá vốn of a SKU on this page and whether it is real: the recommender's rule
    (``order_profit.sku_cost``, owner Q212): the per-line cost of the SKU's newest priced sold
    line (a pack-unknown variation keeps its own assumed cost), else the key's cost. ``lines``:
    the SKU's lines the floor stands on (not excluded), as ``RecoEnv.floors`` passes them."""
    costs = LineCosts(view.costs.by_key, view.costs.unknown_cost, view.costs.real_cogs)
    return sku_cost(sku, lines, costs), sku_cost_is_real(sku, lines, costs)


def price_margin(
    view: PeriodView,
    product_id: str,
    sku: str,
    list_price: Decimal | None,
    selling: Decimal | None,
    on: date,
) -> tuple[Decimal | None, str | None]:
    """ADR-122 d.12 "Biên ở giá bán": ONE order of this cost key at ``selling`` through the shop's
    fee schedule, giá vốn and đóng gói only (the builder's ``variations.unit_margin``). Only a
    real giá vốn counts; ``(None, reason)`` otherwise."""
    sold = [
        ln
        for ln, pb in view.pairs
        if ln.product_id == product_id and ln.sku == sku and pb.excluded_reason is None
    ]
    cost, real = page_sku_cost(view, sku, sold)
    if cost is None or cost.cogs is None or not real:
        return None, "cost_missing"
    if selling is None:
        return None, "price_missing"
    line = OrderLine(
        order_id="variation:1",
        sku=sku,
        product_id=product_id,
        order_date=on,
        qty=1,
        original_price=max(list_price or selling, selling),
        deal_price=selling,
    )
    pb = profit_lines([line], {sku: cost}, schedule=view.fees.schedule(product_id))[0][1]
    if pb.contribution is None:
        return None, ",".join(pb.missing) or "profit_unknown"
    if pb.revenue <= 0:
        return None, "no_revenue"
    return pb.contribution / pb.revenue, None


def margins_json(
    view: PeriodView,
    rates_view: PeriodView,
    product_id: str,
    sku: str,
    variation_id: str | None,
    snap: ItemHeader | None,
    items: list[tuple[OrderLine, Any]],
) -> dict[str, Any]:
    """Both margins of one variation (ADR-122 d.12): Biên ở giá bán (chắc chắn) and Biên cuối
    (ước tính) = it minus the variation's measured 30-day voucher / commission / ads rates, or
    its product's when the variation has no 30-day history."""
    listed, selling = _selling_price(snap, variation_id, items)
    margin, reason = price_margin(view, product_id, sku, listed, selling, view.window.end)
    own = _rates(rates_view, product_id, sku)
    rates = own or _rates(rates_view, product_id, None)
    basis = None if rates is None else ("variation" if own is not None else "product")
    final = final_margin(None if margin is None else pct_points(margin), rates)
    return {
        "selling_price": num(selling),
        "price_margin_pct": pct(pct_points(margin)),
        "price_margin_name": PRICE_MARGIN_NAME,
        "price_margin_reason": reason,
        "final_margin_pct": final,
        "final_margin_name": FINAL_MARGIN_NAME,
        "final_margin_basis": basis,
        "final_margin_note": FINAL_FROM_PRODUCT if basis == "product" else None,
        "final_margin_rates": None if rates is None else rates.json(),
    }


def sku_waterfall(
    view: PeriodView,
    ctx: ShopContext,
    product_id: str,
    *,
    assumed_costs: bool = True,
    snap: ItemHeader | None = None,
    rates_view: PeriodView | None = None,
) -> list[dict[str, Any]]:
    """Per SKU (variation): the average unit's waterfall and the floors (contract 6).

    ``assumed_costs`` False (the product page, ADR-122 d.12): a SKU without a real giá vốn shows
    no cost, margin or floor ("chưa tính") instead of the 1/3-of-price fallback; the rows then
    also carry ``orders`` and both margins (``rates_view`` = the 30-day view for the rates)."""
    by_sku: dict[str, list[tuple[OrderLine, ProfitBreakdown]]] = defaultdict(list)
    for ln, pb in _lines_of(view, product_id):
        by_sku[ln.sku].append((ln, pb))
    margin_target = ctx.rules.target("margin_pct")
    default_cap = ctx.rules.default_max_discount_pct
    out: list[dict[str, Any]] = []
    # A cost key may carry the pack ("G500002×3"); the catalogue knows the variation by its id and
    # its plain seller SKU, so each row says which variation and SKU it belongs to.
    owners: dict[str, tuple[str, str]] = {}
    for sl in view.lines:
        if sl.product_id == product_id and sl.cost_key not in owners:
            owners[sl.cost_key] = (sl.variation_id, sl.base_key)
    spend = view.ads.product_spend.get(product_id, ZERO)
    product_paid = sum(
        (pb.revenue for ln, pb in _lines_of(view, product_id) if pb.excluded_reason is None), ZERO
    )
    for sku, items in sorted(by_sku.items()):
        carrying = [(ln, pb) for ln, pb in items if pb.excluded_reason is None]
        units = sum(ln.qty for ln, _ in carrying if counts_in_product_sales(ln))
        orders = len({ln.order_id for ln, _ in carrying if counts_in_product_sales(ln)})
        list_price = view.costs.list_price.get(sku)
        cost, real = page_sku_cost(view, sku, [ln for ln, _ in carrying])
        if not assumed_costs and not real:
            cost = None
        fee = view.fees.rate(product_id)
        formula = view.fees.schedule(product_id).formula_on(view.window.end)
        paid = sum((pb.revenue for _, pb in carrying), ZERO)
        commission = sum((pb.commission or ZERO for _, pb in carrying), ZERO)  # the floor's input
        commission_shown = (
            affiliate_cost(carrying, basis=view.pairs) or ZERO
        )  # the waterfall's displayed line
        unit = Decimal(units) if units else None

        def per_unit(total: Decimal | None, unit: Decimal | None = unit) -> int | float | None:
            return None if total is None or not unit else num(total / unit)

        fees_total = sum((pb.fees_total or ZERO for _, pb in carrying), ZERO)
        cogs_total = sum((pb.cogs or ZERO for _, pb in carrying), ZERO)
        pack_total = sum((pb.packaging or ZERO for _, pb in carrying), ZERO)
        list_total = sum((pb.list_value for _, pb in carrying), ZERO)
        promo = sum((pb.promo_discount for _, pb in carrying), ZERO)
        voucher = sum((pb.voucher for _, pb in carrying), ZERO)
        combo = sum((pb.bundle for _, pb in carrying), ZERO)
        contribution = sum((pb.contribution or ZERO for _, pb in carrying), ZERO)
        ad_cost: Decimal | None = (spend * paid / product_paid) if product_paid > 0 else ZERO
        if view.ads.known_spend is None:
            ad_cost = None  # no ad data for the window: the ad cost and what depends on it is "—"
        ad_rate = safe_div(ad_cost, paid) if paid > 0 and ad_cost is not None else None
        stated = assumed_costs or real  # False = no giá vốn on this page: "chưa tính"
        floor = None
        cap = ctx.rules.max_discount_pct.get(sku)
        if cap is None:
            cap = ctx.rules.max_discount_pct.get(product_id, default_cap)
        if formula is not None:
            floor = compute_floor(
                FloorInputs(
                    list_price=list_price,
                    cogs=cost.cogs if cost else None,
                    packaging=cost.packaging if cost else None,
                    fixed_fee_per_order=formula.fixed_per_order,
                    platform_fee_rate=formula.pct_rate_on_buyer_paid,
                    ads_rate=ad_rate if ad_rate is not None else ZERO,
                    affiliate_rate=safe_div(commission, paid) if paid > 0 else ZERO,
                    target_margin_rate=None if margin_target is None else margin_target / 100,
                    seller_max_discount_rate=None if cap is None else cap / 100,
                )
            )
        paid_unit = (paid / unit) if unit else None
        breach = None
        if floor is not None and paid_unit is not None:
            if floor.operating_floor is not None and paid_unit < floor.operating_floor:
                breach = "operating"
            if floor.absolute_floor is not None and paid_unit < floor.absolute_floor:
                breach = "absolute"
        row: dict[str, Any] = {}
        if not assumed_costs:
            row = margins_json(
                view,
                rates_view or view,
                product_id,
                sku,
                owners.get(sku, ("", ""))[0] or None,
                snap,
                items,
            )
        out.append(
            {
                "sku": sku,
                "variation_id": owners.get(sku, ("", ""))[0] or None,
                "base_sku": owners.get(sku, ("", ""))[1] or None,
                "units": units,
                "orders": orders,
                **row,
                "list_price": num(list_price),
                "waterfall_per_unit": {
                    "list": per_unit(list_total),
                    "promo_discount": per_unit(promo),
                    "shop_voucher": per_unit(voucher),
                    "combo": per_unit(combo),
                    "net_revenue": per_unit(paid),
                    "platform_fees": per_unit(fees_total),
                    "cogs": per_unit(cogs_total) if stated else None,
                    "packaging": per_unit(pack_total),
                    "commission": per_unit(commission_shown),
                    "contribution_before_ads": per_unit(contribution) if stated else None,
                    "ads": per_unit(ad_cost),
                    "profit": per_unit(None if ad_cost is None else contribution - ad_cost)
                    if stated
                    else None,
                    "margin_pct": pct(pct_points(rr.margin(contribution - ad_cost, paid)))
                    if stated and ad_cost is not None
                    else None,
                    "organic_vs_ads": "unknown (đơn xuất không ghi nguồn quảng cáo)",
                },
                "cost": {
                    "cogs_per_unit": num(cost.cogs) if cost else None,
                    "cogs_source": view.costs.cogs_source.get(sku),
                    "packaging": num(cost.packaging) if cost else None,
                    "packaging_source": view.costs.packaging_source.get(sku),
                    "pack_count": view.costs.pack_count.get(sku, 1),
                    "pack_source": view.costs.pack_source.get(sku),
                    "pack_label": PACK_UNKNOWN_LABEL
                    if view.costs.pack_source.get(sku) == SOURCE_UNKNOWN
                    else None,
                    "bom": sku in view.costs.bom,
                    "label": None
                    if real
                    else (ASSUMED_COST_LABEL if assumed_costs else NOT_COUNTED),
                },
                "fee": {
                    "fixed_fee_rate_pct": pct(pct_points(fee.rate)),
                    "rate_source": fee.source,
                    "category": list(fee.category) if fee.category else None,
                    "platform_fee_rate_pct": pct(pct_points(formula.pct_rate_on_buyer_paid))
                    if formula
                    else None,
                    "fixed_per_order": num(formula.fixed_per_order) if formula else None,
                },
                "floor": None
                if floor is None
                else {
                    "absolute": num(floor.absolute_floor),
                    "operating": num(floor.operating_floor),
                    "max_discount_pct": pct(floor.max_discount_pct),
                    "max_discount_amount": num(floor.max_discount_amount),
                    "reasons": floor.reasons,
                    "net_revenue_per_unit": num(paid_unit),
                    "breach": breach,
                    "margin_target_pct": num(margin_target),
                },
            }
        )
    return out


def product_funnel_json(view: PeriodView, product_id: str) -> dict[str, Any]:
    """Where the product's Lượt xem / CTR / CTOR come from (ADR-122 d.2-d.3): its own funnel per
    source, its all-source funnel (the item-traffic reader has not covered its days), or the
    traffic tables before the source rows exist."""
    rows = view.data.funnel
    out = funnel.basis_json(rows)
    if rows is not None and rows.available:
        detail = funnel.base_from_rows(rows, "", item_ids=(product_id,)).source_detail
        out["source_detail"] = detail
        if detail == "all_sources":
            out["note"] = funnel.ALL_SOURCES_NOTE
    return out


#: S6: what a product row takes from the order lines, ads or traffic tables of the whole window
_NOT_STORED = (
    "price_min",
    "price_max",
    "list_price",
    "price_basis",
    "profit",
    "flows",
    "card_children",
    "traffic",
)
_FIVE_BLOCKS = ("discount", "extra_revenue_per_extra_spend", "margin", "orders", "aov")
_FINAL_MARGIN_KEYS = (
    "final_margin_pct",
    "final_margin_basis",
    "final_margin_note",
    "final_margin_rates",
)


def _row(view: PeriodView, product_id: str, platform: str) -> dict[str, Any]:
    """The product row; on a window with a missing day (S6) only the stored product rows' sums of
    the days they hold, everything else ``None`` (never 0, never the raw tables)."""
    row = product_row(view, product_id, platform)
    if not view.stored_days_only:
        return row
    split = view.window_totals.split(product_id)
    return {
        **row,
        **dict.fromkeys(_NOT_STORED),
        "gmv": None if split is None else num(split.gmv),
        "orders": None if split is None else split.orders,
        "line_gmv": None if split is None else num(split.line_gmv),
        "line_orders": None if split is None else split.line_orders,
        "margin_basis": BASIS_UNKNOWN,
        "levers": [
            {**dict.fromkeys(lever), "key": lever["key"], "label": lever["label"]}
            for lever in row["levers"]
        ],
    }


def _unknown_five(five: dict[str, Any]) -> dict[str, Any]:
    """S6: the five numbers stand on the order lines of both whole periods: all unknown."""
    blank = {name: dict.fromkeys(five[name]) for name in _FIVE_BLOCKS}
    blank["extra_revenue_per_extra_spend"].update(status="undefined", below_one=False)
    return {
        **five,
        **blank,
        "spend_cap": None,
        "comparison": {"available": False, "reason": ROWS_MISSING_CODE},
    }


def kpi_block(
    now: PeriodView, before: PeriodView, product_id: str, platform: str = "shopee"
) -> dict[str, Any]:
    partial = now.stored_days_only
    row = _row(now, product_id, platform)
    prev = product_row(before, product_id, platform)
    # S6: a flow table may hold the raw period rows, so a partial window shows no views / clicks
    table = now.flows.products.get(product_id) if now.flows and not partial else None
    views = clicks = None
    if table is not None:
        flows = [r for r in table.rows if not r.is_residual]
        views = sum((r.views or 0) for r in flows) or None
        clicks = sum((r.clicks or 0) for r in flows) or None
    gmv, orders = row["gmv"], row["orders"]
    # S6: part of a period is never compared with a whole one
    comparable = before.comparable_as_previous and not partial
    if not comparable:  # P100-A (A.3): never a previous figure the period cannot be compared to
        prev = {**prev, "gmv": None, "orders": None}
    five = five_json(
        five_for(now, before, None, product_id),
        comparable=comparable,
        ads_known=now.ads.known_spend is not None,
    )
    return {
        "gmv": {
            "value": gmv,
            "previous": prev["gmv"],
            "change_pct": delta_pct(
                None if gmv is None else Decimal(str(gmv)),
                None if prev["gmv"] is None else Decimal(str(prev["gmv"])),
            ),
        },
        "orders": {"value": orders, "previous": prev["orders"]},
        "views": views,
        "clicks": clicks,
        "ctr": ratio(rr.ctr(clicks, views)) if views and clicks else None,
        "ctor": ratio(rr.ctor(orders or 0, clicks)) if clicks else None,
        "ctor_note": CTOR_NOTE,
        "funnel": product_funnel_json(now, product_id),
        "aov": num(rr.aov(gmv, orders)) if gmv and orders else None,
        "profit": row["profit"],
        "five_numbers": _unknown_five(five) if partial else five,
        "coverage": now.window_totals.coverage(),
        "basis": {
            "gmv": row["gmv_basis"],
            "flows": now.data.product_flows.flows_basis.json(),
        },
    }


def keyword_block(
    seeds: list[KeywordSeed],
    market: dict[str, Any],
    title: str | None,
    view: PeriodView,
    product_id: str,
) -> dict[str, Any]:
    folded_title = fold(title or "")
    ads_kw: dict[str, dict[str, Decimal]] = defaultdict(
        lambda: {"spend": ZERO, "gmv": ZERO, "orders": ZERO}
    )
    for r in view.data.ads_reports.keyword_rows:
        if r.item_id == product_id and " › " in r.campaign:
            kw = fold(r.campaign.rsplit(" › ", 1)[1])
            ads_kw[kw]["spend"] += r.spend
            ads_kw[kw]["gmv"] += r.gmv
            ads_kw[kw]["orders"] += r.orders
    groups: dict[str, list[dict[str, Any]]] = {k: [] for k in KEYWORD_ROLE_LABELS}
    for s in sorted(seeds, key=lambda x: x.keyword):
        f = fold(s.keyword)
        pos = folded_title.find(f) if f else -1
        m = market.get(s.keyword)
        ad = ads_kw.get(f)
        groups.setdefault(s.role, []).append(
            {
                "keyword": s.keyword,
                "pattern": s.pattern,
                "in_title": pos >= 0 if title else None,
                "title_position": pos if pos >= 0 else None,
                "within_counted_chars": (pos >= 0 and pos + len(f) <= TITLE_COUNTED_CHARS)
                if title and pos >= 0
                else None,
                "market": None
                if m is None
                else {
                    "volume": m.volume,
                    "cpc_min": num(m.cpc_min),
                    "cpc_max": num(m.cpc_max),
                    "difficulty": num(m.difficulty),
                    "collected_on": m.collected_on.isoformat(),
                },
                "ads_placed": None
                if ad is None
                else {
                    "spend": num(ad["spend"]),
                    "gmv": num(ad["gmv"]),
                    "orders": num(ad["orders"]),
                },
            }
        )
    core = groups.get("chinh", [])
    covered = [k for k in core if k["in_title"]]
    return {
        "roles": {
            role: {"label": label, "keywords": groups.get(role, [])}
            for role, label in KEYWORD_ROLE_LABELS.items()
        },
        "core": {
            "used": len(core),
            "max": MAX_CORE_KEYWORDS,
            "full": len(core) >= MAX_CORE_KEYWORDS,
            "in_title": len(covered),
            "coverage_pct": pct(pct_points(safe_div(Decimal(len(covered)), Decimal(len(core)))))
            if core
            else None,
        },
        "title_counted_chars": TITLE_COUNTED_CHARS,
    }


def header_sku(info: ItemInfo | None, ambiguous: set[str] | frozenset[str]) -> str | None:
    """The SKU the header shows. The listing-level SKU of a platform row can be another listing's
    (production 2026-11-05: the TPE gloves showed the T-Clean SKU "1000"): when that SKU is held
    by several listings and is not one of this listing's own variation SKUs it is dropped, and a
    listing with exactly one own SKU shows that one."""
    if info is None:
        return None
    own = sorted({v.seller_sku for v in info.variations if v.seller_sku})
    sku = info.seller_sku
    if sku and (sku not in ambiguous or sku in own):
        return sku
    if len(own) == 1:
        return own[0]
    return None if sku in ambiguous else sku


def header_block(
    info: ItemInfo | None,
    snap: ItemHeader | None,
    view: PeriodView,
    product_id: str,
    as_of: date,
    ambiguous_skus: set[str] | frozenset[str] = frozenset(),
    platform: str = "shopee",
) -> dict[str, Any]:
    # imported here: the builder package imports this one (circular at module level)
    from juli_backend.services.shopee_builder.catalogue import names_only

    # S3: a TikTok header's price is the stored one only, never an order line's
    lines = [] if platform == Platform.tiktok else [ln for ln, _ in _lines_of(view, product_id)]
    last_line = max(lines, key=lambda ln: ln.order_date) if lines else None
    # S2: a ``products`` title (TikTok) stands only where the catalogue has no name
    listed = snap is not None and snap.source == "products"
    captured = None if snap is None or listed else snap.title
    title = (
        captured
        or (info.name if info else None)
        or (snap.title if snap is not None and listed else None)
    )
    missing: list[str] = []

    def pick(value: Any, field: str) -> Any:
        if value is None:
            missing.append(field)
        return value

    age = None
    if snap and snap.captured_at is not None:
        age = (as_of - snap.captured_at.date()).days
    return {
        "product_id": product_id,
        "title": pick(title, "title"),
        "title_chars": len(title) if title else None,
        "seller_sku": header_sku(info, ambiguous_skus),
        "status": pick(
            (snap.status if snap and snap.status else None) or (info.status if info else None),
            "status",
        ),
        "category_path": list(
            names_only(
                snap.category_path
                if snap and snap.category_path
                else (info.category_path if info else ())
            )
        )
        or None,
        "images": snap.image_urls if snap else [],
        "price": {
            "list": num(
                (snap.list_price if snap else None)
                or (last_line.original_price if last_line else None)
            ),
            "current": num(
                (snap.current_price if snap else None)
                or (last_line.deal_price if last_line else None)
            ),
            "promo_label": snap.promo_label if snap else None,
            "source": snap.source
            if snap and snap.list_price is not None
            else ("last_order_line" if last_line else None),
            "captured_at": snap.captured_at.isoformat() + "Z"
            if snap and snap.captured_at
            else None,
        },
        "stock": {
            "value": pick(snap.stock if snap else None, "stock"),
            "age_days": age,
            "stale": age is not None and age >= 3,
        },
        "reputation": {
            "rating": num(snap.rating) if snap else None,
            "rating_count": snap.rating_count if snap else None,
            "likes": snap.likes if snap else None,
            "sold_total": snap.sold_total if snap else None,
        },
        "variations": [
            {
                "variation_id": v.variation_id,
                "name": v.name,
                "seller_sku": v.seller_sku,
                "status": v.status,
            }
            for v in (info.variations if info else ())
        ],
        "missing_fields": missing,
    }


def versions_block(history: list[Any]) -> list[dict[str, Any]]:
    """The listing's snapshot versions, newest first. A snapshot is written when something
    changed, so each row says what changed against the version before it."""
    ordered = sorted(history, key=lambda r: r.captured_at)
    out: list[dict[str, Any]] = []
    prev: Any = None
    for r in ordered:
        cover = (r.image_urls or [None])[0]
        changes: list[str] = []
        if prev is not None:
            if r.title != prev.title:
                changes.append("title")
            if (r.list_price, r.current_price) != (prev.list_price, prev.current_price):
                changes.append("price")
            if list(r.image_urls or []) != list(prev.image_urls or []):
                changes.append("images")
            if ((r.image_urls or [None])[0]) != ((prev.image_urls or [None])[0]):
                changes.append("cover")
        out.append(
            {
                "captured_at": r.captured_at.isoformat() + "Z",
                "title": r.title,
                "title_chars": len(r.title) if r.title else None,
                "list_price": num(r.list_price),
                "current_price": num(r.current_price),
                "cover_url": cover,
                "image_count": len(r.image_urls or []),
                "changes": changes,
                "first": prev is None,
            }
        )
        prev = r
    out.reverse()
    return out


DAILY_NOTE_FULL = "Đơn đã xác nhận, mọi nguồn lưu lượng."
DAILY_NOTE_PARTIAL = (
    "Đơn đã xác nhận; lượt xem và lượt bấm chỉ có khi Connector đã đọc "
    "lưu lượng theo ngày của sản phẩm."
)


def daily_block(view: PeriodView, product_id: str, rows: list[Any], source: str) -> dict[str, Any]:
    """GMV, orders, views and clicks by day for the product over the selected window."""
    days: list[dict[str, Any]] = []
    if rows:
        days = [
            {
                "day": d.day.isoformat(),
                "gmv": num(d.gmv),
                "orders": num(d.orders),
                "views": num(d.views),
                "clicks": num(d.clicks),
            }
            for d in rows
        ]
    else:  # no per-source day rows: the order lines give GMV and orders only
        acc: dict[date, list[Decimal]] = defaultdict(lambda: [ZERO, ZERO])
        seen: dict[date, set[str]] = defaultdict(set)
        for ln, _ in _lines_of(view, product_id):
            if not counts_in_product_sales(ln):
                continue  # a returned order is no sale (T5 D2); a cancelled one is no product's
            acc[ln.order_date][0] += ln.order_value
            if ln.order_id not in seen[ln.order_date]:
                seen[ln.order_date].add(ln.order_id)
                acc[ln.order_date][1] += Decimal(1)
        days = [
            {
                "day": d.isoformat(),
                "gmv": num(v[0]),
                "orders": num(v[1]),
                "views": None,
                "clicks": None,
            }
            for d, v in sorted(acc.items())
        ]
        source = "order_lines" if days else "none"
    return {
        "source": source,
        "window": view.window.json(),
        "days": days,
        "note": DAILY_NOTE_FULL if source == "item_traffic_sources" else DAILY_NOTE_PARTIAL,
    }


def _stored_daily(view: PeriodView, product_id: str) -> dict[str, Any]:
    """S6: the daily series of a window with a missing day: the stored product rows, day by day."""
    rows = view.data.funnel.product_days if view.data.funnel is not None else ()
    return {
        "source": "stored_daily",
        "window": view.window.json(),
        "days": [
            {
                "day": d.day.isoformat(),
                "gmv": num(d.gmv),
                "orders": d.orders,
                "views": d.views,
                "clicks": d.clicks,
            }
            for d in sorted(rows, key=lambda r: r.day)
            if d.item_id == product_id
        ],
        "note": None,
    }


def _cost_skus(
    ctx: ShopContext,
    now: PeriodView,
    rates_view: PeriodView,
    product_id: str,
    snap: ItemHeader | None,
) -> list[dict[str, Any]]:
    """The product page's SKU rows. They are made of order lines: none for a window with a
    missing day (S6), and no "Biên cuối" when its 30-day rates would come from one."""
    if now.stored_days_only:
        return []
    skus = sku_waterfall(
        now, ctx, product_id, assumed_costs=False, snap=snap, rates_view=rates_view
    )
    if not skus:  # no sale in the window: the entered cost still shows (B7-cost-tab-no-sales)
        return catalogue_cost_rows(now, ctx, product_id, snap)
    if rates_view.stored_days_only:
        for sku in skus:
            sku.update(dict.fromkeys(_FINAL_MARGIN_KEYS))
    return skus


def catalogue_cost_rows(
    view: PeriodView, ctx: ShopContext, product_id: str, snap: ItemHeader | None
) -> list[dict[str, Any]]:
    """The cost tab of a product with no order line in the window: one row per catalogue
    variation (the item itself when it lists none) with the entered giá vốn (the shared cost
    order, incl. the one-variation fallback; never the 1/3 assumption), ONE order at today's
    price through the fee schedule, and both floors with no measured QC / hoa hồng rate. What
    only orders give (units, voucher, hoa hồng, DVHT, Biên cuối) stays None."""
    # shopee_recommendations imports this module (via critical): import at call time
    from juli_backend.services.shopee_recommendations.unit_cost import unit_cost

    info = ctx.catalog.items.get(product_id)
    if info is None:
        return []
    variations: list[Variation | None] = [*info.variations] or [None]
    one = len(variations) == 1
    margin_target = ctx.rules.target("margin_pct")
    cap = ctx.rules.max_discount_pct.get(product_id, ctx.rules.default_max_discount_pct)
    schedule = view.fees.schedule(product_id)
    formula = schedule.formula_on(view.window.end)
    fee = view.fees.rate(product_id)
    out: list[dict[str, Any]] = []
    for v in variations:
        vid = v.variation_id if v else ""
        seller = (v.seller_sku if v else None) or (info.seller_sku if one else None)
        key = seller or (v.name if v and v.name else None) or vid or product_id
        uc = unit_cost(
            ctx.rules, product_id, vid, seller_sku=seller, variation_name=v.name if v else None
        )
        listed, selling = _selling_price(snap, vid or None, [])
        cost = SkuCost(key, uc.cogs, uc.packaging or ZERO, vat=uc.vat) if uc.known else None
        pb: ProfitBreakdown | None = None
        if cost is not None and selling is not None:
            line = OrderLine(
                order_id="catalogue:1",
                sku=key,
                product_id=product_id,
                order_date=view.window.end,
                qty=1,
                original_price=max(listed or selling, selling),
                deal_price=selling,
            )
            pb = profit_lines([line], {key: cost}, schedule=schedule)[0][1]
        margin = (
            pb.contribution / pb.revenue
            if pb is not None and pb.contribution is not None and pb.revenue > 0
            else None
        )
        floor = None
        if formula is not None:
            floor = compute_floor(
                FloorInputs(
                    list_price=listed,
                    cogs=uc.cogs,
                    packaging=uc.packaging or ZERO,  # not stated = 0, as the order path
                    fixed_fee_per_order=formula.fixed_per_order,
                    platform_fee_rate=formula.pct_rate_on_buyer_paid,
                    ads_rate=ZERO,
                    affiliate_rate=ZERO,
                    target_margin_rate=None if margin_target is None else margin_target / 100,
                    seller_max_discount_rate=None if cap is None else cap / 100,
                )
            )

        def unit(value: Decimal | None, pb: ProfitBreakdown | None = pb) -> int | float | None:
            return None if pb is None or value is None else num(value)

        out.append(
            {
                "sku": key,
                "variation_id": vid or None,
                "base_sku": seller,
                "units": 0,
                "orders": 0,
                "selling_price": num(selling),
                "price_margin_pct": pct(pct_points(margin)),
                "price_margin_name": PRICE_MARGIN_NAME,
                "price_margin_reason": None
                if margin is not None
                else ("cost_missing" if not uc.known else "price_missing"),
                **dict.fromkeys(_FINAL_MARGIN_KEYS),
                "final_margin_name": FINAL_MARGIN_NAME,
                "list_price": num(listed),
                "waterfall_per_unit": {
                    "list": unit(pb.list_value if pb else None),
                    "promo_discount": unit(pb.promo_discount if pb else None),
                    "shop_voucher": None,
                    "combo": None,
                    "net_revenue": unit(pb.revenue if pb else None),
                    "platform_fees": unit(pb.fees_total if pb else None),
                    "cogs": unit(pb.cogs if pb else None),
                    "packaging": unit(pb.packaging if pb else None),
                    "commission": None,
                    "contribution_before_ads": unit(pb.contribution if pb else None),
                    "ads": None,
                    "profit": None,
                    "margin_pct": None,
                    "organic_vs_ads": None,
                },
                "cost": {
                    "cogs_per_unit": num(uc.cogs),
                    "cogs_source": "real" if uc.known else None,
                    "packaging": num(uc.packaging),
                    "packaging_source": "real" if uc.packaging is not None else "assumed",
                    "pack_count": uc.pack_count,
                    "pack_source": uc.pack_source,
                    "pack_label": PACK_UNKNOWN_LABEL if uc.pack_source == SOURCE_UNKNOWN else None,
                    "bom": uc.bom,
                    "label": None if uc.known else NOT_COUNTED,
                },
                "fee": {
                    "fixed_fee_rate_pct": pct(pct_points(fee.rate)),
                    "rate_source": fee.source,
                    "category": list(fee.category) if fee.category else None,
                    "platform_fee_rate_pct": pct(pct_points(formula.pct_rate_on_buyer_paid))
                    if formula
                    else None,
                    "fixed_per_order": num(formula.fixed_per_order) if formula else None,
                },
                "floor": None
                if floor is None
                else {
                    "absolute": num(floor.absolute_floor),
                    "operating": num(floor.operating_floor),
                    "max_discount_pct": pct(floor.max_discount_pct),
                    "max_discount_amount": num(floor.max_discount_amount),
                    "reasons": floor.reasons,
                    "net_revenue_per_unit": None,
                    "breach": None,
                    "margin_target_pct": num(margin_target),
                },
            }
        )
    return out


def _part_of(total: Decimal | None, value: Decimal, of: Decimal) -> Decimal | None:
    """``total`` x ``value`` / ``of``; 0 of a total of 0, ``None`` without a share."""
    if total is None or total == 0:
        return total
    return total * value / of if of > 0 else None


def ads_campaigns_block(view: PeriodView, product_id: str) -> dict[str, Any]:
    """The ad campaigns this product is in: its spend (allocated to the window, as the shop
    totals are) and the report's placed-order figures prorated to the same share."""
    reports = view.data.ads_reports.campaign_rows
    rows: list[dict[str, Any]] = []
    for c in view.ads.campaigns:
        spend = c.products.get(product_id)
        if spend is None:
            continue
        mine = [r for r in reports if r.key in c.report_keys and r.item_id == product_id]
        report_spend = sum((r.spend for r in mine), ZERO)
        k = safe_div(spend, report_spend) if report_spend > 0 else None
        gmv = sum((r.gmv for r in mine), ZERO)
        direct = sum((r.direct_gmv for r in mine), ZERO)
        orders = sum((r.orders for r in mine), ZERO)
        if c.source != SOURCE_REPORT:
            # C2: the product's part of the campaign's own figures (its share of the report's),
            # never a report's sales carried into days the campaign did not sell
            part = [r for r in reports if r.key in c.report_keys and r.item_id]
            own_gmv, own_direct, own_orders = (
                _part_of(total, value, sum((getattr(r, attr) for r in part), ZERO))
                for total, value, attr in (
                    (c.gmv, gmv, "gmv"),
                    (c.direct_gmv, direct, "direct_gmv"),
                    (c.orders, orders, "orders"),
                )
            )
            rows.append(
                {
                    "campaign_key": c.key,
                    "name": c.name,
                    "running": c.running,
                    "spend": num(spend),
                    "gmv_placed": num(own_gmv),
                    "direct_gmv_placed": num(own_direct),
                    "orders_placed": num(own_orders),
                    "roas_broad": None if own_gmv is None else ratio(safe_div(own_gmv, spend), 2),
                    "roas_direct": None
                    if own_direct is None
                    else ratio(safe_div(own_direct, spend), 2),
                }
            )
            continue
        rows.append(
            {
                "campaign_key": c.key,
                "name": c.name,
                "running": c.running,
                "spend": num(spend),
                "gmv_placed": num(gmv * k) if k is not None else None,
                "direct_gmv_placed": num(direct * k) if k is not None else None,
                "orders_placed": num(orders * k) if k is not None else None,
                "roas_broad": ratio(safe_div(gmv, report_spend), 2) if report_spend > 0 else None,
                "roas_direct": ratio(safe_div(direct, report_spend), 2)
                if report_spend > 0
                else None,
            }
        )
    rows.sort(key=lambda r: -(r["spend"] or 0))
    return {"campaigns": rows}


def build_product_page(
    ctx: ShopContext,
    product_id: str,
    views: dict[str, tuple[PeriodView, PeriodView]],
    selected: str,
    snap: ItemHeader | None,
    seeds: list[KeywordSeed],
    market: dict[str, Any],
    as_of: date,
    *,
    history: list[Any] | None = None,
    daily: tuple[list[Any], str] | None = None,
    freshness: dict[str, Any] | None = None,
    platform: str = "shopee",
) -> dict[str, Any]:
    now, before = views[selected]
    info = ctx.catalog.items.get(product_id)
    header = header_block(info, snap, now, product_id, as_of, ctx.catalog.ambiguous_skus, platform)
    header["versions"] = versions_block(history or [])
    return {
        "platform": "shopee",
        "order_basis": {"key": "confirmed", "label": "Đơn đã xác nhận"},
        "period": {
            "selected": selected,
            "window": now.window.json(),
            "previous": before.window.json(),
        },
        "header": header,
        "kpi_by_period": {
            key: kpi_block(n, b, product_id, platform) for key, (n, b) in views.items()
        },
        "nguon": _row(now, product_id, platform),
        "ads": {
            **ads_overlay(now, product_id, platform=platform),
            **ads_campaigns_block(now, product_id),
        },
        "daily": _stored_daily(now, product_id)
        if now.stored_days_only
        else daily_block(now, product_id, *(daily or ([], "none"))),
        "freshness": freshness,
        "cost_and_floor": {
            "skus": _cost_skus(
                ctx, now, views["30d"][0] if "30d" in views else now, product_id, snap
            ),
            "coverage_label": COST_MISSING_LABEL,
            "margin_note": "Biên ở giá bán: một đơn ở giá bán hôm nay sau phí sàn, giá "
            "vốn, đóng gói. Biên cuối: trừ thêm tỉ lệ voucher shop, hoa hồng tiếp thị "
            "liên kết và quảng cáo đo được trong 30 ngày.",
            "floor_note": "Giá sàn tuyệt đối = (giá vốn + đóng gói + phí cố định/đơn) ÷ (1 − phí "
            "sàn %); "
            "giá sàn vận hành trừ thêm QC %, hoa hồng % và biên mục tiêu %.",
        },
        "keywords": keyword_block(seeds, market, header["title"], now, product_id),
    }
