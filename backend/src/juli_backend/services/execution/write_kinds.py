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

__all__ = [
    "B15_KINDS",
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
    "activity_type_refusal",
    "coupon_refusal",
]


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
