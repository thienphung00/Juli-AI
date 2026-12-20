"""Celery task: re-derive stored item-performance KPIs from their ``extra`` (batch 1215 R0.B4).

``juli_backend.ingest_rederive`` (default queue, beat hourly at :17): Connectors before 0.3.43 sent
the Data Center's product clicks / impressions / add-to-cart buyers under the alias names
``product_card_clicks``, ``product_card_impressions`` and ``add_to_cart_buyers`` (G32), which the
mapping kept in ``platform_daily_metrics.extra`` and left ``clicks`` / ``impressions`` /
``add_to_cart`` NULL. This job fills those columns from ``extra`` with the ingest mapping's own
rule (``mapping.item_kpis_from_aliases``): never replaces a stored value, never writes 0 for a
missing one. Per shop, in batches of ``REDERIVE_BATCH`` rows, idempotent (a second run finds
nothing to fill); a shop with nothing to fill costs one read. A shop that fails is counted and
never stops the rest; logs carry counts only.

ETL-R2 (D482): the filled days emit ``shop.ingested``; the shop's job chain rebuilds them. The job
retires once every shop's Connector is 0.3.43 or later (no alias left to fill).
"""

from __future__ import annotations

import asyncio
import logging
import uuid
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, date, datetime
from typing import Any

from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from juli_backend.models.ingest import PlatformDailyMetric
from juli_backend.services.ingest.mapping import item_kpis_from_aliases
from juli_backend.workers.celery_app import celery_app
from juli_backend.workers.tasks.database import get_async_database_url

logger = logging.getLogger(__name__)

INGEST_REDERIVE_TASK = "juli_backend.ingest_rederive"
REDERIVE_DATASET = "item_performance"
REDERIVE_BATCH = 500
_COLUMNS = ("clicks", "impressions", "add_to_cart")


@dataclass
class ShopRederive:
    """What one shop's run did: rows filled and the days they cover (for the rebuild)."""

    filled: int = 0
    first_day: date | None = None
    last_day: date | None = None

    def add(self, day: date) -> None:
        self.filled += 1
        self.first_day = day if self.first_day is None else min(self.first_day, day)
        self.last_day = day if self.last_day is None else max(self.last_day, day)


def _pending(shop_id: uuid.UUID, after: uuid.UUID | None, batch: int) -> Any:
    stmt = (
        select(PlatformDailyMetric)
        .where(
            PlatformDailyMetric.shop_id == shop_id,
            PlatformDailyMetric.dataset == REDERIVE_DATASET,
            or_(*(getattr(PlatformDailyMetric, c).is_(None) for c in _COLUMNS)),
        )
        .order_by(PlatformDailyMetric.id)
        .limit(batch)
    )
    return stmt if after is None else stmt.where(PlatformDailyMetric.id > after)


def _fills(row: PlatformDailyMetric) -> dict[str, Any]:
    return item_kpis_from_aliases({c: getattr(row, c) for c in _COLUMNS}, row.extra)


async def plan_shop(
    session: AsyncSession, shop_id: uuid.UUID, *, batch: int = REDERIVE_BATCH
) -> int:
    """Read-only: how many of the shop's rows a run would fill (the dry-run read path)."""
    count, after = 0, None
    while True:
        rows = list((await session.execute(_pending(shop_id, after, batch))).scalars())
        count += sum(1 for row in rows if _fills(row))
        if len(rows) < batch:
            return count
        after = rows[-1].id


async def rederive_shop(
    session: AsyncSession, shop_id: uuid.UUID, *, batch: int = REDERIVE_BATCH
) -> ShopRederive:
    """Fill one shop's NULL item KPIs from ``extra``, ``batch`` rows per read (keyset on id)."""
    out = ShopRederive()
    after: uuid.UUID | None = None
    now = datetime.now(UTC).replace(tzinfo=None)
    while True:
        rows = list((await session.execute(_pending(shop_id, after, batch))).scalars())
        for row in rows:
            fills = _fills(row)
            if not fills:
                continue
            for column, value in fills.items():
                setattr(row, column, value)
            row.updated_at = now
            out.add(row.day)
        await session.flush()
        if len(rows) < batch:
            return out
        after = rows[-1].id


async def run_all(factory: Callable[[], Any]) -> dict[str, int]:
    """Every shop, one session and one commit each. ETL-R2: the filled days emit
    ``shop.ingested`` (the shop's job chain rebuilds them after the commit); this job calls no
    rebuild, cache bump or Ops listing inline."""
    from juli_backend.database.tenant_context import with_shop_scope
    from juli_backend.services.capabilities import reads_seller_centre
    from juli_backend.services.ingest import events
    from juli_backend.workers.shop_chain import chain_shops

    async with factory() as session:
        # item_performance is a Seller Centre (Connector) dataset: an API-read shop has nothing
        # to fill
        shops = [s for s, platform in await chain_shops(session) if reads_seller_centre(platform)]
    filled = touched = failed = 0
    for shop_id in shops:
        try:
            async with factory() as session:
                async with with_shop_scope(session, shop_id):
                    done = await rederive_shop(session, shop_id)
                    if done.filled and done.first_day and done.last_day:
                        events.emit(
                            session,
                            events.ShopIngested(
                                shop_id=shop_id,
                                platform="shopee",
                                dataset=REDERIVE_DATASET,
                                start=done.first_day,
                                end=done.last_day,
                            ),
                        )
                    await session.commit()
            filled += done.filled
            touched += 1 if done.filled else 0
        except Exception as exc:  # type only: a message can carry client values
            failed += 1
            logger.error(
                "ingest_rederive_shop_failed",
                extra={"shop_id": str(shop_id), "error_type": type(exc).__name__},
            )
    result = {"shops": len(shops), "shops_filled": touched, "rows_filled": filled}
    result["failed"] = failed
    logger.info("ingest_rederive_done", extra=result)
    return result


@celery_app.task(name=INGEST_REDERIVE_TASK)
def ingest_rederive() -> dict[str, int]:
    from juli_backend.database.database import ensure_worker_session_factory

    factory = ensure_worker_session_factory(get_async_database_url())
    return asyncio.run(run_all(factory))


__all__ = [
    "INGEST_REDERIVE_TASK",
    "REDERIVE_BATCH",
    "ShopRederive",
    "ingest_rederive",
    "plan_shop",
    "rederive_shop",
    "run_all",
]
