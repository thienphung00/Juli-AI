"""TikTok promotion activity and coupon Celery tools -- sandbox, or live behind ADR-085.

P2-B7 (#380) registered the three activity tools (workflows 7a / 7b / 7c) on the sandbox. ETL-B15
(ADR-085 amendment 2026-12-24 §1-§4, D626) opens them, and the shop-level shipping discount and
coupon tools, as production writes: every call goes through ``tiktok_write_leg.open_write_leg``
(the listing edit's shape: pre-resolver refusals, the resolver with the tool's own name as the
mutation kind, the shop's own guarded resources). Before B15 the production branch of these tools
consumed the authorization and wrote nothing, with a payload-chosen mutation kind; that branch is
gone.

Kinds and targets (an authorization row matches the tool name and the target):

- product-level (the row names the product): ``promotion.create_activity`` (target ``new``;
  DIRECT_DISCOUNT / FIXED_PRICE / FLASHSALE / BUY_MORE_SAVE_MORE), ``promotion.update_activity``
  and ``promotion.delete_activity`` (target = activity id; the delete is the Deactivate request);
- shop-level (no product): ``promotion.{create,update,deactivate}_shipping_discount``
  (SHIPPING_DISCOUNT) and ``promotion.{create,update,deactivate}_coupon`` (202611; REGULAR /
  FOLLOWER / CHAT display, MIN_SPEND threshold).

The activity body is read by ONE function (``write_kinds.activity_body``) for both the shape check
and the request the chain sends, and a call carrying more than one body key is refused before the
resolver (verify finding F1).

Every opening write names its closing write in its outcome (``closing``: the deactivate tool and
the target it must be authorized for); the closing write needs its own authorization row (§4).
A live deactivate skips the sandbox chain's Get Activity read: that read is not on the production
write allowlist, and the amendment opens only the §1 requests.
"""

from __future__ import annotations

from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from juli_backend.services.execution.promotion_leakage import (
    run_create_activity_chain,
    run_delete_activity_chain,
    run_update_activity_chain,
)
from juli_backend.services.execution.runner import register_async_tool
from juli_backend.services.execution.tiktok_write_leg import (
    listed_product_ids,
    open_write_leg,
    payload_product_id,
)
from juli_backend.services.execution.write_kinds import (
    CREATE_ACTIVITY_TOOL,
    CREATE_COUPON_TOOL,
    CREATE_SHIPPING_DISCOUNT_TOOL,
    DEACTIVATE_COUPON_TOOL,
    DEACTIVATE_SHIPPING_DISCOUNT_TOOL,
    DELETE_ACTIVITY_TOOL,
    TARGET_NEW,
    UPDATE_ACTIVITY_TOOL,
    UPDATE_COUPON_TOOL,
    UPDATE_SHIPPING_DISCOUNT_TOOL,
    activity_body,
    activity_refusal,
    coupon_refusal,
    product_lines_refusal,
)


def _activity_call_refusal(kind: str, payload: dict[str, Any]) -> str | None:
    """A product-level activity call: its product lines (each an object with a TikTok id),
    then its activity body (one body key, an opened type)."""
    return product_lines_refusal(payload) or activity_refusal(kind, payload)


def _closing(tool_name: str, target_id: str) -> dict[str, str]:
    return {"tool_name": tool_name, "target_id": target_id}


# --- product-level activities ---------------------------------------------------------------


async def create_activity_handler(session: AsyncSession, payload: dict[str, Any]) -> dict:
    leg = await open_write_leg(
        session,
        payload,
        tool_name=CREATE_ACTIVITY_TOOL,
        product_id=payload_product_id(payload),
        target_id=TARGET_NEW,
        shape_refusal=_activity_call_refusal(CREATE_ACTIVITY_TOOL, payload),
        touched_products=listed_product_ids(payload),
    )
    result = run_create_activity_chain(leg.resources, payload)
    return leg.outcome(
        {**result, "closing": _closing(DELETE_ACTIVITY_TOOL, str(result["activity_id"]))}
    )


async def update_activity_handler(session: AsyncSession, payload: dict[str, Any]) -> dict:
    leg = await open_write_leg(
        session,
        payload,
        tool_name=UPDATE_ACTIVITY_TOOL,
        product_id=payload_product_id(payload),
        target_id=str(payload["activity_id"]),
        shape_refusal=_activity_call_refusal(UPDATE_ACTIVITY_TOOL, payload),
        touched_products=listed_product_ids(payload),
    )
    return leg.outcome(run_update_activity_chain(leg.resources, payload))


async def delete_activity_handler(session: AsyncSession, payload: dict[str, Any]) -> dict:
    leg = await open_write_leg(
        session,
        payload,
        tool_name=DELETE_ACTIVITY_TOOL,
        product_id=payload_product_id(payload),
        target_id=str(payload["activity_id"]),
    )
    chain_payload = {**payload, "verify_exists": False} if leg.is_live else payload
    return leg.outcome(run_delete_activity_chain(leg.resources, chain_payload))


# --- shop-level: shipping discount ----------------------------------------------------------


async def create_shipping_discount_handler(session: AsyncSession, payload: dict[str, Any]) -> dict:
    leg = await open_write_leg(
        session,
        payload,
        tool_name=CREATE_SHIPPING_DISCOUNT_TOOL,
        product_id=None,
        target_id=TARGET_NEW,
        shape_refusal=activity_refusal(CREATE_SHIPPING_DISCOUNT_TOOL, payload),
    )
    activity = activity_body(payload)
    created = leg.resources.promotion.create_activity(body=activity)
    activity_id = str(created.get("activity_id") or "")
    if not activity_id:
        raise ValueError("create_shipping_discount response missing activity_id")
    return leg.outcome(
        {
            "tool_name": CREATE_SHIPPING_DISCOUNT_TOOL,
            "activity_id": activity_id,
            "closing": _closing(DEACTIVATE_SHIPPING_DISCOUNT_TOOL, activity_id),
        }
    )


async def update_shipping_discount_handler(session: AsyncSession, payload: dict[str, Any]) -> dict:
    activity_id = str(payload["activity_id"])
    leg = await open_write_leg(
        session,
        payload,
        tool_name=UPDATE_SHIPPING_DISCOUNT_TOOL,
        product_id=None,
        target_id=activity_id,
        shape_refusal=activity_refusal(UPDATE_SHIPPING_DISCOUNT_TOOL, payload),
    )
    activity = activity_body(payload)
    leg.resources.promotion.update_activity(activity_id=activity_id, body=activity or {})
    return leg.outcome({"tool_name": UPDATE_SHIPPING_DISCOUNT_TOOL, "activity_id": activity_id})


async def deactivate_shipping_discount_handler(
    session: AsyncSession, payload: dict[str, Any]
) -> dict:
    activity_id = str(payload["activity_id"])
    leg = await open_write_leg(
        session,
        payload,
        tool_name=DEACTIVATE_SHIPPING_DISCOUNT_TOOL,
        product_id=None,
        target_id=activity_id,
    )
    done = leg.resources.promotion.deactivate(activity_id=activity_id)
    return leg.outcome(
        {
            "tool_name": DEACTIVATE_SHIPPING_DISCOUNT_TOOL,
            "activity_id": activity_id,
            "status": done.get("status"),
        }
    )


# --- shop-level: coupons (202611) -----------------------------------------------------------


async def create_coupon_handler(session: AsyncSession, payload: dict[str, Any]) -> dict:
    coupon = payload.get("coupon")
    leg = await open_write_leg(
        session,
        payload,
        tool_name=CREATE_COUPON_TOOL,
        product_id=None,
        target_id=TARGET_NEW,
        shape_refusal=coupon_refusal(CREATE_COUPON_TOOL, coupon),
    )
    created = leg.resources.promotion.create_coupon(
        body=coupon, idempotency_key=payload.get("idempotency_key")
    )
    coupon_id = str(created.get("coupon_id") or "")
    if not coupon_id:
        raise ValueError("create_coupon response missing coupon_id")
    return leg.outcome(
        {
            "tool_name": CREATE_COUPON_TOOL,
            "coupon_id": coupon_id,
            "closing": _closing(DEACTIVATE_COUPON_TOOL, coupon_id),
        }
    )


async def update_coupon_handler(session: AsyncSession, payload: dict[str, Any]) -> dict:
    coupon_id = str(payload["coupon_id"])
    coupon = payload.get("coupon")
    leg = await open_write_leg(
        session,
        payload,
        tool_name=UPDATE_COUPON_TOOL,
        product_id=None,
        target_id=coupon_id,
        shape_refusal=coupon_refusal(UPDATE_COUPON_TOOL, coupon),
    )
    leg.resources.promotion.update_coupon(coupon_id=coupon_id, body=coupon or {})
    return leg.outcome({"tool_name": UPDATE_COUPON_TOOL, "coupon_id": coupon_id})


async def deactivate_coupon_handler(session: AsyncSession, payload: dict[str, Any]) -> dict:
    coupon_id = str(payload["coupon_id"])
    leg = await open_write_leg(
        session,
        payload,
        tool_name=DEACTIVATE_COUPON_TOOL,
        product_id=None,
        target_id=coupon_id,
    )
    leg.resources.promotion.deactivate_coupon(
        coupon_id=coupon_id, idempotency_key=payload.get("idempotency_key")
    )
    return leg.outcome({"tool_name": DEACTIVATE_COUPON_TOOL, "coupon_id": coupon_id})


register_async_tool(CREATE_ACTIVITY_TOOL, create_activity_handler)
register_async_tool(UPDATE_ACTIVITY_TOOL, update_activity_handler)
register_async_tool(DELETE_ACTIVITY_TOOL, delete_activity_handler)
register_async_tool(CREATE_SHIPPING_DISCOUNT_TOOL, create_shipping_discount_handler)
register_async_tool(UPDATE_SHIPPING_DISCOUNT_TOOL, update_shipping_discount_handler)
register_async_tool(DEACTIVATE_SHIPPING_DISCOUNT_TOOL, deactivate_shipping_discount_handler)
register_async_tool(CREATE_COUPON_TOOL, create_coupon_handler)
register_async_tool(UPDATE_COUPON_TOOL, update_coupon_handler)
register_async_tool(DEACTIVATE_COUPON_TOOL, deactivate_coupon_handler)
