"""The daily learning / calibration run of the Shopee recommendations (P91 D-14; the body of the
step the daily KPI beat runs right after the KPI run and the proposal measurement).

For each PILOT Shopee shop: ``shopee_recommendations.measure.run_learning`` under the shop's
scope -- score the finished plans and change sets, pool them with the stored natural
experiments, refresh the shop's calibration and requeue its cards. DB only (no Seller Centre,
no LLM), idempotent: a second run on the same day recomputes the same rows.

Shops = real Shopee shops with an executed card (F7), shops whose Ops stage is "Pilot đặc biệt"
(``ops_shop_settings.stage``), plus
any id listed in ``RECO_LEARNING_SHOP_IDS`` (comma separated; empty by default). Every other shop
is left alone: nobody else has executed cards to learn from yet. Ops can still run it by hand
(``POST .../recommendations/learning/run``).

Each shop runs in its own session: a failure is counted and logged and never stops the rest. Inside
a shop every step and item has its own SAVEPOINT and the running Thực tế is committed before the
later steps (r4). Logs carry counts, step names, exception types and package frames, never values.
"""

from __future__ import annotations

import logging
import os
import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import select

from juli_backend.database.tenant_context import reapply_shop_scope, with_shop_scope
from juli_backend.models.models import Shop
from juli_backend.models.ops import STAGE_PILOT, OpsShopSettings
from juli_backend.models.shop_proposals import STATUS_EXECUTED, ShopProposal
from juli_backend.services.ops import ops_role
from juli_backend.services.ops.overview import list_shops
from juli_backend.services.shopee_analytics.stored import MATERIALIZED_PLATFORMS
from juli_backend.services.shopee_recommendations import isolation, measure

logger = logging.getLogger(__name__)

SHOPEE = "shopee"
ENV_SHOP_IDS = "RECO_LEARNING_SHOP_IDS"
SessionFactory = Callable[[], Any]


@dataclass(frozen=True)
class DailyLearningSummary:
    """Per-run counts, logged and returned by the beat step (counts only)."""

    shops: int = 0
    failed: int = 0
    observations: int = 0
    calibration_rows: int = 0
    rebuilt_days: int = 0
    #: r4: cards / sets / steps that failed and were rolled back alone (the shop still committed)
    items_failed: int = 0


def _extra_ids() -> set[uuid.UUID]:
    out: set[uuid.UUID] = set()
    for part in os.environ.get(ENV_SHOP_IDS, "").split(","):
        part = part.strip()
        if not part:
            continue
        try:
            out.add(uuid.UUID(part))
        except ValueError:
            logger.warning("reco_learning_bad_shop_id")  # the value itself is not logged
    return out


async def pilot_shop_ids(session: Any) -> list[uuid.UUID]:
    """Shopee shops in the Ops stage "pilot" or listed in ``RECO_LEARNING_SHOP_IDS``."""
    shopee = {s.shop_id for s in await list_shops(session) if s.platform == SHOPEE}
    async with ops_role(session):
        staged = set(
            (
                await session.execute(
                    select(OpsShopSettings.shop_id).where(OpsShopSettings.stage == STAGE_PILOT)
                )
            )
            .scalars()
            .all()
        )
    # F7 (owner: "everything automatic"): every real Shopee shop with an executed card is measured
    # too, not only the Ops "pilot" stage (ORY had no stage row, so its cards were never measured).
    # The shop's kind and cards are read inside each shop's own scope (RLS), never under the Ops
    # role. The sample shop stays out (its rows are reloaded, never learned from).
    # r4 (30/11): the kind was read once for every shop OUTSIDE any scope; as the worker role
    # (no bypass) RLS on ``shops`` returned 0 rows, so no real shop was ever chosen (the nightly
    # summary said learning_shops 0). ``shops_shop_scope_select`` lets a shop read its own row.
    executed: set[uuid.UUID] = set()
    for shop_id in sorted(shopee - staged, key=str):
        async with with_shop_scope(session, shop_id):
            kind = await session.scalar(select(Shop.kind).where(Shop.id == shop_id))
            hit = (
                None
                if kind != "real"
                else await session.scalar(
                    select(ShopProposal.id)
                    .where(ShopProposal.shop_id == shop_id, ShopProposal.status == STATUS_EXECUTED)
                    .limit(1)
                )
            )
        if hit is not None:
            executed.add(shop_id)
    return sorted(shopee & (staged | executed | _extra_ids()), key=str)


async def materialized_shop_ids(session: Any) -> list[uuid.UUID]:
    """Every shop whose days are stored by ``materialize`` (Shopee and TikTok): the stored-day
    rebuild reaches all of them, not only the pilots (B6-7: the stored-day rules are shared)."""
    return sorted(
        {s.shop_id for s in await list_shops(session) if s.platform in MATERIALIZED_PLATFORMS},
        key=str,
    )


async def _rebuild_outdated_days(factory: SessionFactory, shop_ids: list[uuid.UUID]) -> int:
    """Decision #39 / F7.10: a rule change rebuilds every shop's stored days (Shopee and TikTok),
    a day budget per run (``materialize.OUTDATED_DAYS_PER_RUN``, newest first). The pilot shops'
    learning run does the same first; a day it rebuilt is current here and costs nothing."""
    days = 0
    for shop_id in shop_ids:
        try:
            async with factory() as session:
                async with with_shop_scope(session, shop_id):
                    # r4: the batch, then day by day on failure, each failure logged with frames
                    days += await measure.rebuild_outdated_isolated(session, shop_id, None)
                    await session.commit()
        except Exception as exc:
            logger.error(
                "shopee_outdated_rebuild_shop_failed %s",
                isolation.failure_line(exc, "rebuild_outdated_shop"),
                extra={"shop_id": str(shop_id), "error_type": type(exc).__name__},
            )
    return days


def _checkpoint(session: Any, shop_id: uuid.UUID) -> Callable[[], Awaitable[None]]:
    """Commit the work so far (the running Thực tế) and put the shop scope back: ``SET LOCAL``
    dies with the commit, and every later statement would otherwise be refused by RLS."""

    async def go() -> None:
        await session.commit()
        await reapply_shop_scope(session, shop_id)

    return go


async def run_daily_learning(
    factory: SessionFactory, *, now: datetime | None = None
) -> DailyLearningSummary:
    """Run the learning step for every pilot shop, one session each."""
    moment = now if now is not None else datetime.now(UTC).replace(tzinfo=None)
    async with factory() as session:
        shop_ids = await pilot_shop_ids(session)
    failed = observations = rows = items_failed = 0
    for shop_id in shop_ids:
        try:
            async with factory() as session:
                async with with_shop_scope(session, shop_id):
                    report = await measure.run_learning(
                        session, shop_id, now=moment, checkpoint=_checkpoint(session, shop_id)
                    )
                    await session.commit()
        except Exception as exc:
            failed += 1
            # Type, step and package frames only: a message can carry row values (client data).
            logger.error(
                "shopee_reco_learning_shop_failed %s",
                isolation.failure_line(exc, "run_learning"),
                extra={"shop_id": str(shop_id), "error_type": type(exc).__name__},
            )
            continue
        observations += report.observations_total
        rows += report.states
        items_failed += report.failures.total
        if report.failures.total:
            logger.warning(
                "shopee_reco_learning_shop_partial failed=%s steps=%s types=%s",
                report.failures.total,
                ",".join(f"{k}:{v}" for k, v in sorted(report.failures.by_step.items())),
                ",".join(f"{k}:{v}" for k, v in sorted(report.failures.by_type.items())),
                extra={"shop_id": str(shop_id)},
            )
    async with factory() as session:
        every_shop = await materialized_shop_ids(session)
    rebuilt = await _rebuild_outdated_days(factory, every_shop)
    summary = DailyLearningSummary(len(shop_ids), failed, observations, rows, rebuilt, items_failed)
    logger.info(
        "shopee_reco_learning_daily",
        extra={
            "shops": summary.shops,
            "failed": summary.failed,
            "rebuilt_days": summary.rebuilt_days,
            "observations": summary.observations,
            "calibration_rows": summary.calibration_rows,
            "items_failed": summary.items_failed,
        },
    )
    return summary
