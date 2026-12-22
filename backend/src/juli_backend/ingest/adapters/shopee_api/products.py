"""``product.get_item_base_info`` + ``get_model_list`` -> the gateway's ``item_catalog`` rows
(spec v3 §6.5 row 3: names, SKU, status of each item and model, in ``platform_items``).

The Connector's catalogue row for the same item: ``item_id``, the item's name and parent SKU and
its status code; one row per model (``variation_id`` = model id) with the model's name and SKU.
Seller Centre's product list states a normal item as ``1`` (stored as "Đang hoạt động",
``gateway.item_status_label``); Shopee's ``NORMAL`` is posted as that same code. Any other
status has no Seller Centre code known for sure, so it is not posted (the stored one stays).

Prices and stock (``item_snapshot``) are not posted here: Q205 (a partial source would insert a
snapshot on every alternation with the Connector's read).
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from typing import Any

from juli_backend.ingest.adapters.shopee_api.fields import id_text, put, records, text

#: Seller Centre's product-list code of a normal (live) item (``gateway._ITEM_STATUS_LABELS``)
SELLER_CENTRE_NORMAL = "1"
NORMAL = "NORMAL"


def map_catalog(
    items: Iterable[Mapping[str, Any]], models: Mapping[str, list[Mapping[str, Any]]]
) -> list[dict[str, Any]]:
    """``items``: the ``item_list`` objects; ``models``: item id -> its ``model`` objects."""
    rows: list[dict[str, Any]] = []
    seen: set[tuple[str, str]] = set()
    for item in items:
        item_id = id_text(item.get("item_id"))
        if item_id is None or (item_id, "") in seen:
            continue
        seen.add((item_id, ""))
        row: dict[str, Any] = {"item_id": item_id}
        put(row, "item_name", text(item.get("item_name"), 500))
        put(row, "seller_sku", text(item.get("item_sku"), 100))
        if item.get("item_status") == NORMAL:
            row["status"] = SELLER_CENTRE_NORMAL
        rows.append(row)
        for model in records(models.get(item_id)):
            model_id = id_text(model.get("model_id"))
            if model_id is None or (item_id, model_id) in seen:
                continue
            seen.add((item_id, model_id))
            variation: dict[str, Any] = {"item_id": item_id, "variation_id": model_id}
            put(variation, "variation_name", text(model.get("model_name"), 255))
            put(variation, "seller_sku", text(model.get("model_sku"), 100))
            rows.append(variation)
    return rows
