"""The ETL-B15 TikTok production-write kinds and the request shapes each may carry.

ADR-085 amendment 2026-12-24 (W5, ETL-B15; accepted D626). Each request family is a mutation
kind of its own, named by the tool that executes it -- the authorization row is matched on that
name, never on a value from the payload. This module is the one vocabulary the handlers
(``promotion_handlers.py``, ``price_handlers.py``), the resolver's default-on rule and the card
routing (``tool_routing.TIKTOK_STRATEGY_WRITES``) read.

What the amendment opens (§1) and keeps closed (§1, §8) is checked here as data, BEFORE the
resolver, so a shape that is never opened spends no authorization:

- activity types: DIRECT_DISCOUNT / FIXED_PRICE / FLASHSALE / BUY_MORE_SAVE_MORE on the
  product-level activity kinds, SHIPPING_DISCOUNT only on the shop-level shipping kinds; gift
  with purchase and add-on deal have no promotion type and no kind;
- coupon display types REGULAR / FOLLOWER / CHAT, threshold MIN_SPEND; REVIEW,
  CREATOR_EXCLUSIVE, LIVE and PROMO_CODE stay closed.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from juli_backend.models.plans_execution import SHOP_LEVEL_MUTATION_KINDS, TARGET_NEW

CREATE_ACTIVITY_TOOL = "promotion.create_activity"
UPDATE_ACTIVITY_TOOL = "promotion.update_activity"
#: The deactivate of a product-level activity; the name predates B15 (workflow 7b).
DELETE_ACTIVITY_TOOL = "promotion.delete_activity"
CREATE_SHIPPING_DISCOUNT_TOOL = "promotion.create_shipping_discount"
UPDATE_SHIPPING_DISCOUNT_TOOL = "promotion.update_shipping_discount"
DEACTIVATE_SHIPPING_DISCOUNT_TOOL = "promotion.deactivate_shipping_discount"
CREATE_COUPON_TOOL = "promotion.create_coupon"
UPDATE_COUPON_TOOL = "promotion.update_coupon"
DEACTIVATE_COUPON_TOOL = "promotion.deactivate_coupon"
UPDATE_PRICE_TOOL = "product.update_price"
SET_VARIATIONS_TOOL = "product.set_variations"

PRODUCT_LEVEL_KINDS: frozenset[str] = frozenset(
    {
        CREATE_ACTIVITY_TOOL,
        UPDATE_ACTIVITY_TOOL,
        DELETE_ACTIVITY_TOOL,
        UPDATE_PRICE_TOOL,
        SET_VARIATIONS_TOOL,
    }
)
SHOP_LEVEL_KINDS: frozenset[str] = frozenset(SHOP_LEVEL_MUTATION_KINDS)
#: Every B15 kind. For these the per-shop write enable is ON by default (D626).
B15_KINDS: frozenset[str] = PRODUCT_LEVEL_KINDS | SHOP_LEVEL_KINDS

PRODUCT_ACTIVITY_TYPES: frozenset[str] = frozenset(
    {"DIRECT_DISCOUNT", "FIXED_PRICE", "FLASHSALE", "BUY_MORE_SAVE_MORE"}
)
SHIPPING_ACTIVITY_TYPE = "SHIPPING_DISCOUNT"
OPEN_COUPON_DISPLAY_TYPES: frozenset[str] = frozenset({"REGULAR", "FOLLOWER", "CHAT"})
OPEN_COUPON_THRESHOLD = "MIN_SPEND"

#: Kinds the amendment opens but that are NOT yet released for a seller's own shop: the resolver
#: is never reached for them on a live shop (``kind_not_released``, audited, nothing consumed);
#: the sandbox path performs them. ``product.set_variations`` stays here until A5's sandbox
#: variation set and read-back diff show only the SKU change (orchestrator ruling A(5),
#: 2026-12-28). Removing a kind from this set is the release, and needs that evidence.
KINDS_NOT_RELEASED_FOR_PRODUCTION: frozenset[str] = frozenset({SET_VARIATIONS_TOOL})


def tiktok_id_refusal(name: str, value: Any) -> str | None:
    """Why ``value`` is not a TikTok id that may go into a write path: ASCII digits only.

    Stricter than ``constants._numeric_id`` (which strips and accepts any Unicode digit): an id
    is refused, never normalised, so the id checked is the id sent (B15 re-verify F6).
    """
    text = value if isinstance(value, str) else None
    if text is None or not (text.isascii() and text.isdigit()):
        return f"{name} must be a TikTok id (ASCII digits only)"
    return None


def product_lines_refusal(payload: Mapping[str, Any]) -> str | None:
    """Why an activity's ``products`` lines are not all checkable: each must be an object with
    an ``id`` that is a TikTok id (a line under another key would escape the product check)."""
    for line in payload.get("products") or []:
        if not isinstance(line, Mapping) or not line.get("id"):
            return "every activity product line must be an object with an id"
        refusal = tiktok_id_refusal("a product line id", line["id"])
        if refusal is not None:
            return refusal
    return None


def price_update_refusal(update: Mapping[str, Any] | None) -> str | None:
    """Why a ``price_update`` cannot be sent: it must name its skus, each by a TikTok id."""
    skus = (update or {}).get("skus")
    if not skus:
        return "a price update must name its skus and prices"
    for sku in skus:
        if not isinstance(sku, Mapping):
            return "every sku must be an object"
        refusal = tiktok_id_refusal("a sku id", sku.get("id"))
        if refusal is not None:
            return refusal
    return None


#: The SKU fields of Partial Edit Product (``POST /product/202509/products/{id}/partial_edit``),
#: from the bundled OAS. Editing ``skus`` replaces each SKU object whole (an omitted nested
#: property is blanked), so an existing SKU is sent with every one of these the read returns.
PARTIAL_EDIT_SKU_FIELDS: frozenset[str] = frozenset(
    {
        "external_list_prices",
        "external_sku_id",
        "external_urls",
        "extra_identifier_codes",
        "fees",
        "id",
        "identifier_code",
        "inventory",
        "list_price",
        "pre_sale",
        "price",
        "sales_attributes",
        "seller_sku",
        "sku_unit_count",
    }
)
#: SKU fields Get Product (202309) returns that Partial Edit does not accept, and that may be
#: left out: the SKU's status (read-only). Any OTHER field the read returns and the builder
#: does not carry refuses the write (``variation_field_not_carried``), never dropped silently.
READ_ONLY_SKU_FIELDS: frozenset[str] = frozenset({"status_info"})
#: Read fields Partial Edit cannot send back and that describe the SKU itself: a bundle
#: (``combined_skus``) or a GPR-synced SKU (``global_listing_policy``). Left out only when
#: absent or empty; a non-empty one refuses the write (``bundle_not_released``, R2-1) until
#: A5's sandbox diff shows it unchanged, on the sandbox path too.
SYNC_SKU_FIELDS: frozenset[str] = frozenset({"combined_skus", "global_listing_policy"})


__all__ = [
    "ACTIVITY_BODY_KEYS",
    "B15_KINDS",
    "KINDS_NOT_RELEASED_FOR_PRODUCTION",
    "PARTIAL_EDIT_SKU_FIELDS",
    "READ_ONLY_SKU_FIELDS",
    "SYNC_SKU_FIELDS",
    "CREATE_ACTIVITY_TOOL",
    "CREATE_COUPON_TOOL",
    "CREATE_SHIPPING_DISCOUNT_TOOL",
    "DEACTIVATE_COUPON_TOOL",
    "DEACTIVATE_SHIPPING_DISCOUNT_TOOL",
    "DELETE_ACTIVITY_TOOL",
    "OPEN_COUPON_DISPLAY_TYPES",
    "PRODUCT_ACTIVITY_TYPES",
    "PRODUCT_LEVEL_KINDS",
    "SET_VARIATIONS_TOOL",
    "SHIPPING_ACTIVITY_TYPE",
    "SHOP_LEVEL_KINDS",
    "TARGET_NEW",
    "UPDATE_ACTIVITY_TOOL",
    "UPDATE_COUPON_TOOL",
    "UPDATE_PRICE_TOOL",
    "UPDATE_SHIPPING_DISCOUNT_TOOL",
    "VARIATION_EDIT_KEYS",
    "VARIATION_SKU_KEYS",
    "activity_body",
    "activity_body_refusal",
    "activity_refusal",
    "activity_type_refusal",
    "coupon_refusal",
    "price_update_refusal",
    "product_lines_refusal",
    "tiktok_id_refusal",
    "variation_edit_refusal",
]


#: The payload keys an activity body may travel under (older callers used each of them). A call
#: carries at most one: the body the shape check reads must be the body the chain sends (F1).
ACTIVITY_BODY_KEYS: tuple[str, ...] = ("activity", "activity_body", "update_body")


def activity_body_refusal(payload: Mapping[str, Any]) -> str | None:
    """Why the call's activity body is ambiguous (more than one body key), or ``None``."""
    present = [key for key in ACTIVITY_BODY_KEYS if payload.get(key)]
    if len(present) > 1:
        return f"the call carries more than one activity body ({', '.join(present)})"
    return None


def activity_body(payload: Mapping[str, Any]) -> dict[str, Any] | None:
    """THE activity body of a call: the one function both the shape check and the chain read.

    Raises ``ValueError`` on an ambiguous payload; the handlers refuse that shape before the
    resolver (``activity_body_refusal``), so a chain never meets one.
    """
    refusal = activity_body_refusal(payload)
    if refusal is not None:
        raise ValueError(refusal)
    for key in ACTIVITY_BODY_KEYS:
        if payload.get(key):
            return dict(payload[key])
    return None


def activity_refusal(kind: str, payload: Mapping[str, Any]) -> str | None:
    """Why the call's activity is not opened for ``kind``: an ambiguous body, then its type."""
    return activity_body_refusal(payload) or activity_type_refusal(kind, activity_body(payload))


#: The only edit a variation set may carry (§1 "Variations"): the SKU list. Title, description,
#: images, video, category, brand, attributes and every other listing field stay closed (§8,
#: D499); they ride along only as the product's current values, read back, never from the call.
VARIATION_EDIT_KEYS: frozenset[str] = frozenset({"skus"})
#: The SKU keys a variation set may send. Every SKU is an EXISTING one (``id``; the set of ids
#: must equal the read's: no SKU is added or deleted). Only ``sales_attributes`` may change;
#: ``price``, ``inventory`` and ``seller_sku`` may be named only with their current value (a
#: price change is ``product.update_price``, recorded, revertible).
VARIATION_SKU_KEYS: frozenset[str] = frozenset(
    {"id", "sales_attributes", "price", "inventory", "seller_sku"}
)


def variation_edit_refusal(edit: Mapping[str, Any] | None) -> str | None:
    """Why a ``product_edit`` is not a variation set (static shape), or ``None`` when it is."""
    if not isinstance(edit, Mapping) or not edit.get("skus"):
        return "a variation set must carry its skus"
    extra = sorted(set(edit) - VARIATION_EDIT_KEYS)
    if extra:
        return f"a variation set changes only skus, not {extra}"
    for sku in edit["skus"]:
        if not isinstance(sku, Mapping):
            return "every sku must be an object"
        sku_extra = sorted(set(sku) - VARIATION_SKU_KEYS)
        if sku_extra:
            return f"a variation sku carries only {sorted(VARIATION_SKU_KEYS)}, not {sku_extra}"
        if "id" in sku:
            refusal = tiktok_id_refusal("a sku id", sku["id"])
            if refusal is not None:
                return refusal
    return None


def activity_type_refusal(kind: str, activity: Mapping[str, Any] | None) -> str | None:
    """Why ``activity``'s type is not opened for ``kind``, or ``None`` when it is.

    A create must name its type; an update may leave it out (it keeps the activity's own).
    """
    activity_type = (activity or {}).get("activity_type")
    shop_level = kind in SHOP_LEVEL_KINDS
    if activity_type is None:
        if kind in (CREATE_ACTIVITY_TOOL, CREATE_SHIPPING_DISCOUNT_TOOL):
            return "a create must name its activity_type"
        return None
    opened = {SHIPPING_ACTIVITY_TYPE} if shop_level else PRODUCT_ACTIVITY_TYPES
    if str(activity_type) not in opened:
        return f"activity_type {activity_type} is not opened for {kind}"
    return None


def coupon_refusal(kind: str, coupon: Mapping[str, Any] | None) -> str | None:
    """Why ``coupon`` is not opened (display type, threshold), or ``None`` when it is."""
    body = coupon or {}
    display_type = body.get("display_type")
    if display_type is None and kind == CREATE_COUPON_TOOL:
        return "a coupon create must name its display_type"
    if display_type is not None and str(display_type) not in OPEN_COUPON_DISPLAY_TYPES:
        return f"coupon display_type {display_type} is not opened"
    threshold = body.get("threshold")
    if threshold is None and kind == CREATE_COUPON_TOOL:
        return "a coupon create must carry a MIN_SPEND threshold"
    if threshold is not None:
        threshold_type = threshold.get("type") if isinstance(threshold, Mapping) else None
        if threshold_type != OPEN_COUPON_THRESHOLD:
            return f"coupon threshold {threshold_type} is not opened"
    return None
