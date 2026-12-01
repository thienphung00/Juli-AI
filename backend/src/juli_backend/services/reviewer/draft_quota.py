"""A reviewer's AI drafts: one live draft per product per type (owner decision #181).

The types: cover and description (the sample shop; the title keeps its own count over
``card_content_specs``, P100 S2-D), content upload and content redraft (a live reviewer pin).
A used draft is one ``shop_rules`` row of the pinned shop (``rule_key`` per type, ``scope_ref``
the product), so the unique key holds the limit under concurrency and ``python -m
scripts.sample_shop --reset`` frees the sample shop's drafts with the rest of its rows. No
migration, no seller-facing rule reads these keys.
"""

from __future__ import annotations

import uuid
from datetime import datetime

from sqlalchemy import delete, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from juli_backend.models.models import Product
from juli_backend.models.run_changes import ShopRule

COVER = "cover"
DESCRIPTION = "description"
CONTENT_UPLOAD = "content_upload"
CONTENT_REDRAFT = "content_redraft"
KINDS = (COVER, DESCRIPTION, CONTENT_UPLOAD, CONTENT_REDRAFT)

_RULE_PREFIX = "reviewer_draft_"


def _where(shop_id: uuid.UUID, kind: str, product_ref: str) -> tuple:
    assert kind in KINDS, kind
    return (
        ShopRule.shop_id == shop_id,
        ShopRule.rule_key == _RULE_PREFIX + kind,
        ShopRule.scope_ref == product_ref,
    )


async def product_ref(session: AsyncSession, shop_id: uuid.UUID, value: str | None) -> str:
    """The product a draft counts against: ``value`` when the shop has that product, else ``""``
    -- every upload naming no product of the shop shares that one draft, so inventing ids buys
    nothing."""
    if not value:
        return ""
    found = await session.scalar(
        select(Product.id)
        .where(Product.shop_id == shop_id, Product.tiktok_product_id == value)
        .limit(1)
    )
    return value if found is not None else ""


async def used(session: AsyncSession, shop_id: uuid.UUID, kind: str, ref: str) -> bool:
    found = await session.scalar(select(ShopRule.id).where(*_where(shop_id, kind, ref)).limit(1))
    return found is not None


async def claim(
    session: AsyncSession,
    shop_id: uuid.UUID,
    kind: str,
    ref: str,
    *,
    user_id: uuid.UUID,
    now: datetime,
) -> bool:
    """Take the product's one draft of ``kind`` (no commit). False: it is already used."""
    if await used(session, shop_id, kind, ref):
        return False
    try:
        async with session.begin_nested():
            session.add(
                ShopRule(
                    shop_id=shop_id,
                    rule_key=_RULE_PREFIX + kind,
                    scope_ref=ref,
                    value={"used_at": now.isoformat()},
                    set_by="seller",
                    set_by_user_id=user_id,
                    set_at=now,
                )
            )
    except IntegrityError:
        return False
    return True


async def release(session: AsyncSession, shop_id: uuid.UUID, kind: str, ref: str) -> None:
    """Give a claimed draft back (the model call produced nothing). No commit."""
    await session.execute(delete(ShopRule).where(*_where(shop_id, kind, ref)))


__all__ = [
    "CONTENT_REDRAFT",
    "CONTENT_UPLOAD",
    "COVER",
    "DESCRIPTION",
    "KINDS",
    "claim",
    "product_ref",
    "release",
    "used",
]
