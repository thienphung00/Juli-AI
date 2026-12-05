"""Item ids the ingest invents, never a product the seller can act on.

An order line whose seller SKU matched no listing is stored under a placeholder id
(``UNRESOLVED_PREFIX`` + the SKU label, ``writers``). It counts in the shop's totals, but no card,
option, builder pick or Chat suggestion may ever be made on it: there is no listing to change.
"""

from __future__ import annotations

from typing import Any

#: ``item_id`` of an order line whose SKU the catalogue does not know yet.
UNRESOLVED_PREFIX = "sku:"


#: T8-9: the ONE item id of a line whose SKU the catalogue does not know (never the raw SKU label,
#: which stays in the line's ``sku`` / ``variation_sku`` columns). ``sku:unknown`` (no SKU at all)
#: and ``sku:unresolved_item`` (the Connector could not name the line) stay as the read-days holes.
UNMAPPED_ITEM = f"{UNRESOLVED_PREFIX}unmapped"


def is_placeholder_item(item_id: Any) -> bool:
    """True for an ingest placeholder (``sku:…``), never for a real listing id."""
    return isinstance(item_id, str) and item_id.startswith(UNRESOLVED_PREFIX)


__all__ = ["UNMAPPED_ITEM", "UNRESOLVED_PREFIX", "is_placeholder_item"]
