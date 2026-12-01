"""Automatic keyword roles (batch-1201-c C10, owner D8 (a): fixed rules, no model call).

A seed is served to the Connector's market search (``services.ingest.market``) and shown on the
title cards only once it has a role (ADR-120: ``chinh`` core, ``phu`` secondary, ``thuong_hieu``
brand, ``loai_tru`` excluded). Seeds were generated without one and nobody set them by hand, so
the market search had no keyword at all. Every enabled seed with no role now gets one:

- a brand pattern (``brand_*``) -> ``thuong_hieu``;
- otherwise ``chinh`` while every product the seed covers has fewer than :data:`MAX_CORE` core
  keywords, taking the seeds in decomposer priority (pattern order, then the most products, then
  the keyword); the rest -> ``phu``.

A role already set (by Ops, or the sample shop's own) is never changed and counts towards the
products' core limit; ``loai_tru`` is never given automatically; a disabled seed keeps no role.
Runs under the caller's shop scope; no commit.
"""

from __future__ import annotations

import uuid
from collections import Counter
from datetime import datetime

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from juli_backend.models.shop_keywords import PATTERNS, ShopKeywordSeed

CORE = "chinh"
SECONDARY = "phu"
BRAND = "thuong_hieu"
#: ADR-120: at most this many core keywords per product.
MAX_CORE = 5


def _items(seed: ShopKeywordSeed) -> list[str]:
    return [seed.item_scope] if seed.item_scope else [str(i) for i in (seed.item_ids or [])]


def _priority(seed: ShopKeywordSeed) -> tuple[int, int, str]:
    rank = PATTERNS.index(seed.pattern) if seed.pattern in PATTERNS else len(PATTERNS)
    return rank, -len(_items(seed)), seed.keyword


def assign(seeds: list[ShopKeywordSeed]) -> list[ShopKeywordSeed]:
    """Set the role of each enabled seed that has none (in place); the seeds changed."""
    core = Counter(item for s in seeds if s.role == CORE for item in _items(s))
    changed: list[ShopKeywordSeed] = []
    for seed in sorted((s for s in seeds if s.enabled and s.role is None), key=_priority):
        if seed.pattern.startswith("brand_"):
            seed.role = BRAND
        elif _items(seed) and all(core[item] < MAX_CORE for item in _items(seed)):
            seed.role = CORE
            core.update(_items(seed))
        else:
            seed.role = SECONDARY
        changed.append(seed)
    return changed


async def assign_missing(
    session: AsyncSession, shop_id: uuid.UUID, platform: str, *, now: datetime | None = None
) -> int:
    """Give the shop's enabled seeds with no role one (:func:`assign`); how many were set."""
    seeds = list(
        (
            await session.scalars(
                select(ShopKeywordSeed).where(
                    ShopKeywordSeed.shop_id == shop_id, ShopKeywordSeed.platform == platform
                )
            )
        ).all()
    )
    if not any(s.enabled and s.role is None for s in seeds):
        return 0
    changed = assign(seeds)
    for seed in changed:
        if now is not None:
            seed.updated_at = now
    await session.flush()
    return len(changed)
