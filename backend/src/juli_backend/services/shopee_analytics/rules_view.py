"""The seller's rules relevant to profit, as the analytics read them (``shop_rules``, current).

Cost rules (contract 13): ``sku_cost`` (scope = SKU or variation id, per unit), ``product_cost``
(scope = item id, per unit), ``packaging_cost`` (scope = SKU or item id, per order line). The
P91 D-12 adds ``pack_count`` (scope = variation: single items per sold unit), ``pack_components``
(scope = listing without a SKU: component SKU x quantity), ``vat_rate`` (scope = SKU, percent)
and the shop flags ``prices_include_vat`` / ``cost_includes_vat`` (true / false; absent = not
stated).
The targets and the daily marketing cap are the Cài đặt › Mục tiêu keys; they are read by the names
below (the first present alias wins) and are simply absent until the seller sets them -- a
missing target is ``None``, never a default.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field, replace
from decimal import Decimal
from typing import Any

from juli_backend.services.shopee_profit.cost_order import first_unit_cost
from juli_backend.services.shopee_profit.pack import Component, parse_components

SKU_COST = "sku_cost"
PRODUCT_COST = "product_cost"
PACKAGING_COST = "packaging_cost"
MIN_MARGIN_PCT = "min_margin_pct"
MAX_DISCOUNT_PCT = "max_discount_pct"
DEFAULT_MAX_DISCOUNT_PCT = "default_max_discount_pct"
PACK_COUNT = "pack_count"
PACK_COMPONENTS = "pack_components"
VAT_RATE = "vat_rate"
VAT_RATE_DEFAULT = "vat_rate_default"
PRICES_INCLUDE_VAT = "prices_include_vat"
COST_INCLUDES_VAT = "cost_includes_vat"
#: P92 B-1: listings the shop leaves out of cards and product lists (scope = item id).
EXCLUDED = "excluded"
EXCLUDE_REASON = "exclude_reason"

TARGET_ALIASES: dict[str, tuple[str, ...]] = {
    "gmv_month": ("monthly_gmv_target", "target_gmv_month", "gmv_target_month"),
    "orders_month": ("monthly_orders_target", "target_orders_month", "orders_target_month"),
    "aov_month": ("monthly_aov_target", "target_aov_month", "aov_target_month"),
    "margin_pct": (
        "monthly_margin_target",
        "target_margin_pct",
        "margin_target_pct",
        MIN_MARGIN_PCT,
    ),
    "daily_marketing_cap": ("daily_marketing_cap", "marketing_cap_daily", "daily_ad_budget_cap"),
}
RULE_KEYS_READ: tuple[str, ...] = (
    SKU_COST,
    PRODUCT_COST,
    PACKAGING_COST,
    MAX_DISCOUNT_PCT,
    DEFAULT_MAX_DISCOUNT_PCT,
    PACK_COUNT,
    PACK_COMPONENTS,
    VAT_RATE,
    PRICES_INCLUDE_VAT,
    COST_INCLUDES_VAT,
    VAT_RATE_DEFAULT,
    EXCLUDED,
    EXCLUDE_REASON,
    *(alias for aliases in TARGET_ALIASES.values() for alias in aliases),
)


def _number(value: Any) -> Decimal | None:
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, dict):  # tolerate {"value": n}
        return _number(value.get("value"))
    try:
        return Decimal(str(value))
    except (ArithmeticError, ValueError):  # an unreadable value is "not set"
        return None


_MONTH = re.compile(r"\d{4}-\d{2}")


@dataclass(frozen=True)
class RuleRow:
    rule_key: str
    scope_ref: str
    value: Any


@dataclass
class ProfitRules:
    sku_cost: dict[str, Decimal] = field(default_factory=dict)
    product_cost: dict[str, Decimal] = field(default_factory=dict)
    packaging_by_key: dict[str, Decimal] = field(default_factory=dict)
    max_discount_pct: dict[str, Decimal] = field(default_factory=dict)
    default_max_discount_pct: Decimal | None = None
    #: scope (``item_id:variation_id`` or ``item_id``) -> single items per sold unit.
    pack_count: dict[str, int] = field(default_factory=dict)
    #: scope -> bill of materials of a listing with no SKU of its own.
    pack_components: dict[str, tuple[Component, ...]] = field(default_factory=dict)
    #: scope or seller SKU -> VAT rate as a fraction (0.08 for 8 %).
    vat_rate: dict[str, Decimal] = field(default_factory=dict)
    #: owner 2026-11-19: the shop-wide rate for a SKU with no rate of its own (None = not set).
    vat_rate_default: Decimal | None = None
    #: None = the seller has not said (profit is then shown before VAT).
    prices_include_vat: bool | None = None
    cost_includes_vat: bool | None = None
    #: item id -> the reason it is excluded (P92 B-1); sales stay in the shop totals.
    excluded: dict[str, str] = field(default_factory=dict)
    targets: dict[str, Decimal | None] = field(default_factory=dict)
    #: month ("YYYY-MM") -> target name -> value, from the seller import's monthly targets (Step 4).
    targets_by_month: dict[str, dict[str, Decimal]] = field(default_factory=dict)
    #: T6-J3: seller SKU text -> the scopes sharing it whose rule values differ (a shared combo
    #: SKU). Such a text is never aliased: the exact ``item:variation`` scope is the only match.
    sku_alias_collisions: dict[str, tuple[str, ...]] = field(default_factory=dict)
    #: T6-J1: item id -> the variation ids the catalogue lists for it (set by the loader). An item
    #: the catalogue does not list has no entry: a line with no variation then stays assumed.
    catalog_variations: dict[str, tuple[str, ...]] = field(default_factory=dict)

    def target(self, name: str) -> Decimal | None:
        return self.targets.get(name)

    def for_month(self, month: str) -> ProfitRules:
        """These rules with the month's own targets over the shop-wide ones."""
        merged = dict(self.targets)
        merged.update(self.targets_by_month.get(month, {}))
        return replace(self, targets=merged)


def read_rules(rows: Iterable[RuleRow]) -> ProfitRules:
    rules = ProfitRules()
    shop_wide: dict[str, Decimal] = {}
    monthly: dict[str, dict[str, Decimal]] = {}
    flagged: set[str] = set()
    reasons: dict[str, str] = {}
    for row in rows:
        scope = (row.scope_ref or "").strip()
        if row.rule_key == EXCLUDED and scope:
            if row.value is True:
                flagged.add(scope)
            continue
        if row.rule_key == EXCLUDE_REASON and scope:
            if isinstance(row.value, str):
                reasons[scope] = row.value
            continue
        if row.rule_key in (PRICES_INCLUDE_VAT, COST_INCLUDES_VAT) and not scope:
            if isinstance(row.value, bool):
                setattr(rules, row.rule_key, row.value)
            continue
        if row.rule_key == PACK_COMPONENTS and scope:
            components = parse_components(row.value)
            if components:
                rules.pack_components[scope] = components
            continue
        number = _number(row.value)
        if number is None:
            continue
        if row.rule_key == SKU_COST and scope:
            rules.sku_cost[scope] = number
        elif row.rule_key == PRODUCT_COST and scope:
            rules.product_cost[scope] = number
        elif row.rule_key == PACKAGING_COST and scope:
            rules.packaging_by_key[scope] = number
        elif row.rule_key == PACK_COUNT and scope:
            if number == number.to_integral_value() and number >= 1:
                rules.pack_count[scope] = int(number)
        elif row.rule_key == VAT_RATE and scope:
            rules.vat_rate[scope] = number / 100
        elif row.rule_key == VAT_RATE_DEFAULT and not scope:
            rules.vat_rate_default = number / 100
        elif row.rule_key == MAX_DISCOUNT_PCT and scope:
            rules.max_discount_pct[scope] = number
        elif row.rule_key == DEFAULT_MAX_DISCOUNT_PCT and not scope:
            rules.default_max_discount_pct = number
        elif not scope:
            shop_wide[row.rule_key] = number
        elif _MONTH.fullmatch(scope):
            monthly.setdefault(scope, {})[row.rule_key] = number
    rules.excluded = {item: reasons.get(item, "khac") for item in sorted(flagged)}
    for name, aliases in TARGET_ALIASES.items():
        rules.targets[name] = next((shop_wide[a] for a in aliases if a in shop_wide), None)
        for month, keyed in monthly.items():
            value = next((keyed[a] for a in aliases if a in keyed), None)
            if value is not None:
                rules.targets_by_month.setdefault(month, {})[name] = value
    return rules


def rules_summary(rules: ProfitRules) -> Mapping[str, Any]:
    return {
        "sku_cost_count": len(rules.sku_cost),
        "product_cost_count": len(rules.product_cost),
        "packaging_count": len(rules.packaging_by_key),
        "pack_count_count": len(rules.pack_count),
        "bom_count": len(rules.pack_components),
        "vat_rate_count": len(rules.vat_rate),
        "prices_include_vat": rules.prices_include_vat,
        "cost_includes_vat": rules.cost_includes_vat,
        "excluded_count": len(rules.excluded),
        "sku_alias_collision_count": len(rules.sku_alias_collisions),
        # T6b-B: the colliding SKU texts and the scopes sharing each (data only, sorted)
        "sku_alias_collisions": [
            {"sku": sku, "scopes": list(scopes)}
            for sku, scopes in sorted(rules.sku_alias_collisions.items())
        ],
        "targets": {k: (float(v) if v is not None else None) for k, v in rules.targets.items()},
    }


def with_sku_aliases(rules: ProfitRules, scope_to_sku: Mapping[str, str]) -> ProfitRules:
    """The seller import keys per-SKU rules by ``item_id`` or ``item_id:variation_id``; order lines
    carry the seller SKU text. Add each imported value under its seller SKU too (an explicit
    seller-SKU key wins).

    T6-J3: one SKU text on several scopes whose values differ (a shared combo SKU) is a collision:
    it is not aliased (the first would win by accident) and is listed in ``sku_alias_collisions``;
    the exact ``item:variation`` scope still matches its own lines."""
    collisions: dict[str, tuple[str, ...]] = {}

    def alias(values: dict[str, Decimal]) -> dict[str, Decimal]:
        out = dict(values)
        by_sku: dict[str, list[str]] = {}
        for scope in values:
            sku = scope_to_sku.get(scope)
            if sku:
                by_sku.setdefault(sku, []).append(scope)
        for sku, scopes in by_sku.items():
            if len({values[scope] for scope in scopes}) > 1:
                collisions[sku] = tuple(sorted({*collisions.get(sku, ()), *scopes}))
            elif sku not in out:
                out[sku] = values[scopes[0]]
        return out

    aliased = replace(
        rules,
        sku_cost=alias(rules.sku_cost),
        packaging_by_key=alias(rules.packaging_by_key),
        max_discount_pct=alias(rules.max_discount_pct),
        vat_rate=alias(rules.vat_rate),
    )
    return replace(aliased, sku_alias_collisions={**rules.sku_alias_collisions, **collisions})


def item_lone_cost(rules: ProfitRules, item: str) -> Decimal | None:
    """T6-J1: the cost of ``item``'s ONE catalogue variation, when the catalogue lists exactly one
    variation and it has an ``item:variation`` rule; else None (several variations, an unlisted
    item, or no rule: a line with no variation then needs a ``product_cost``)."""
    # duck-typed rules (a stand-in without a catalogue list) simply have no lone variation
    catalogue = getattr(rules, "catalog_variations", None) or {}
    variations = catalogue.get(item, ())
    if len(variations) == 1 and variations[0]:
        return rules.sku_cost.get(f"{item}:{variations[0]}")
    return None


def only_variation_costs(rules: ProfitRules) -> dict[str, Decimal]:
    """T6-J1: item id -> :func:`item_lone_cost`, for every item that has one (a precomputed view
    for a loop over many lines)."""
    out: dict[str, Decimal] = {}
    for item in getattr(rules, "catalog_variations", None) or {}:
        value = item_lone_cost(rules, item)
        if value is not None:
            out[item] = value
    return out


def resolve_unit_cost(
    rules: ProfitRules,
    *,
    scope: str | None,
    base: str | None,
    item: str,
    only_variation: Mapping[str, Decimal] | None = None,
) -> Decimal | None:
    """:func:`first_unit_cost` on ProfitRules. ``only_variation`` is the precomputed
    :func:`only_variation_costs` (engine loop); without it the item's lone cost is read directly."""
    lone = only_variation.get(item) if only_variation is not None else item_lone_cost(rules, item)
    return first_unit_cost(
        rules.sku_cost, rules.product_cost, scope=scope, base=base, item=item, lone=lone
    )
