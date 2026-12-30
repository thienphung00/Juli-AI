"""Earlier page-1 cards of pinned competitors (ETL-I2, D494, D735): public lane, Ops-only.

A pinned competitor that is not on a keyword's newest page 1 still counts, from its newest
earlier card of that keyword (the caller bounds the age). One query for all keywords and all
pins; the caller runs it under ``ops_role`` and the repository never commits.

GAP-pins-source-version (c0356): like ``MarketListingsReadRepo.latest_page1``, a keyword with a
capture posted by Connector 0.3.56 or newer uses only such captures (older ones flagged organic
cards as ads); a keyword with none falls back to every capture in the window.
"""

from __future__ import annotations

from collections.abc import Collection
from datetime import datetime
from typing import Any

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
        page = (
            MarketListingSnapshot.platform == platform,
            MarketListingSnapshot.capture_kind == CAPTURE_KEYWORD,
            MarketListingSnapshot.keyword.in_(sorted(keywords)),
            MarketListingSnapshot.sort == "relevancy",
            MarketListingSnapshot.page == 1,
            MarketListingSnapshot.collected_at >= since,
        )
        rows = await self._all(
            select(MarketListingSnapshot)
            .where(*page, or_(*wanted))
            .order_by(MarketListingSnapshot.collected_at.desc(), MarketListingSnapshot.pos)
        )
        if not rows:
            return []
        fixed = await self._fixed_captures(page)
        return [
            row
            for row in rows
            if row.keyword not in fixed or row.collected_at in fixed[row.keyword]
        ]

    async def _fixed_captures(self, page: tuple[Any, ...]) -> dict[str, set[datetime]]:
        """Per keyword, the capture times in the window whose cards were ALL posted by Connector
        0.3.56 or newer (every card of the page, pinned or not, ads included, so a fixed page
        with no pinned or no organic card still counts). Absent: no fixed capture."""
        # imported here, as in latest_page1: the ingest package imports the repositories
        from juli_backend.services.ingest import min_version

        versions = (
            await self._session.execute(
                select(
                    MarketListingSnapshot.keyword,
                    MarketListingSnapshot.collected_at,
                    MarketListingSnapshot.extra["source_version"].as_string(),
                )
                .where(*page)
                .distinct()
            )
        ).all()
        ok: dict[tuple[str, datetime], bool] = {}
        for keyword, at, version in versions:
            # numeric compare in Python (never a string one); one older card spoils its capture
            fresh = min_version.at_least(version, min_version.VERSION_0_3_56)
            ok[(keyword, at)] = ok.get((keyword, at), True) and fresh
        fixed: dict[str, set[datetime]] = {}
        for (keyword, at), good in ok.items():
            if good:
                fixed.setdefault(keyword, set()).add(at)
        return fixed


__all__ = ["PinnedCardsReadRepo"]
