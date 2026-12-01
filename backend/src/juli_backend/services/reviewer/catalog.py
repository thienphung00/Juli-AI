"""The pinned shop's identities, for the reviewer mask (P32-A, D42).

Titles and TikTok ids of the shop's products, SKUs and LIVE sessions, so a title
or id that appears only inside free text (a card reason, a run narration) is
still found. P75: also each product reference (Juli id, SKU id, seller SKU, title)
→ its TikTok product id, so a product reads one alias on every page (same two
statements, more columns). Read under the shop's own tenant scope (the caller has entered it
through ``services/ops/view_as``); cached per shop for :data:`TTL_SECONDS`.
"""

from __future__ import annotations

import threading
import time
import uuid

from sqlalchemy import cast, null, select, union_all
from sqlalchemy.ext.asyncio import AsyncSession

from juli_backend.core.security import SingleFlight
from juli_backend.models.models import InventoryItem, Livestream, Product, Shop
from juli_backend.models.platform_data import PlatformItem
from juli_backend.models.shopee_metrics import ShopeeProductMetricsDaily
from juli_backend.services.reviewer.brands import derive_from_titles
from juli_backend.services.reviewer.config import extra_mask_terms, shop_alias_id
from juli_backend.services.reviewer.masking import MaskDictionary, id_alias

TTL_SECONDS = 600.0
_lock = threading.Lock()
_cache: dict[uuid.UUID, tuple[float, MaskDictionary]] = {}
_flight: SingleFlight[uuid.UUID, MaskDictionary] = SingleFlight()


def forget_cached() -> None:
    with _lock:
        _cache.clear()


async def load_dictionary(session: AsyncSession, shop: Shop) -> MaskDictionary:
    """The shop's mask dictionary (cached); the caller holds the shop's read scope.

    P69b: concurrent misses for the same shop share one read (single flight, keyed by
    the shop id; the dictionary describes only that shop).
    """
    with _lock:
        hit = _cache.get(shop.id)
    if hit is not None and time.monotonic() - hit[0] <= TTL_SECONDS:
        return hit[1]
    loaded = await _flight.run(shop.id, lambda: _read_dictionary(session, shop))
    return loaded if loaded.shop_id == shop.id else await _read_dictionary(session, shop)


def _add_ref(refs: dict[str, str], ambiguous: set[str], key: str, identity: str) -> None:
    """``key`` -> ``identity``, unless another product already holds ``key`` (then neither)."""
    if key in ambiguous:
        return
    held = refs.get(key)
    if held is None:
        refs[key] = identity
    elif held != identity:
        del refs[key]
        ambiguous.add(key)


async def item_id_for_alias(session: AsyncSession, shop_id: uuid.UUID, value: str) -> str:
    """The shop's item id a masked alias stands for, else ``value`` unchanged.

    The caller holds the shop's read scope. An alias is an HMAC of the id (``masking.id_alias``),
    so it is found by aliasing the shop's own item ids; nothing outside the shop is read.
    """
    if not value.startswith(("an-product-", "id-")):
        return value
    for column, owner in (
        (Product.tiktok_product_id, Product.shop_id),
        (PlatformItem.item_id, PlatformItem.shop_id),
        (ShopeeProductMetricsDaily.item_id, ShopeeProductMetricsDaily.shop_id),
    ):
        ids = await session.execute(select(column).where(owner == shop_id).distinct())
        for raw in ids.scalars():
            text = str(raw).strip() if raw else ""
            if text and value in (id_alias("product", text), id_alias("id", text)):
                return text
    return value


async def _read_dictionary(session: AsyncSession, shop: Shop) -> MaskDictionary:
    dictionary = MaskDictionary(
        shop_id=shop.id,
        alias_id=shop_alias_id(shop.id),
        shop_name=shop.shop_name,
        tiktok_shop_id=shop.tiktok_shop_id,
        extra_terms=extra_mask_terms(),
    )
    refs = dictionary.product_refs
    #: P75c: a title or seller SKU code several listings share names no single product.
    ambiguous: set[str] = set()
    for product_id, tiktok_id, title, name in (
        await session.execute(
            union_all(
                select(Product.id, Product.tiktok_product_id, Product.title, Product.name).where(
                    Product.shop_id == shop.id
                ),
                # batch-1201: the analytics screens' own product names (one statement still)
                select(
                    cast(null(), Product.id.type),
                    PlatformItem.item_id,
                    PlatformItem.name,
                    cast(null(), Product.name.type),
                ).where(PlatformItem.shop_id == shop.id),
            )
        )
    ).all():
        identity = str(tiktok_id).strip() if tiktok_id else None
        if identity:
            dictionary.ids[identity] = "product"
            if product_id is not None:
                refs[str(product_id)] = identity
        for text in (title, name):
            if text and text.strip():
                dictionary.titles[text.strip()] = "product"
                if identity:
                    _add_ref(refs, ambiguous, text.strip(), identity)
    for sku_id, seller_sku, tiktok_id in (
        await session.execute(
            union_all(
                select(
                    InventoryItem.tiktok_sku_id,
                    InventoryItem.seller_sku,
                    InventoryItem.tiktok_product_id,
                ).where(InventoryItem.shop_id == shop.id),
                select(
                    cast(null(), InventoryItem.tiktok_sku_id.type),
                    PlatformItem.seller_sku,
                    PlatformItem.item_id,
                ).where(PlatformItem.shop_id == shop.id),
            )
        )
    ).all():
        for text in (sku_id, seller_sku):
            if text and str(text).strip():
                dictionary.ids[str(text).strip()] = "sku"
                if tiktok_id:
                    _add_ref(refs, ambiguous, str(text).strip(), str(tiktok_id).strip())
    for live_id, title in (
        await session.execute(
            select(Livestream.tiktok_livestream_id, Livestream.title).where(
                Livestream.shop_id == shop.id
            )
        )
    ).all():
        if live_id:
            dictionary.ids[str(live_id)] = "live"
        if title and title.strip():
            dictionary.titles[title.strip()] = "live"
    #: P86: brand words that recur across the titles just read (no extra round trip).
    dictionary.catalog_brands = derive_from_titles(
        raw for raw, kind in dictionary.titles.items() if kind == "product"
    )
    with _lock:
        _cache[shop.id] = (time.monotonic(), dictionary)
    return dictionary


__all__ = ["TTL_SECONDS", "forget_cached", "item_id_for_alias", "load_dictionary"]
