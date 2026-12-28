"""TikTok price and variation-set Celery tools -- sandbox, or live behind ADR-085 (ETL-B15).

ADR-085 amendment 2026-12-24 §5 replaces D13 for TikTok: Update Price (``POST
/product/202309/products/{id}/prices/update``) is a production write, and

- BEFORE the write, Juli records the price each SKU had (``run_write_values``, one row per SKU,
  field ``price:<sku id>``, the after value the price sent, the allowed audit row linked);
- a revert (``revert_of_run_id``) restores THAT recorded price through the same Update Price
  request, under a new authorization row. The body is built from the record, never from the
  payload. A live revert reads only records of a live write (a linked audit row): restoring a
  sandbox-only record onto the seller's shop is refused before the resolver
  (``revert_of_simulated_run``), exactly like the agent's "Hoàn tác" (P61-F).

The multi-pack variation set (§1, "Variations") rides the product PUT already on the list
(``product.set_variations``); the SKUs it replaces are recorded first (field ``skus``). The
amendment names no closing write for it (§4 names activity, coupon and price), so none is built.

Both kinds are product-level and go through ``tiktok_write_leg.open_write_leg``, the listing
edit's shape: pre-resolver refusals, the resolver with the tool's own name, the shop's own
guarded resources, ``write_mode`` on the outcome.
"""

from __future__ import annotations

import uuid
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from juli_backend.models.run_changes import RunWriteValue
from juli_backend.repositories._base import utc_now_naive
from juli_backend.services.execution.production_write_resolver import (
    PreconditionFailure,
    PreconditionName,
)
from juli_backend.services.execution.runner import register_async_tool
from juli_backend.services.execution.tiktok_write_leg import (
    TikTokWriteLeg,
    allowed_audit_id,
    execution_shop_id,
    open_write_leg,
    payload_product_id,
    uuid_field,
)
from juli_backend.services.execution.write_kinds import SET_VARIATIONS_TOOL, UPDATE_PRICE_TOOL

PRICE_FIELD_PREFIX = "price:"
SKUS_FIELD = "skus"
_AFTER_SOURCE_INTENDED = "intended"


def _require_product(product_id: str | None) -> str:
    """A live call without a product was refused by ``open_write_leg``; a sandbox one fails here."""
    if not product_id:
        raise ValueError("The call names no product")
    return product_id


def _sku_price(sku: dict[str, Any]) -> dict[str, Any] | None:
    """A detail SKU's current price in the Update Price shape (``amount``, ``currency``)."""
    price = sku.get("price") or {}
    amount = price.get("sale_price") or price.get("tax_exclusive_price") or price.get("amount")
    if amount is None:
        return None
    return {"amount": str(amount), "currency": price.get("currency")}


async def _recorded_prices(
    session: AsyncSession,
    *,
    shop_id: uuid.UUID,
    run_id: uuid.UUID,
    product_id: str,
    live: bool,
) -> list[dict[str, Any]]:
    """The Update Price body that restores the prices recorded for ``run_id``'s price write.

    The earliest record per SKU is the price before the run touched it. A live revert reads
    only records of a live write; a sandbox revert only sandbox records.
    """
    audit_link = (
        RunWriteValue.production_write_audit_id.is_not(None)
        if live
        else RunWriteValue.production_write_audit_id.is_(None)
    )
    rows = (
        (
            await session.execute(
                select(RunWriteValue)
                .where(
                    RunWriteValue.shop_id == shop_id,
                    RunWriteValue.workflow_run_id == run_id,
                    RunWriteValue.tool_name == UPDATE_PRICE_TOOL,
                    RunWriteValue.tiktok_product_id == product_id,
                    RunWriteValue.field.startswith(PRICE_FIELD_PREFIX),
                    audit_link,
                )
                .order_by(RunWriteValue.recorded_at, RunWriteValue.id)
            )
        )
        .scalars()
        .all()
    )
    skus: dict[str, dict[str, Any]] = {}
    for row in rows:
        sku_id = row.field.removeprefix(PRICE_FIELD_PREFIX)
        if sku_id not in skus and row.before_value:
            skus[sku_id] = {"id": sku_id, "price": row.before_value}
    return list(skus.values())


async def _record(
    session: AsyncSession,
    leg: TikTokWriteLeg,
    payload: dict[str, Any],
    *,
    tool_name: str,
    product_id: str,
    values: list[tuple[str, Any, Any]],
) -> None:
    """Persist ``(field, before, after)`` before the write (needs the run: it is the row's FK)."""
    if leg.run_id is None:
        return
    audit_id = await allowed_audit_id(session, leg)
    tool_call_id = str(
        payload.get("_execution_id")
        or (leg.capability or {}).get("authorization_id")
        or uuid.uuid4()
    )
    read_at = utc_now_naive()
    for field, before, after in values:
        session.add(
            RunWriteValue(
                shop_id=leg.shop_id,
                workflow_run_id=leg.run_id,
                tool_call_id=tool_call_id,
                tool_name=tool_name,
                tiktok_product_id=product_id,
                field=field,
                before_value=before,
                after_value=after,
                after_source=_AFTER_SOURCE_INTENDED,
                before_read_at=read_at,
                production_write_audit_id=audit_id,
            )
        )
    await session.flush()


async def update_price_handler(session: AsyncSession, payload: dict[str, Any]) -> dict:
    product_id = payload_product_id(payload)
    revert_of = uuid_field(payload, "revert_of_run_id")
    body: dict[str, Any] = dict(payload.get("price_update") or {})

    async def build_revert(live: bool) -> None:
        if revert_of is None or not product_id:
            return
        skus = await _recorded_prices(
            session,
            shop_id=execution_shop_id(payload),
            run_id=revert_of,
            product_id=product_id,
            live=live,
        )
        if not skus:
            if live:
                raise PreconditionFailure(
                    PreconditionName.REVERT_OF_SIMULATED_RUN,
                    "No live price write of this run is recorded to restore on the shop",
                )
            raise ValueError("No recorded price of this run to restore")
        body.clear()
        body["skus"] = skus

    shape_refusal = None
    if revert_of is None and not body.get("skus"):
        shape_refusal = "a price update must name its skus and prices"
    leg = await open_write_leg(
        session,
        payload,
        tool_name=UPDATE_PRICE_TOOL,
        product_id=product_id,
        target_id=None,
        shape_refusal=shape_refusal,
        before_resolve=build_revert,
    )
    product = _require_product(product_id)
    current = leg.resources.products.get_details(product)
    before = {str(s.get("id")): _sku_price(s) for s in current.get("skus") or []}
    await _record(
        session,
        leg,
        payload,
        tool_name=UPDATE_PRICE_TOOL,
        product_id=product,
        values=[
            (f"{PRICE_FIELD_PREFIX}{sku['id']}", before.get(str(sku["id"])), sku.get("price"))
            for sku in body["skus"]
        ],
    )
    leg.resources.products.update_prices(product_id=product, body=body)
    run_ref = str(leg.run_id) if leg.run_id else None
    return leg.outcome(
        {
            "tool_name": UPDATE_PRICE_TOOL,
            "product_id": product,
            "skus": body["skus"],
            "reverted_run_id": str(revert_of) if revert_of else None,
            # The closing write: the same request, with this run's recorded prices, under a
            # new authorization row (§5).
            "closing": {"tool_name": UPDATE_PRICE_TOOL, "revert_of_run_id": run_ref},
        }
    )


async def set_variations_handler(session: AsyncSession, payload: dict[str, Any]) -> dict:
    product_id = payload_product_id(payload)
    edit = payload.get("product_edit") or {}
    skus = edit.get("skus")
    leg = await open_write_leg(
        session,
        payload,
        tool_name=SET_VARIATIONS_TOOL,
        product_id=product_id,
        target_id=None,
        shape_refusal=None if skus else "a variation set must carry its skus",
    )
    product = _require_product(product_id)
    current = leg.resources.products.get_details(product)
    await _record(
        session,
        leg,
        payload,
        tool_name=SET_VARIATIONS_TOOL,
        product_id=product,
        values=[(SKUS_FIELD, current.get("skus") or [], skus)],
    )
    leg.resources.products.edit(product_id=product, body=edit)
    return leg.outcome({"tool_name": SET_VARIATIONS_TOOL, "product_id": product})


register_async_tool(UPDATE_PRICE_TOOL, update_price_handler)
register_async_tool(SET_VARIATIONS_TOOL, set_variations_handler)
