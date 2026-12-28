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

The before-price of EVERY target SKU is read BEFORE the resolver (``open_write_leg``'s
``before_resolve``, through read-only resources on the shop's own credential), so a price that
cannot be read (SKU absent, price unreadable, the read fails) refuses the write with nothing sent
and no authorization consumed (``before_value_unreadable``, audited): a write that cannot be
reverted does not go out. A revert refuses the same way when any SKU's recorded price is missing;
it never skips a SKU (verify F3).

The multi-pack variation set (§1, "Variations") rides the product PUT already on the list
(``product.set_variations``). The call may carry only ``skus`` (``write_kinds.
variation_edit_refusal``); the PUT is the product's CURRENT title, description, category and
images, read back, plus the SKU list, so no closed field (§8, D499) rides along. An existing SKU
keeps its current price and inventory (a price change is ``product.update_price``, recorded and
revertible); a new SKU must carry its price; every current SKU must stay in the list, and no
unknown SKU id may appear (verify F2). The SKUs it replaces are recorded first (field ``skus``).
The amendment names no closing write for it (§4 names activity, coupon and price), so none is
built.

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
from juli_backend.services.execution.production_write import listing_field_values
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
from juli_backend.services.execution.write_kinds import (
    SET_VARIATIONS_TOOL,
    UPDATE_PRICE_TOOL,
    variation_edit_refusal,
)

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
    price = sku.get("price")
    if not isinstance(price, dict):
        return None
    amount = price.get("sale_price") or price.get("tax_exclusive_price") or price.get("amount")
    if amount is None or str(amount).strip() == "":
        return None
    return {"amount": str(amount), "currency": price.get("currency")}


def _unreadable(message: str) -> PreconditionFailure:
    return PreconditionFailure(PreconditionName.BEFORE_VALUE_UNREADABLE, message)


def _shape(message: str) -> PreconditionFailure:
    return PreconditionFailure(PreconditionName.MUTATION_SHAPE_NOT_OPENED, message)


def _read_details(resources: Any, product_id: str) -> dict[str, Any]:
    """The product's current detail read; any failure of the read refuses the write."""
    products = resources.products
    try:
        current = products.get_details(product_id)
    except Exception as exc:  # any read failure: the before-value is unknown
        raise _unreadable(f"the current values of product {product_id} could not be read") from exc
    if not isinstance(current, dict):
        raise _unreadable(f"the detail read of product {product_id} returned no product")
    return current


def _current_skus(current: dict[str, Any]) -> dict[str, dict[str, Any]]:
    return {
        str(sku["id"]): sku
        for sku in current.get("skus") or []
        if isinstance(sku, dict) and sku.get("id")
    }


def _before_prices(
    resources: Any, product_id: str, skus: list[dict[str, Any]]
) -> dict[str, dict[str, Any]]:
    """The current price of EVERY target SKU, or a ``before_value_unreadable`` refusal."""
    current = _current_skus(_read_details(resources, product_id))
    prices: dict[str, dict[str, Any]] = {}
    for sku in skus:
        sku_id = str(sku.get("id") or "")
        found = current.get(sku_id)
        price = _sku_price(found) if found is not None else None
        if price is None:
            raise _unreadable(f"the current price of sku {sku_id or '?'} cannot be read")
        prices[sku_id] = price
    return prices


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
    only records of a live write; a sandbox revert only sandbox records. A SKU whose earliest
    record has no before-price refuses the revert (``before_value_unreadable``): skipping it
    would leave that SKU at the run's price while the revert reports success.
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
        if sku_id in skus:
            continue
        if not row.before_value:
            raise _unreadable(f"sku {sku_id} has no recorded price to restore")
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
    before: dict[str, dict[str, Any]] = {}

    async def read_before(live: bool, reader: Any) -> None:
        await build_revert(live)
        if live and product_id:
            before.update(_before_prices(reader, product_id, body["skus"]))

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
        before_resolve=read_before,
        read_before=True,
    )
    product = _require_product(product_id)
    if not before:  # the sandbox leg: the same strict read, on the sandbox merchant
        before.update(_before_prices(leg.resources, product, body["skus"]))
    await _record(
        session,
        leg,
        payload,
        tool_name=UPDATE_PRICE_TOOL,
        product_id=product,
        values=[
            (f"{PRICE_FIELD_PREFIX}{sku['id']}", before[str(sku["id"])], sku.get("price"))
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


def _category_id(current: dict[str, Any]) -> str | None:
    if current.get("category_id"):
        return str(current["category_id"])
    chain = [c for c in current.get("category_chains") or [] if isinstance(c, dict)]
    leaf = next((c for c in chain if c.get("is_leaf")), chain[-1] if chain else None)
    return str(leaf["id"]) if leaf and leaf.get("id") else None


def _same_price(sent: Any, current: dict[str, Any]) -> bool:
    price = _sku_price({"price": sent})
    if price is None or price["amount"] != current["amount"]:
        return False
    return price["currency"] in (None, current["currency"])


def _variation_skus(
    skus: list[dict[str, Any]], current: dict[str, dict[str, Any]]
) -> list[dict[str, Any]]:
    """The SKU list to send: existing SKUs keep their current price and inventory."""
    sent_ids = [str(sku["id"]) for sku in skus if sku.get("id")]
    unknown = sorted(set(sent_ids) - set(current))
    if unknown:
        raise _shape(f"the product has no sku {unknown}")
    dropped = sorted(set(current) - set(sent_ids))
    if dropped:
        raise _shape(f"a variation set keeps every current sku; it drops {dropped}")
    out: list[dict[str, Any]] = []
    for sku in skus:
        if not sku.get("id"):
            if _sku_price(sku) is None:
                raise _shape("a new sku must carry its price")
            out.append(dict(sku))
            continue
        sku_id = str(sku["id"])
        existing = current[sku_id]
        price = _sku_price(existing)
        if price is None:
            raise _unreadable(f"the current price of sku {sku_id} cannot be read")
        if "price" in sku and not _same_price(sku["price"], price):
            raise _shape(f"sku {sku_id}: a price change is product.update_price, not a variation")
        if "inventory" in sku and sku["inventory"] != existing.get("inventory"):
            raise _shape(f"sku {sku_id}: a variation set does not change inventory")
        kept: dict[str, Any] = {"id": sku_id, "price": price}
        attributes = sku.get("sales_attributes", existing.get("sales_attributes"))
        if attributes is not None:
            kept["sales_attributes"] = attributes
        if existing.get("inventory") is not None:
            kept["inventory"] = existing["inventory"]
        out.append(kept)
    return out


def _variation_put(
    resources: Any, product_id: str, skus: list[dict[str, Any]]
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    """The PUT body (the current listing, read back, plus the SKU list) and the SKUs it replaces."""
    current = _read_details(resources, product_id)
    current_skus = _current_skus(current)
    body: dict[str, Any] = {}
    for field in ("title", "description"):
        if current.get(field) is not None:
            body[field] = current[field]
    category_id = _category_id(current)
    if category_id:
        body["category_id"] = category_id
    images = listing_field_values(current)["main_images"]
    if images:
        body["main_images"] = [{"uri": uri} for uri in images]
    body["skus"] = _variation_skus(skus, current_skus)
    return body, list(current_skus.values())


async def set_variations_handler(session: AsyncSession, payload: dict[str, Any]) -> dict:
    product_id = payload_product_id(payload)
    edit = payload.get("product_edit")
    shape_refusal = variation_edit_refusal(edit)
    built: list[tuple[dict[str, Any], list[dict[str, Any]]]] = []

    async def read_before(live: bool, reader: Any) -> None:
        if live and product_id and edit:
            built.append(_variation_put(reader, product_id, list(edit["skus"])))

    leg = await open_write_leg(
        session,
        payload,
        tool_name=SET_VARIATIONS_TOOL,
        product_id=product_id,
        target_id=None,
        shape_refusal=shape_refusal,
        before_resolve=read_before,
        read_before=True,
    )
    product = _require_product(product_id)
    if not built:  # the sandbox leg: the same build, on the sandbox merchant
        built.append(_variation_put(leg.resources, product, list((edit or {})["skus"])))
    put, replaced = built[0]
    await _record(
        session,
        leg,
        payload,
        tool_name=SET_VARIATIONS_TOOL,
        product_id=product,
        values=[(SKUS_FIELD, replaced, put["skus"])],
    )
    leg.resources.products.edit(product_id=product, body=put)
    return leg.outcome({"tool_name": SET_VARIATIONS_TOOL, "product_id": product})


register_async_tool(UPDATE_PRICE_TOOL, update_price_handler)
register_async_tool(SET_VARIATIONS_TOOL, set_variations_handler)
