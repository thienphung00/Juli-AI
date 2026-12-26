"""The backfill's runs: one shop (the per-shop chain's Shopee ``cards`` step) and every Shopee
shop (the off-beat task ``juli_backend.decisions_backfill``). Each shop commits on its own; a
failed shop is logged by type only (a message can carry client values) and left on the legacy
read, and the others go on.
"""

from __future__ import annotations

import logging
import uuid
from collections.abc import Callable
from contextlib import AbstractAsyncContextManager
from dataclasses import dataclass
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from juli_backend.database.tenant_context import with_shop_scope
from juli_backend.domains.decisions import backfill

logger = logging.getLogger(__name__)

SessionFactory = Callable[[], AbstractAsyncContextManager[AsyncSession]]


@dataclass(frozen=True)
class RunSummary:
    shops: int = 0
    done: int = 0
    failed: int = 0
    cards: int = 0
    plans: int = 0
    conflicts: int = 0


async def run_shop(
    factory: SessionFactory, shop_id: uuid.UUID, *, dry_run: bool = False
) -> backfill.BackfillCounts:
    """One shop, committed (rolled back on a dry run or a failure, which raises)."""
    async with factory() as session:
        async with with_shop_scope(session, shop_id):
            try:
                counts = await backfill.backfill_shop(session, shop_id, dry_run=dry_run)
            except Exception:
                await session.rollback()
                raise
            if dry_run:
                await session.rollback()
            else:
                await session.commit()
    if counts.cards or counts.plans:
        logger.info(
            "decisions_backfill_shop",
            extra={
                "shop_id": str(shop_id),
                "cards": counts.cards,
                "plans": counts.plans,
                "plan_cards": counts.plan_cards,
                "dry_run": dry_run,
            },
        )
    return counts


async def shopee_shops(session: AsyncSession) -> list[uuid.UUID]:
    """Every Shopee shop through the Ops listing (SECURITY DEFINER: the worker role sees no shop
    outside a scope), the dry run's read path too."""
    from juli_backend.services.ops.overview import list_shops

    return sorted((s.shop_id for s in await list_shops(session) if s.platform == "shopee"), key=str)


async def run_all(factory: SessionFactory, *, dry_run: bool = False) -> RunSummary:
    async with factory() as session:
        try:
            shops = await shopee_shops(session)
        finally:
            await session.rollback()
    done = failed = cards = plans = conflicts = 0
    for shop_id in shops:
        try:
            got = await run_shop(factory, shop_id, dry_run=dry_run)
        except Exception as exc:  # one shop never stops the others
            failed += 1
            if isinstance(exc, backfill.KeyConflict):
                conflicts += 1
            logger.error(
                "decisions_backfill_shop_failed",
                extra={"shop_id": str(shop_id), "error_type": type(exc).__name__},
            )
            continue
        done += 1
        cards += got.cards
        plans += got.plans
        conflicts += 1 if got.conflicts else 0
    return RunSummary(
        shops=len(shops), done=done, failed=failed, cards=cards, plans=plans, conflicts=conflicts
    )


def summary_json(summary: RunSummary) -> dict[str, Any]:
    return {
        "shops": summary.shops,
        "done": summary.done,
        "failed": summary.failed,
        "cards": summary.cards,
        "plans": summary.plans,
        "conflicts": summary.conflicts,
    }
