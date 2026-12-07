"""A Shopee shop connected to a Juli user (D31.1), before Shopee OAuth exists.

A Shopee shop is an ordinary ``shops`` row with ``platform = 'shopee'`` and no
TikTok credential: it owns tenancy, RLS, Ops and the seller's views like any
shop, and is fed only by the ingest gateway until the Open Platform app is
approved (D31.2). TikTok polling never picks it up -- the pollers start from
``tiktok_credentials``.
"""

from __future__ import annotations

import logging
import uuid

from sqlalchemy.ext.asyncio import AsyncSession

from juli_backend.database.tenant_context import with_user_scope
from juli_backend.models.ingest import PLATFORM_SHOPEE
from juli_backend.models.models import Shop

logger = logging.getLogger(__name__)

#: ``shops.kind`` a Shopee shop may be created with (migration 130's CHECK: real / sandbox /
#: sample). ``sandbox`` follows a TikTok credential's capability, never a Shopee connect. The kind
#: is written in the INSERT: since migration 145 ``juli_app`` cannot UPDATE ``shops.kind``.
SHOPEE_SHOP_KINDS = frozenset({"real", "sample"})


async def connect_shopee_shop(
    session: AsyncSession,
    *,
    user_id: uuid.UUID,
    shop_name: str,
    shopee_shop_id: str | None = None,
    business_id: uuid.UUID | None = None,
    kind: str = "real",
) -> Shop:
    """Create the seller's Shopee shop (``shops`` inserts are user-scoped).

    ``kind``: ``'real'``, or ``'sample'`` for the reviewer sample shop's loader
    (``services/sample_shop/loader.py``); written in the INSERT, never by a later UPDATE.

    ``business_id`` (P101 W1): the business the shop joins, already resolved by the caller
    (``services.businesses.business_for_new_shop``). None: Postgres' ``shops_default_business``
    trigger gives the shop a business of its own (an Ops contract shop).
    """
    name = shop_name.strip()
    if not name or len(name) > 200:
        raise ValueError("shop_name must be 1-200 characters")
    if shopee_shop_id is not None and not (shopee_shop_id.isdigit() and len(shopee_shop_id) <= 32):
        raise ValueError("shopee_shop_id must be the numeric Seller Centre shop id")
    if kind not in SHOPEE_SHOP_KINDS:
        raise ValueError(f"kind must be one of {sorted(SHOPEE_SHOP_KINDS)}")
    shop = Shop(
        id=uuid.uuid4(),
        user_id=user_id,
        shop_name=name,
        platform=PLATFORM_SHOPEE,
        shopee_shop_id=shopee_shop_id,
        tiktok_shop_id=None,
        business_id=business_id,
        kind=kind,
    )
    async with with_user_scope(session, user_id):
        session.add(shop)
        await session.flush()
    logger.info(
        "shopee_shop_connected",
        extra={
            "shop_id": str(shop.id),
            "user_id": str(user_id),
            "has_shopee_id": bool(shopee_shop_id),
        },
    )
    return shop
