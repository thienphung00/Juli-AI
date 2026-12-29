"""Earlier page-1 cards of pinned competitors (ETL-I2, D494, D735): public lane, Ops-only.

A pinned competitor that is not on a keyword's newest page 1 still counts, from its newest
earlier card of that keyword (the caller bounds the age). One query for all keywords and all
pins; the caller runs it under ``ops_role`` and the repository never commits.
"""

from __future__ import annotations

from collections.abc import Collection
from datetime import datetime

from sqlalchemy import or_, select

from juli_backend.features.market.models.market import CAPTURE_KEYWORD, MarketListingSnapshot
from juli_backend.repositories._base import SessionRepo


class PinnedCardsReadRepo(SessionRepo):
    async def earlier_cards(
        self,
        keywords: Collection[str],
        *,
        platform: str,
        shop_ids: Collection[str],
        item_ids: Collection[str],
        since: datetime,
    ) -> list[MarketListingSnapshot]:
        """Relevancy page-1 cards collected at or after ``since`` whose shop or item is pinned,
        newest capture first. The caller keeps the newest per keyword and item."""
        if not keywords or not (shop_ids or item_ids):
            return []
        wanted = []
        if shop_ids:
            wanted.append(MarketListingSnapshot.platform_shop_id.in_(sorted(shop_ids)))
        if item_ids:
            wanted.append(MarketListingSnapshot.platform_item_id.in_(sorted(item_ids)))
        rows = await self._all(
            select(MarketListingSnapshot)
            .where(
                MarketListingSnapshot.platform == platform,
                MarketListingSnapshot.capture_kind == CAPTURE_KEYWORD,
                MarketListingSnapshot.keyword.in_(sorted(keywords)),
                MarketListingSnapshot.sort == "relevancy",
                MarketListingSnapshot.page == 1,
                MarketListingSnapshot.collected_at >= since,
                or_(*wanted),
            )
            .order_by(MarketListingSnapshot.collected_at.desc(), MarketListingSnapshot.pos)
        )
        return list(rows)


__all__ = ["PinnedCardsReadRepo"]
