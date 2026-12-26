"""The ``product_image_assets`` WRITER: one row per (shop, image) of a stored gallery (D666).

The one writer (GAP-shopee-image-history). ``ingest.writers.write_item_snapshots`` calls it with
the snapshots it just inserted, inside the shop's tenant scope. D666 Q1: the image hash is the
platform's own image id (Shopee ``image_id_list``) and ``storage_path`` is the image's URL as read;
no image is fetched and no bytes are stored, so ``width`` / ``height`` / ``mime`` stay NULL. A
snapshot whose ids and URLs do not pair one to one (the Connector's cover-only rows carry no id)
adds nothing. The first sighting wins (unique on shop and hash). Nothing commits here.
"""

from __future__ import annotations

import uuid
from collections.abc import Iterable, Mapping
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from juli_backend.models.shopee_profit import ProductImageAsset

CHUNK = 400
MAX_HASH = 128
MAX_PATH = 500


def asset_values(
    shop_id: uuid.UUID, snapshots: Iterable[Mapping[str, Any]]
) -> list[dict[str, Any]]:
    """The asset rows of these snapshot values (pure): each image id once, its first URL and the
    capture time of the snapshot that first holds it."""
    out: dict[str, dict[str, Any]] = {}
    for snap in snapshots:
        urls, ids = snap.get("image_urls") or [], snap.get("image_hashes") or []
        if len(urls) != len(ids):
            continue
        for url, image_id in zip(urls, ids, strict=True):
            if not image_id or len(image_id) > MAX_HASH or len(url) > MAX_PATH:
                continue
            seen = out.get(image_id)
            if seen is not None and seen["first_seen_at"] <= snap["captured_at"]:
                continue
            out[image_id] = {
                "id": uuid.uuid4(),
                "shop_id": shop_id,
                "image_hash": image_id,
                "storage_path": url,
                "first_seen_at": snap["captured_at"],
            }
    return list(out.values())


def _insert(session: AsyncSession) -> Any:
    if session.get_bind().dialect.name == "postgresql":
        from sqlalchemy.dialects.postgresql import insert as pg_insert

        return pg_insert
    from sqlalchemy.dialects.sqlite import insert as sqlite_insert

    return sqlite_insert


async def record(
    session: AsyncSession, shop_id: uuid.UUID, snapshots: Iterable[Mapping[str, Any]]
) -> int:
    """Store each new image of these snapshots; returns the rows offered."""
    values = asset_values(shop_id, snapshots)
    if not values:
        return 0
    insert = _insert(session)
    for start in range(0, len(values), CHUNK):
        part = values[start : start + CHUNK]
        await session.execute(insert(ProductImageAsset).values(part).on_conflict_do_nothing())
    return len(values)


__all__ = ["CHUNK", "asset_values", "record"]
