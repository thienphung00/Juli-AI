"""P92 B-1: the product picker -- every active listing Juli knows.

Listings come from the Connector catalogue (``platform_items`` + the newest snapshot) and from the
order lines (a product that sold but is not in the catalogue yet still appears), sorted by
90-day GMV. Per row: name, item id, 30 / 90-day orders and GMV, whether a giá vốn is set, and
whether the listing is excluded (Cài đặt › Loại trừ sản phẩm). Excluded listings are left out
unless ``include_excluded`` is asked for.

"Active": the catalogue status is not an unlisted / banned / deleted one, and the name is not
Shopee's deleted-listing text. A listing nobody ever
bought and the catalogue does not know does not exist for Juli and is not listed.
"""

from __future__ import annotations

import unicodedata
from collections import defaultdict
from collections.abc import Mapping
from datetime import date
from decimal import Decimal
from typing import Any

from juli_backend.services.ingest.item_ids import is_placeholder_item
from juli_backend.services.shopee_analytics.catalog import DELETED_PRODUCT_NAME
from juli_backend.services.shopee_analytics.compute import PeriodView
from juli_backend.services.shopee_analytics.fmt import num
from juli_backend.services.shopee_analytics.loaders import ShopContext
from juli_backend.services.shopee_analytics.metrics import WindowTotals
from juli_backend.services.shopee_builder import picker_table
from juli_backend.services.shopee_builder.cost_known import lines_costed
from juli_backend.services.shopee_builder.variations import observed_skus
from juli_backend.services.shopee_profit.money import ZERO
from juli_backend.services.shopee_profit.order_profit import OrderLine, counts_in_sales
from juli_backend.services.shopee_recommendations.unit_cost import unit_cost

RECENT_DAYS = 30
SORTS = ("gmv_90d", "orders_90d", "orders_30d", "name")
DEFAULT_LIMIT = 200
MAX_LIMIT = 1000
INACTIVE_WORDS = (
    "unlist",
    "banned",
    "delete",
    "inactive",
    "hidden",
    "deleted",
    "draft",
    "da an",
    "ngung ban",
)


def fold(text: str) -> str:
    decomposed = unicodedata.normalize("NFD", text.strip().lower().replace("đ", "d"))
    return "".join(c for c in decomposed if unicodedata.category(c) != "Mn")


def names_only(path: Any) -> tuple[str, ...]:
    """A category path for a screen: only when it holds names. The Connector now stores Shopee's
    numeric ids (batch-1204 T3); no screen prints a raw id (owner decision #316), so a path with
    any all-digit entry is empty here."""
    entries = tuple(str(p) for p in (path or ()))
    return () if any(p.strip().isdigit() for p in entries) else entries


def is_active(status: str | None, name: str | None = None) -> bool:
    """Not an unlisted / banned / deleted listing: by its status, or by Shopee's deleted-listing
    name (an older catalogue row with no status still carries it)."""
    if name is not None and fold(name) == fold(DELETED_PRODUCT_NAME):
        return False
    if not status:
        return True
    word = fold(status).replace("_", " ")
    return not any(w in word for w in INACTIVE_WORDS)


def _item_has_cost(
    ctx: ShopContext, item_id: str, observed: Mapping[str, str] | None = None
) -> tuple[bool, int, int]:
    """``(every variation has a giá vốn, with cost, variations)`` per the seller's rules.

    A variation the catalogue has no seller SKU for is looked up by the SKU text of its order lines
    (the key the profit engine costs it under): combo variations are often costed that way."""
    info = ctx.catalog.items.get(item_id)
    variations = list(info.variations) if info and info.variations else []
    pairs = (
        [(v.variation_id, v.seller_sku, v.name) for v in variations]
        if variations
        else [("", info.seller_sku if info else None, None)]
    )
    seen = {p[0] for p in pairs}
    pairs += [(vid, None, None) for vid in (observed or {}) if vid and vid not in seen]
    known = 0
    for vid, sku, name in pairs:
        sku = sku or _observed_sku(observed, vid, len(pairs))
        if unit_cost(ctx.rules, item_id, vid, seller_sku=sku, variation_name=name).known:
            known += 1
    return known == len(pairs), known, len(pairs)


def _observed_sku(observed: Mapping[str, str] | None, vid: str, n_pairs: int) -> str | None:
    if not observed:
        return None
    if vid in observed:
        return observed[vid]
    if n_pairs == 1:  # a single-model listing takes the lines that name no variation
        return observed.get("") or (next(iter(observed.values())) if len(observed) == 1 else None)
    return None


def _gold_figures(
    totals: WindowTotals | None, item_id: str
) -> tuple[Decimal | None, int | None, str | None]:
    """``(GMV, đơn, basis)`` of a product over a window from its gold split only (ETL-R4): a
    product without a split on a window with gold days sold nothing (a stated 0); a window with
    no gold day (or none read) is unknown ("—", ``None``), never 0 and never the order lines."""
    split = totals.split(item_id) if totals is not None else None
    if split is not None:
        return split.gmv, split.orders, split.basis
    if totals is not None and totals.days_with_data:
        return ZERO, 0, None
    return None, None, None


def picker(
    ctx: ShopContext,
    view: PeriodView,
    anchor: date,
    *,
    query: str | None = None,
    include_excluded: bool = False,
    sort: str = "gmv_90d",
    limit: int = DEFAULT_LIMIT,
    offset: int = 0,
    view30: PeriodView | None = None,
    extra: Mapping[str, Mapping[str, Any]] | None = None,
    current: Mapping[str, Mapping[str, Any]] | None = None,
) -> dict[str, Any]:
    """The picker payload for a 90-day ``view`` ending on ``anchor``. Both GMV columns are the
    WindowTotals splits (order lines scaled to the shop totals of their own window, D85.2); pass
    the 30-day ``view30`` so the 30-day column is scaled to the 30-day totals, not the 90-day.
    No order-line fallback: a product without a gold split is 0 on a window with gold days and
    unknown (``None``) on one without (ETL-R4)."""
    if sort not in SORTS:
        raise ValueError(f"sort must be one of {list(SORTS)}")
    # order ids per product: which products sold (listed even when the catalogue does not know
    # them yet) and the unmatched count; no money is summed from the lines (ETL-R4)
    orders90: dict[str, set[str]] = defaultdict(set)
    for ln, _ in view.pairs:
        if counts_in_sales(ln):  # a returned order is no sale (owner D2)
            orders90[ln.product_id].add(ln.order_id)
    m90 = view.window_totals
    m30 = view30.window_totals if view30 is not None else None
    seen_skus = observed_skus(view.lines)
    item_lines: dict[str, list[OrderLine]] = defaultdict(list)
    for ln, _ in view.pairs:
        item_lines[ln.product_id].append(ln)
    # Order lines whose SKU matched no listing carry a placeholder id ("sku:…"): they are not a
    # product the seller can act on, so they are counted apart instead of listed.
    unmatched = {i for i in orders90 if is_placeholder_item(i) and i not in ctx.catalog.items}
    unmatched_orders = len(set().union(*(orders90[i] for i in unmatched))) if unmatched else 0
    ids = (set(ctx.catalog.items) | set(orders90)) - unmatched
    needle = fold(query) if query else None
    rows: list[dict[str, Any]] = []
    hidden = 0
    for item_id in ids:
        info = ctx.catalog.items.get(item_id)
        status = info.status if info else None
        path = names_only(getattr(info, "category_path", ()))
        if not is_active(status, getattr(info, "name", None)):
            continue
        excluded = item_id in view.excluded
        if excluded and not include_excluded:
            hidden += 1
            continue
        name = view.names.get(item_id) or ctx.catalog.name(item_id)
        if needle and needle not in fold(name) and needle not in item_id.lower():
            continue
        gmv, orders90_item, basis = _gold_figures(m90, item_id)
        gmv30_item, orders30_item, _ = _gold_figures(m30, item_id)
        all_costed, with_cost, n_var = _item_has_cost(ctx, item_id, seen_skus.get(item_id))
        # the result's own answer (profit engine) wins: one source for "có giá vốn"
        costs = getattr(view, "costs", None)  # a bare test view carries none
        if costs is not None and lines_costed(costs, item_lines.get(item_id, ())) is False:
            all_costed = False
        rows.append(
            {
                "item_id": item_id,
                "name": name,
                "status": status,
                "orders_30d": orders30_item,
                "orders_90d": orders90_item,
                "gmv_30d": num(gmv30_item),
                "gmv_90d": num(gmv),
                "gmv_basis": basis,
                "price": num(info.current_price or info.list_price) if info else None,
                "stock": info.stock if info else None,
                "variation_count": n_var if info and info.variations else 0,
                "has_cost": all_costed,
                "variations_with_cost": with_cost,
                "missing_cost_chip": None if all_costed else "thiếu giá vốn",
                "excluded": excluded,
                "exclude_reason": view.excluded.get(item_id),
                "category": path[-1] if path else None,
                "category_path": " › ".join(path) if path else None,
                # contract D (batch-1118g): what the Connector last read on the product's edit page
                # / the open-campaign page (platform_items.extra); None when it never did
                "current_first_line": ((current or {}).get(item_id) or {}).get(
                    "description_first_line"
                ),
                "current_commission_pct": ((current or {}).get(item_id) or {}).get(
                    "affiliate_commission_pct"
                ),
                **(extra or {}).get(item_id, picker_table.blank()),
            }
        )
    keys: Mapping[str, Any] = {
        "gmv_90d": lambda r: (-(r["gmv_90d"] or 0), r["item_id"]),
        "orders_90d": lambda r: (-(r["orders_90d"] or 0), r["item_id"]),
        "orders_30d": lambda r: (-(r["orders_30d"] or 0), r["item_id"]),
        "name": lambda r: (fold(r["name"]), r["item_id"]),
    }
    rows.sort(key=keys[sort])
    total = len(rows)
    limit = max(1, min(limit, MAX_LIMIT))
    return {
        "platform": "shopee",
        "window": view.window.json(),
        "sort": sort,
        "count": total,
        "offset": offset,
        "limit": limit,
        "products": rows[offset : offset + limit],
        "excluded_hidden": hidden,
        "unmatched_orders": unmatched_orders,
        "unmatched_label": "Đơn chưa khớp sản phẩm" if unmatched_orders else None,
        "missing_cost_count": sum(1 for r in rows if not r["has_cost"]),
    }


__all__ = ["DEFAULT_LIMIT", "SORTS", "is_active", "picker"]
