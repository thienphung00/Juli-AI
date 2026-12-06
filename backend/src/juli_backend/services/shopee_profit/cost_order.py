"""The one order in which a unit cost is looked up (T6b): shared by the profit engine,
``unit_cost()`` (picker, cost-editor preview) and ``ShopEconomics.unit_cost_labelled``. Pure."""

from __future__ import annotations

from collections.abc import Mapping
from decimal import Decimal

from juli_backend.services.ingest.item_ids import is_placeholder_item


def first_unit_cost(
    sku_cost: Mapping[str, Decimal],
    product_cost: Mapping[str, Decimal],
    *,
    scope: str | None,
    base: str | None,
    item: str,
    lone: Decimal | None = None,
) -> Decimal | None:
    """T6b: THE cost order, shared by the profit engine, ``unit_cost()`` (picker, cost-editor
    preview, variation margins) and ``ShopEconomics.unit_cost_labelled``: the exact scope's own
    ``sku_cost``, else the SKU text's (an alias dropped for a collision is simply absent), else the
    item's ``product_cost``, else (a line with no variation only) ``lone``, the item's one
    catalogue variation cost. ``lone`` is never taken for a ``sku:`` placeholder item (T6-J2)."""
    return next(
        (
            v
            for v in (
                sku_cost.get(scope) if scope else None,
                sku_cost.get(base) if base else None,
                product_cost.get(item),
                None if ":" in (scope or "") or is_placeholder_item(item) else lone,
            )
            if v is not None
        ),
        None,
    )


__all__ = ["first_unit_cost"]
