"""Workflow key → Celery tool name routing — mirrors webhook_catalog lookup shape (#305).

ETL-B15 adds the TikTok strategy → write-kind map (:data:`TIKTOK_STRATEGY_WRITES`): each
strategy engine v3 marks W* for TikTok (``platform-matrix-v3.md`` §3, ADR-085 amendment
2026-12-24 §1) names the tool that executes it and the tool of its closing write. The
strategy keys are the Connector kinds of the same rows (``product_discount``, ``flash_sale``,
``combo``, ``voucher``, ``price``, ``variation_set`` ...), split where one Connector kind is
two TikTok writes (``price_down`` / ``price_up``; ``discount_shrink`` / ``voucher_shrink``).
Strategies that stay recommend-only (§8) are listed so a caller can tell "never a write" from
"unknown"; they have no tool.
"""

from __future__ import annotations

from dataclasses import dataclass

from juli_backend.services.execution.write_kinds import (
    CREATE_ACTIVITY_TOOL,
    CREATE_COUPON_TOOL,
    CREATE_SHIPPING_DISCOUNT_TOOL,
    DEACTIVATE_COUPON_TOOL,
    DEACTIVATE_SHIPPING_DISCOUNT_TOOL,
    DELETE_ACTIVITY_TOOL,
    SET_VARIATIONS_TOOL,
    UPDATE_ACTIVITY_TOOL,
    UPDATE_COUPON_TOOL,
    UPDATE_PRICE_TOOL,
)


@dataclass(frozen=True, slots=True)
class ToolRouteEntry:
    workflow_key: str
    tool_name: str


WORKFLOW_TOOL_CATALOG: dict[str, ToolRouteEntry] = {
    "create_hero_product_1": ToolRouteEntry("create_hero_product_1", "listing.create_hero_product"),
    "optimize_product_2": ToolRouteEntry("optimize_product_2", "listing.optimize_product"),
    "replenish_inventory_3": ToolRouteEntry("replenish_inventory_3", "inventory.replenish"),
    "clear_excess_4": ToolRouteEntry("clear_excess_4", "inventory.clear_excess"),
    "process_order_5": ToolRouteEntry("process_order_5", "fulfillment.process_order"),
    "create_activity_7a": ToolRouteEntry("create_activity_7a", "promotion.create_activity"),
    "update_activity_7c": ToolRouteEntry("update_activity_7c", "promotion.update_activity"),
    "delete_activity_7b": ToolRouteEntry("delete_activity_7b", "promotion.delete_activity"),
    "prevent_cancellation_8a": ToolRouteEntry(
        "prevent_cancellation_8a", "returns.prevent_cancellation"
    ),
    "prevent_return_8b": ToolRouteEntry("prevent_return_8b", "returns.prevent_return"),
    "prevent_refund_8c": ToolRouteEntry("prevent_refund_8c", "returns.prevent_refund"),
}


def resolve_tool_name(workflow_key: str) -> str | None:
    """Resolve an approved Action Card workflow_key to a registered tool name."""
    entry = WORKFLOW_TOOL_CATALOG.get(workflow_key)
    return entry.tool_name if entry is not None else None


def resolve_tool_name_for_workflow(workflow_key: str) -> str:
    """Resolve workflow_key to tool_name or raise ValueError when unknown."""
    tool_name = resolve_tool_name(workflow_key)
    if tool_name is None:
        raise ValueError(f"Unknown workflow_key: {workflow_key}")
    return tool_name


@dataclass(frozen=True, slots=True)
class StrategyWrite:
    """The TikTok write one strategy executes, and the write that closes it (if any)."""

    tool_name: str
    closing_tool_name: str | None = None
    #: The activity / coupon shape the strategy fills in (documentation for the card builder;
    #: the executor checks the shape itself, ``write_kinds``).
    shape: str = ""


TIKTOK_STRATEGY_WRITES: dict[str, StrategyWrite] = {
    "product_discount": StrategyWrite(
        CREATE_ACTIVITY_TOOL, DELETE_ACTIVITY_TOOL, "DIRECT_DISCOUNT or FIXED_PRICE"
    ),
    "discount_shrink": StrategyWrite(UPDATE_ACTIVITY_TOOL, shape="activity products"),
    "discount_end": StrategyWrite(DELETE_ACTIVITY_TOOL),
    "flash_sale": StrategyWrite(CREATE_ACTIVITY_TOOL, DELETE_ACTIVITY_TOOL, "FLASHSALE"),
    "combo": StrategyWrite(CREATE_ACTIVITY_TOOL, DELETE_ACTIVITY_TOOL, "BUY_MORE_SAVE_MORE"),
    "combo_end": StrategyWrite(DELETE_ACTIVITY_TOOL),
    "shipping_discount": StrategyWrite(
        CREATE_SHIPPING_DISCOUNT_TOOL, DEACTIVATE_SHIPPING_DISCOUNT_TOOL, "SHIPPING_DISCOUNT"
    ),
    "voucher": StrategyWrite(CREATE_COUPON_TOOL, DEACTIVATE_COUPON_TOOL, "REGULAR, MIN_SPEND"),
    "min_spend_voucher": StrategyWrite(
        CREATE_COUPON_TOOL, DEACTIVATE_COUPON_TOOL, "REGULAR, MIN_SPEND"
    ),
    "follower_voucher": StrategyWrite(
        CREATE_COUPON_TOOL, DEACTIVATE_COUPON_TOOL, "FOLLOWER, MIN_SPEND"
    ),
    "voucher_shrink": StrategyWrite(UPDATE_COUPON_TOOL),
    "voucher_end": StrategyWrite(DEACTIVATE_COUPON_TOOL),
    "price_down": StrategyWrite(UPDATE_PRICE_TOOL, UPDATE_PRICE_TOOL, "revert = recorded price"),
    "price_up": StrategyWrite(UPDATE_PRICE_TOOL, UPDATE_PRICE_TOOL, "revert = recorded price"),
    # ADR-085 amendment §4 names no closing write for a variation set.
    "variation_set": StrategyWrite(SET_VARIATIONS_TOOL),
}

#: Recommend-only on TikTok (ADR-085 amendment §8): affiliate (D513), gift with purchase and
#: add-on deal (no promotion type), cover image / cover video / description (D499).
TIKTOK_RECOMMEND_ONLY_STRATEGIES: frozenset[str] = frozenset(
    {"affiliate_commission", "gift", "add_on", "cover_image", "cover_video", "description"}
)


def resolve_tiktok_strategy_write(strategy: str) -> StrategyWrite | None:
    """The write a TikTok strategy executes, or ``None`` (recommend-only or unknown)."""
    if strategy in TIKTOK_RECOMMEND_ONLY_STRATEGIES:
        return None
    return TIKTOK_STRATEGY_WRITES.get(strategy)
