"""T6: the picker-driven cost row (Cài đặt + Thông số shop).

The seller picks a product from the builder's list and enters the cost of ONE unit; the pack factor
(``pack_count`` rule, name regex or bill of materials) is applied by the one cost reader
(``shopee_recommendations.unit_cost.unit_cost``): the preview is that unit x pack. The value is
stored per variation (``sku_cost`` scope ``item:variation``) or per product (``product_cost``), both
through ``write_rule`` with the version reason ``cost editor``. Nothing here is a second formula.

Soft warnings (they never block a save): the new unit cost is about 10x the one already stored
(ratio 8 to 12, the typo of a pack price entered as a unit price), or unit x pack reaches the
variation's list price.

Pure functions, plus ``cost_rows`` / ``save_cost`` / ``clear_cost`` for the routes.
"""

from __future__ import annotations

import uuid
from collections.abc import Mapping, Sequence
from dataclasses import replace
from decimal import Decimal
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from juli_backend.services.shop_inputs.versions import Actor, rules_changed, write_rule
from juli_backend.services.shop_rules import rules as shop_rules
from juli_backend.services.shopee_analytics.rules_view import PRODUCT_COST, SKU_COST, ProfitRules
from juli_backend.services.shopee_recommendations.unit_cost import scope_of, unit_cost

EDITOR_REASON = "cost editor"
#: the editor's actor is the signed-in seller; ``set_by`` is never read from a request body
EDITOR_SET_BY = "seller"
RATIO_LOW = Decimal(8)
RATIO_HIGH = Decimal(12)
WARN_TEN_TIMES = "ten_times"
WARN_AT_OR_ABOVE_PRICE = "at_or_above_price"
SCOPE_VARIATION = "variation"
SCOPE_PRODUCT = "product"


class CostEditorError(ValueError):
    """A request the editor refuses; the message is safe to show."""


def _number(value: Any) -> Decimal:
    try:
        return Decimal(str(value))
    except ArithmeticError:
        raise CostEditorError("Giá vốn phải là một số") from None


def _dec(value: Any) -> Decimal | None:
    return None if value is None else Decimal(str(value))


def candidate_rules(
    rules: ProfitRules, item_id: str, variation_id: str | None, unit: Decimal
) -> ProfitRules:
    """``rules`` with the cost the seller is about to save (what the engine would read)."""
    if variation_id:
        return replace(rules, sku_cost={**rules.sku_cost, scope_of(item_id, variation_id): unit})
    return replace(rules, product_cost={**rules.product_cost, item_id: unit})


def preview_rows(
    rules: ProfitRules,
    item_id: str,
    variation_id: str | None,
    unit: Decimal,
    rows: Sequence[Mapping[str, Any]],
) -> list[dict[str, Any]]:
    """Per affected variation: the pack factor and ``unit x pack`` (``unit_cost()`` on the rules
    with the new cost). A variation-level save affects that variation; a product-level save every
    variation (``applies`` False where a variation's own cost still wins, or a bill of materials
    costs it)."""
    cand = candidate_rules(rules, item_id, variation_id, unit)
    out: list[dict[str, Any]] = []
    for row in rows:
        vid = str(row.get("variation_id") or "")
        if variation_id is not None and vid != variation_id:
            continue
        cost = unit_cost(
            cand, item_id, vid, seller_sku=row.get("sku"), variation_name=row.get("name")
        )
        total = cost.cogs
        out.append(
            {
                "variation_id": vid,
                "pack_count": cost.pack_count,
                "pack_source": cost.pack_source,
                "bom": cost.bom,
                "total": None if total is None else _json(total),
                "applies": (not cost.bom) and total is not None and total == unit * cost.pack_count,
                "list_price": row.get("list_price"),
            }
        )
    return out


def warnings(
    rules: ProfitRules,
    item_id: str,
    variation_id: str | None,
    unit: Decimal,
    previews: Sequence[Mapping[str, Any]],
) -> list[dict[str, Any]]:
    """Soft warnings for saving ``unit`` (never blocking)."""
    found: list[dict[str, Any]] = []
    existing = (
        rules.sku_cost.get(scope_of(item_id, variation_id))
        if variation_id
        else rules.product_cost.get(item_id)
    )
    if existing is not None and existing > 0 and RATIO_LOW <= unit / existing <= RATIO_HIGH:
        found.append(
            {"code": WARN_TEN_TIMES, "existing": _json(existing), "unit_cost": _json(unit)}
        )
    for p in previews:
        price, total = _dec(p.get("list_price")), _dec(p.get("total"))
        if p.get("applies") and price and total is not None and total >= price:
            found.append(
                {
                    "code": WARN_AT_OR_ABOVE_PRICE,
                    "variation_id": p["variation_id"],
                    "total": p["total"],
                    "list_price": p["list_price"],
                }
            )
    return found


def preview(
    rules: ProfitRules,
    item_id: str,
    variation_id: str | None,
    unit: Any,
    rows: Sequence[Mapping[str, Any]],
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """``(previews, warnings)`` of saving ``unit``; nothing is written."""
    _check_variation(rows, variation_id)
    amount = _checked(item_id, variation_id, unit)
    previews = preview_rows(rules, item_id, variation_id, amount, rows)
    return previews, warnings(rules, item_id, variation_id, amount, previews)


def _checked(item_id: str, variation_id: str | None, unit: Any) -> Decimal:
    amount = _number(unit)
    rule_key, scope = _scope_for(item_id, variation_id)
    try:
        shop_rules.validate_rule(rule_key, scope, amount)
    except shop_rules.RuleValidationError as exc:
        raise CostEditorError(str(exc)) from None
    return amount


def _json(value: Decimal) -> int | float:
    return int(value) if value == value.to_integral_value() else float(value)


def _actor_fields(value: shop_rules.RuleValue | None) -> dict[str, Any]:
    if value is None:
        return {"set_by": None, "set_by_user_id": None, "set_at": None}
    return {
        "set_by": value.set_by,
        "set_by_user_id": None if value.set_by_user_id is None else str(value.set_by_user_id),
        "set_at": None if value.set_at is None else value.set_at.isoformat(),
    }


def editor_rows(
    item_id: str,
    rows: Sequence[Mapping[str, Any]],
    rules: ProfitRules,
    stored: shop_rules.ShopRules,
) -> dict[str, Any]:
    """The editor's payload for one product: the product-level cost and one row per variation with
    its stored unit cost, where it comes from (``variation`` | ``product`` | None), the pack factor,
    ``unit x pack`` and who / when."""
    product_value = stored.product_cost.get(item_id)
    out_rows: list[dict[str, Any]] = []
    for row in rows:
        vid = str(row.get("variation_id") or "")
        own = stored.sku_cost.get(scope_of(item_id, vid)) if vid else None
        if own is not None:
            source, holder = SCOPE_VARIATION, own
        elif product_value is not None:
            source, holder = SCOPE_PRODUCT, product_value
        else:
            source, holder = None, None
        cost = unit_cost(
            rules, item_id, vid, seller_sku=row.get("sku"), variation_name=row.get("name")
        )
        out_rows.append(
            {
                "variation_id": vid,
                "name": row.get("name"),
                "sku": row.get("sku"),
                "list_price": row.get("list_price"),
                "pack_count": cost.pack_count,
                "pack_source": cost.pack_source,
                "has_cost": cost.known,
                "cost_source": source,
                "unit_cost": None if holder is None else holder.value,
                "total": None if cost.cogs is None else _json(cost.cogs),
                **_actor_fields(holder),
            }
        )
    return {
        "item_id": item_id,
        "product_cost": None if product_value is None else product_value.value,
        "product_cost_actor": _actor_fields(product_value),
        "variations": out_rows,
    }


class EditorData:
    """What the routes read once per request: the product's variation rows (the builder's own),
    the shop's rules as the engine reads them, and the stored rule rows (who / when)."""

    def __init__(
        self,
        name: str,
        rows: Sequence[Mapping[str, Any]],
        rules: ProfitRules,
        stored: shop_rules.ShopRules,
    ) -> None:
        self.name = name
        self.rows = rows
        self.rules = rules
        self.stored = stored


async def load_editor_data(
    session: AsyncSession, shop_id: uuid.UUID, item_id: str, *, as_of: Any, now: Any
) -> EditorData:
    """Raises ``builder.NoShopeeData`` (no numbers yet) or ``LookupError`` (unknown product)."""
    from juli_backend.services.shopee_builder import service as builder
    from juli_backend.services.shopee_recommendations import loader

    env = await loader.load_env(session, shop_id, as_of=as_of, now=now)
    if env is None:
        raise builder.NoShopeeData(str(shop_id))
    if not (item_id in env.ctx.catalog.items or env.orders_of(item_id) > 0):
        raise LookupError(item_id)
    rows = (await builder.variation_rows_for(session, shop_id, env, [item_id]))[item_id]
    stored = await shop_rules.get_rules(session, shop_id)
    return EditorData(env.name(item_id), rows, env.rules, stored)


def _scope_for(item_id: str, variation_id: str | None) -> tuple[str, str]:
    if variation_id:
        return SKU_COST, scope_of(item_id, variation_id)
    return PRODUCT_COST, item_id


def _check_variation(rows: Sequence[Mapping[str, Any]], variation_id: str | None) -> None:
    if variation_id == "":
        # An empty id has no variation scope: it would silently write the product-level cost.
        raise CostEditorError("Phân loại không hợp lệ, hãy lưu theo cả sản phẩm")
    if variation_id is not None and variation_id not in {
        str(r.get("variation_id") or "") for r in rows
    }:
        raise CostEditorError("Phân loại không thuộc sản phẩm này")


async def save_cost(
    session: AsyncSession,
    shop_id: uuid.UUID,
    *,
    item_id: str,
    variation_id: str | None,
    unit: Any,
    rows: Sequence[Mapping[str, Any]],
    rules: ProfitRules,
    user_id: uuid.UUID,
) -> dict[str, Any]:
    """Save one unit cost (per variation, or per product when ``variation_id`` is None) through
    ``write_rule`` with the reason ``cost editor``; the actor is the signed-in seller. Returns the
    preview and the soft warnings of the new value; the caller commits."""
    previews, warned = preview(rules, item_id, variation_id, unit, rows)
    rule_key, scope = _scope_for(item_id, variation_id)
    amount = _checked(item_id, variation_id, unit)
    row = await write_rule(
        session,
        shop_id,
        rule_key=rule_key,
        scope_ref=scope,
        value=amount,
        actor=Actor(set_by=EDITOR_SET_BY, user_id=user_id),
        reason=EDITOR_REASON,
    )
    return {
        "rule_key": row.rule_key,
        "scope_ref": row.scope_ref,
        "unit_cost": row.value,
        "set_by": row.set_by,
        "set_by_user_id": None if row.set_by_user_id is None else str(row.set_by_user_id),
        "set_at": row.set_at.isoformat(),
        "previews": previews,
        "warnings": warned,
    }


async def clear_cost(
    session: AsyncSession, shop_id: uuid.UUID, *, item_id: str, variation_id: str | None
) -> bool:
    """Delete one cost value: the line costs fall back to the next rule, else the 1/3 fallback.
    Returns whether a value existed."""
    rule_key, scope = _scope_for(item_id, variation_id)
    existed = await shop_rules.delete_rule(session, shop_id, rule_key=rule_key, scope_ref=scope)
    if existed:
        await rules_changed(session, shop_id, [rule_key])
    return existed


__all__ = [
    "EDITOR_REASON",
    "EDITOR_SET_BY",
    "CostEditorError",
    "EditorData",
    "candidate_rules",
    "clear_cost",
    "editor_rows",
    "load_editor_data",
    "preview",
    "preview_rows",
    "save_cost",
    "warnings",
]
