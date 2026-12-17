"""T6: the picker-driven cost row (Cài đặt + Thông số shop).

The seller picks a product from the builder's list and enters the cost of ONE unit; the pack factor
(``pack_count`` rule, name regex or bill of materials) is applied by the one cost reader
(``shopee_recommendations.unit_cost.unit_cost``): the preview is that unit x pack. The value is
stored per variation (``sku_cost`` scope ``item:variation``) or per product (``product_cost``), both
through ``write_rule`` with the version reason ``cost editor``. Nothing here is a second formula.

The seller can apply ONE unit cost to several variations of the product in a single save
(``variation_ids``): every id is validated first and the whole request is refused if any is empty
or not the product's. There is no warning on the value: the seller sees unit x pack only.

Pure functions, plus ``save_cost`` / ``clear_cost`` for the routes.
"""

from __future__ import annotations

import uuid
from collections.abc import Mapping, Sequence
from dataclasses import replace
from decimal import Decimal
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from juli_backend.services.shop_inputs.versions import (
    Actor,
    RuleChange,
    rules_changed,
    write_versions,
)
from juli_backend.services.shop_rules import rules as shop_rules
from juli_backend.services.shopee_analytics.rules_view import PRODUCT_COST, SKU_COST, ProfitRules
from juli_backend.services.shopee_profit.pack import SOURCE_UNKNOWN
from juli_backend.services.shopee_recommendations.unit_cost import scope_of, unit_cost

EDITOR_REASON = "cost editor"
PACK_REASON = "cost editor pack"
#: the editor's actor is the signed-in seller; ``set_by`` is never read from a request body
EDITOR_SET_BY = "seller"
#: the most variations one save may name
MAX_VARIATIONS = 200
SCOPE_VARIATION = "variation"
SCOPE_PRODUCT = "product"


class CostEditorError(ValueError):
    """A request the editor refuses; the message is safe to show."""


def _number(value: Any) -> Decimal:
    try:
        return Decimal(str(value))
    except ArithmeticError:
        raise CostEditorError("Giá vốn phải là một số") from None


def candidate_rules(
    rules: ProfitRules, item_id: str, variation_ids: Sequence[str] | None, unit: Decimal
) -> ProfitRules:
    """``rules`` with the cost the seller is about to save (what the engine would read)."""
    if variation_ids:
        added = {scope_of(item_id, vid): unit for vid in variation_ids}
        return replace(rules, sku_cost={**rules.sku_cost, **added})
    return replace(rules, product_cost={**rules.product_cost, item_id: unit})


def _sibling_names(rows: Sequence[Mapping[str, Any]]) -> list[str | None]:
    return [r.get("name") for r in rows]


def preview_rows(
    rules: ProfitRules,
    item_id: str,
    variation_ids: Sequence[str] | None,
    unit: Decimal,
    rows: Sequence[Mapping[str, Any]],
) -> list[dict[str, Any]]:
    """Per affected variation: the pack factor and ``unit x pack`` (``unit_cost()`` on the rules
    with the new cost). A variation-level save affects the named variations; a product-level save
    every variation (``applies`` False where a variation's own cost still wins, a bill of
    materials costs it, or the pack is unknown: D488, no suggestion and never a silent x1)."""
    cand = candidate_rules(rules, item_id, variation_ids, unit)
    chosen = None if variation_ids is None else set(variation_ids)
    siblings = _sibling_names(rows)
    out: list[dict[str, Any]] = []
    for row in rows:
        vid = str(row.get("variation_id") or "")
        if chosen is not None and vid not in chosen:
            continue
        cost = unit_cost(
            cand,
            item_id,
            vid,
            seller_sku=row.get("sku"),
            variation_name=row.get("name"),
            sibling_names=siblings,
        )
        unknown = cost.pack_source == SOURCE_UNKNOWN
        total = None if unknown else cost.cogs
        out.append(
            {
                "variation_id": vid,
                "pack_count": cost.pack_count,
                "pack_source": cost.pack_source,
                "bom": cost.bom,
                "total": None if total is None else _json(total),
                "applies": (not cost.bom)
                and not unknown
                and total is not None
                and total == unit * cost.pack_count,
                "list_price": row.get("list_price"),
            }
        )
    return out


def preview(
    rules: ProfitRules,
    item_id: str,
    variation_ids: Sequence[str] | None,
    unit: Any,
    rows: Sequence[Mapping[str, Any]],
) -> list[dict[str, Any]]:
    """The per-variation ``unit x pack`` of saving ``unit``; nothing is written."""
    ids = _check_variations(rows, variation_ids)
    amount = _checked(item_id, ids, unit)
    return preview_rows(rules, item_id, ids, amount, rows)


def unit_from_total(
    rules: ProfitRules,
    item_id: str,
    variation_id: str,
    total: Any,
    rows: Sequence[Mapping[str, Any]],
) -> Decimal:
    """D488: the unit cost stored for a row when the seller types the TOTAL of its pack ("giá cả
    combo"): ``total / pack``. Offered only where the pack is known; an unknown pack is refused."""
    row = next((r for r in rows if str(r.get("variation_id") or "") == variation_id), None)
    if row is None or not variation_id:
        raise CostEditorError("Phân loại không thuộc sản phẩm này")
    cost = unit_cost(
        rules,
        item_id,
        variation_id,
        seller_sku=row.get("sku"),
        variation_name=row.get("name"),
        sibling_names=_sibling_names(rows),
    )
    if cost.pack_source == SOURCE_UNKNOWN or cost.pack_count < 1:
        raise CostEditorError("Chưa rõ hệ số gói")
    return _number(total) / cost.pack_count


def _checked(item_id: str, variation_ids: Sequence[str] | None, unit: Any) -> Decimal:
    amount = _number(unit)
    rule_key, scopes = _scopes_for(item_id, variation_ids)
    try:
        for scope in scopes:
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
    siblings = _sibling_names(rows)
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
            rules,
            item_id,
            vid,
            seller_sku=row.get("sku"),
            variation_name=row.get("name"),
            sibling_names=siblings,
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


def _scopes_for(item_id: str, variation_ids: Sequence[str] | None) -> tuple[str, list[str]]:
    if variation_ids:
        return SKU_COST, [scope_of(item_id, vid) for vid in variation_ids]
    return PRODUCT_COST, [item_id]


def _check_variations(
    rows: Sequence[Mapping[str, Any]], variation_ids: Sequence[str] | None
) -> list[str] | None:
    """The distinct variation ids (order kept), or None for a product-level request. Refuses the
    whole request when the list is empty, too long, holds an empty id or one the product lacks."""
    if variation_ids is None:
        return None
    ids = list(dict.fromkeys(variation_ids))
    if not ids:
        raise CostEditorError("Chưa chọn phân loại nào")
    if len(ids) > MAX_VARIATIONS:
        raise CostEditorError(f"Tối đa {MAX_VARIATIONS} phân loại mỗi lần lưu")
    if "" in ids:
        # An empty id has no variation scope: it would silently write the product-level cost.
        raise CostEditorError("Phân loại không hợp lệ, hãy lưu theo cả sản phẩm")
    known = {str(r.get("variation_id") or "") for r in rows}
    if any(vid not in known for vid in ids):
        raise CostEditorError("Phân loại không thuộc sản phẩm này")
    return ids


async def save_cost(
    session: AsyncSession,
    shop_id: uuid.UUID,
    *,
    item_id: str,
    variation_ids: Sequence[str] | None,
    unit: Any,
    rows: Sequence[Mapping[str, Any]],
    rules: ProfitRules,
    user_id: uuid.UUID,
) -> dict[str, Any]:
    """Save one unit cost for the named variations (one ``sku_cost`` rule each), or for the whole
    product when ``variation_ids`` is None, as ONE change set with the reason ``cost editor``; the
    actor is the signed-in seller. Everything is validated before the first write. A value equal to
    the stored one appends no version. The caller commits."""
    ids = _check_variations(rows, variation_ids)
    amount = _checked(item_id, ids, unit)
    previews = preview_rows(rules, item_id, ids, amount, rows)
    rule_key, scopes = _scopes_for(item_id, ids)
    await write_versions(
        session,
        shop_id,
        [RuleChange(rule_key, scope, amount) for scope in scopes],
        actor=Actor(set_by=EDITOR_SET_BY, user_id=user_id),
        reason=EDITOR_REASON,
    )
    stored = await shop_rules.get_rules(session, shop_id)
    book = stored.product_cost if rule_key == PRODUCT_COST else stored.sku_cost
    saved = []
    for scope in scopes:
        value = book[scope]
        saved.append(
            {
                "rule_key": rule_key,
                "scope_ref": scope,
                "unit_cost": value.value,
                **_actor_fields(value),
            }
        )
    return {"saved": saved, "previews": previews}


async def save_pack(
    session: AsyncSession,
    shop_id: uuid.UUID,
    *,
    item_id: str,
    variation_id: str,
    pack: Any,
    rows: Sequence[Mapping[str, Any]],
    user_id: uuid.UUID,
) -> dict[str, Any]:
    """D488: the seller states the pack of a pack-unknown variation: the existing ``pack_count``
    rule (scope ``item:variation``, source ``set``). No new table. The caller commits."""
    ids = _check_variations(rows, [variation_id])
    scope = scope_of(item_id, ids[0] if ids else "")
    try:
        _, count = shop_rules.validate_rule(shop_rules.PACK_COUNT, scope, pack)
    except shop_rules.RuleValidationError as exc:
        raise CostEditorError(str(exc)) from None
    await write_versions(
        session,
        shop_id,
        [RuleChange(shop_rules.PACK_COUNT, scope, Decimal(str(count)))],
        actor=Actor(set_by=EDITOR_SET_BY, user_id=user_id),
        reason=PACK_REASON,
    )
    return {"scope_ref": scope, "pack_count": int(count)}


async def clear_cost(
    session: AsyncSession,
    shop_id: uuid.UUID,
    *,
    item_id: str,
    variation_ids: Sequence[str] | None,
    rows: Sequence[Mapping[str, Any]],
) -> int:
    """Delete the cost of the named variations (or of the product): the lines fall back to the next
    rule, else the 1/3 fallback. Validated like a save. Returns how many values existed."""
    ids = _check_variations(rows, variation_ids)
    rule_key, scopes = _scopes_for(item_id, ids)
    removed = 0
    for scope in scopes:
        if await shop_rules.delete_rule(session, shop_id, rule_key=rule_key, scope_ref=scope):
            removed += 1
    if removed:
        await rules_changed(session, shop_id, [rule_key])
    return removed


__all__ = [
    "EDITOR_REASON",
    "EDITOR_SET_BY",
    "MAX_VARIATIONS",
    "CostEditorError",
    "EditorData",
    "candidate_rules",
    "clear_cost",
    "editor_rows",
    "load_editor_data",
    "preview",
    "preview_rows",
    "save_cost",
    "save_pack",
    "unit_from_total",
]
