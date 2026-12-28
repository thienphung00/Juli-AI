"""ETL-I2 category half (D753; S1 round 3): the L3 reader behind the plan's ``categories``.

The shop's main categories are the (at most 3) leaf categories holding its highest-selling
products over the last 30 complete days: per product the registry's summable ``units`` (then
``gmv`` for ties) from the gold product day rows (``MetricWindowsRepo.units_by_item``), per leaf
(``category_path[-1]`` of the product's snapshots, ``services.ingest.market.own_item_leaves``)
the sums, ranked by ``services.ingest.market.main_categories`` (units, then GMV, then the lowest
catid). It implements ``services.ingest.top_categories.TopCategories`` and is bound at the app
wiring (``api/app.create_app``), so the L0 route never imports it. Reads only.
"""

from __future__ import annotations

import uuid
from datetime import date, timedelta

from sqlalchemy.ext.asyncio import AsyncSession

from juli_backend.repositories.metric_windows import MetricWindowsRepo
from juli_backend.services.ingest import market as ingest_market
from juli_backend.services.ingest.top_categories import MAX_CATEGORIES, CategoryRef

#: D753: "highest-selling over 30 days" (complete days, ending yesterday)
WINDOW_DAYS = 30


class GoldTopCategories:
    async def top_leaf_categories(
        self,
        session: AsyncSession,
        shop_id: uuid.UUID,
        *,
        today: date,
        limit: int = MAX_CATEGORIES,
    ) -> list[CategoryRef]:
        end = today - timedelta(days=1)
        start = end - timedelta(days=WINDOW_DAYS - 1)
        sales = await MetricWindowsRepo(session).units_by_item(shop_id, start, end)
        if not sales:
            return []
        leaves = await ingest_market.own_item_leaves(session, shop_id)
        ranked = ingest_market.main_categories(sales, leaves)
        return [CategoryRef(cat_id=c) for c in ranked[:limit]]


__all__ = ["WINDOW_DAYS", "GoldTopCategories"]
