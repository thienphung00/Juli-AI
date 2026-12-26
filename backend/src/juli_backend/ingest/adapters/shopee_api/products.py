"""``product.get_item_base_info`` + ``get_model_list`` -> the gateway's ``item_catalog`` rows
(spec v3 §6.5 row 3: names, SKU, status of each item and model, in ``platform_items``).

The Connector's catalogue row for the same item: ``item_id``, the item's name and parent SKU and
its status code; one row per model (``variation_id`` = model id) with the model's name and SKU.
Seller Centre's product list states a normal item as ``1`` (stored as "Đang hoạt động",
``gateway.item_status_label``); Shopee's ``NORMAL`` is posted as that same code. Any other
status has no Seller Centre code known for sure, so it is not posted (the stored one stays).

``map_item_snapshots`` (SAPI-R1-unhoused, D666): the same two reads -> ``item_snapshot`` rows.
An item without models states its price (``price_info``: original -> the price range, current ->
the selling price); a model states its own (original -> ``origin_price``, current ->
``promotion_price``). Stock is the summary's ``total_available_stock``. The item's gallery is its
``image_url_list`` with Shopee's ``image_id_list`` (the image hash, D666 Q1; nothing is fetched),
posted only when the two pair one to one. A field the answer does not state is left out: the
snapshot writer's partial-source rule keeps the stored value for it.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping
from typing import Any

from juli_backend.ingest.adapters.shopee_api.fields import (
    amount,
    count,
    id_text,
    put,
    records,
    text,
)
from juli_backend.services.ingest.schemas import GALLERY_MAX

#: Seller Centre's product-list code of a normal (live) item (``gateway._ITEM_STATUS_LABELS``)
SELLER_CENTRE_NORMAL = "1"
NORMAL = "NORMAL"
#: what ``ShopeeItemSnapshotRow.image_urls`` / ``image_ids`` accept: a gallery that does not fit
#: is left out (the post never fails for it)
_GALLERY_URL = re.compile(r"https://\S{1,292}")
_IMAGE_ID = re.compile(r"[A-Za-z0-9_.-]{1,128}")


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


def _price(entry: Mapping[str, Any]) -> tuple[Any, Any]:
    """``(original, current)`` of a ``price_info`` list (Shopee keeps one entry per currency)."""
    for info in records(entry.get("price_info")):
        return amount(info.get("original_price")), amount(info.get("current_price"))
    return None, None


def _stock(entry: Mapping[str, Any]) -> int | None:
    stock = entry.get("stock_info_v2")
    summary = stock.get("summary_info") if isinstance(stock, Mapping) else None
    return count(summary.get("total_available_stock")) if isinstance(summary, Mapping) else None


def _gallery(item: Mapping[str, Any]) -> tuple[list[str], list[str]] | None:
    """The gallery URLs and image ids, in order; ``None`` unless both are lists that pair."""
    image = item.get("image")
    if not isinstance(image, Mapping):
        return None
    urls, ids = image.get("image_url_list"), image.get("image_id_list")
    if not isinstance(urls, list) or not isinstance(ids, list) or len(urls) != len(ids):
        return None
    pairs = [
        (u.strip(), i.strip())
        for u, i in zip(urls, ids, strict=True)
        if isinstance(u, str)
        and isinstance(i, str)
        and _GALLERY_URL.fullmatch(u.strip())
        and _IMAGE_ID.fullmatch(i.strip())
    ]
    if not pairs or len(pairs) != len(urls) or len(pairs) > GALLERY_MAX:
        return None
    return [u for u, _ in pairs], [i for _, i in pairs]


def map_item_snapshots(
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
        original, current = _price(item)
        put(row, "price_min", original)
        put(row, "price_max", original)
        put(row, "selling_price_min", current)
        put(row, "selling_price_max", current)
        put(row, "total_available_stock", _stock(item))
        gallery = _gallery(item)
        if gallery is not None:
            row["image"] = gallery[0][0]
            row["image_urls"], row["image_ids"] = gallery
        rows.append(row)
        for model in records(models.get(item_id)):
            model_id = id_text(model.get("model_id"))
            if model_id is None or (item_id, model_id) in seen:
                continue
            seen.add((item_id, model_id))
            variation: dict[str, Any] = {"item_id": item_id, "model_id": model_id}
            original, current = _price(model)
            put(variation, "origin_price", original)
            put(variation, "promotion_price", current)
            put(variation, "total_available_stock", _stock(model))
            rows.append(variation)
    return rows
