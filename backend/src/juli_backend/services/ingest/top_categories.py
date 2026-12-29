"""The plan's main categories (ETL-I2 category half, D753; S1 round 3): the reader the ingest
route asks, as a Protocol at L0.

The route (``api/routes/ingest_market``) is L0 and the 30-day units it needs are gold (L3), so the
route never imports them: it depends on :func:`get_top_categories`, which returns the reader the
app wiring bound (``api/app.create_app`` binds
``services.metrics.top_categories.GoldTopCategories``, L6 -> L3, no upward import). Unbound (a
script or a test app that skips the wiring) the reader answers ``[]``: the plan then offers no
category page and still serves every keyword (G-NOBLOCK), rather than failing the Connector's
whole plan call. ``test_market_top_categories`` checks that
``create_app`` binds the gold reader, so production is never left unbound silently.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import date
from typing import Protocol

from sqlalchemy.ext.asyncio import AsyncSession

#: D754: at most this many category pages per run
MAX_CATEGORIES = 3


@dataclass(frozen=True)
class CategoryRef:
    """One planned category page: Shopee's leaf ``catid``; ``name`` is null until a name source
    exists (ids stay internal, decision #316)."""

    cat_id: str
    name: str | None = None


class TopCategories(Protocol):
    async def top_leaf_categories(
        self,
        session: AsyncSession,
        shop_id: uuid.UUID,
        *,
        today: date,
        limit: int = MAX_CATEGORIES,
    ) -> list[CategoryRef]:
        """The shop's main leaf categories, best first, at most ``limit`` (caller holds the
        shop scope)."""
        ...


class NoTopCategories:
    """The unbound reader: no category."""

    async def top_leaf_categories(
        self,
        session: AsyncSession,
        shop_id: uuid.UUID,
        *,
        today: date,
        limit: int = MAX_CATEGORIES,
    ) -> list[CategoryRef]:
        return []


_bound: TopCategories | None = None


def bind(reader: TopCategories | None) -> None:
    """Set the reader the route uses (the app wiring; ``None`` unbinds)."""
    global _bound
    _bound = reader


def get_top_categories() -> TopCategories:
    """FastAPI dependency of the plan route (tests override it with a fake)."""
    return _bound if _bound is not None else NoTopCategories()


__all__ = [
    "MAX_CATEGORIES",
    "CategoryRef",
    "NoTopCategories",
    "TopCategories",
    "bind",
    "get_top_categories",
]
