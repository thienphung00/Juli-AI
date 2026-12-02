"""batch-1201-c M2: store the missing keyword roles with no manual step.

Roles were stored only when seeds were generated or a ``market_search`` post was accepted. Only
Connector 0.3.38 or newer posts (M1), so a shop whose seeds predate the rules kept none. The
nightly ``shopee-layer4-rebuild`` job calls :func:`run_assign_roles`: for every shop the job
works through (:func:`shopee_analytics.nightly.active_shopee_shops`), its enabled seeds with no
role get one by the fixed rules (:func:`roles.assign_missing`): no model call, no second rule
set. A disabled seed and a role already set are never changed; with nothing missing, nothing is
written.

One session and one commit per shop, under that shop's scope. A failing shop is rolled back,
logged with its type and package frames (never a value) and the walk goes on. No lock: the rules
are deterministic, so an overlapping run stores the same roles.
"""

from __future__ import annotations

import logging
import uuid
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from juli_backend.core.observability import describe_error as describe
from juli_backend.database.tenant_context import with_shop_scope
from juli_backend.services.shop_keywords import roles
from juli_backend.services.shopee_analytics import nightly

logger = logging.getLogger(__name__)

SessionFactory = Callable[[], Any]


@dataclass(frozen=True)
class RoleReport:
    shops: int
    failed: int
    assigned: int


async def run_assign_roles(factory: SessionFactory, *, now: datetime) -> RoleReport:
    """Every active Shopee shop, one session each (``now``: naive UTC). Idempotent."""
    async with factory() as session:
        shops: list[uuid.UUID] = await nightly.active_shopee_shops(session)
    failed = assigned = 0
    for shop_id in shops:
        try:
            async with factory() as session:
                async with with_shop_scope(session, shop_id):
                    count = await roles.assign_missing(session, shop_id, nightly.SHOPEE, now=now)
                await session.commit()
        except Exception as exc:  # type + frames only: a message can carry client values
            failed += 1
            logger.error(
                "shop_keyword_roles_shop_failed %s",
                describe(exc),
                extra={"shop_id": str(shop_id), "error_type": type(exc).__name__},
            )
            continue
        assigned += count
    report = RoleReport(len(shops), failed, assigned)
    logger.info(
        "shop_keyword_roles",
        extra={"shops": report.shops, "failed": report.failed, "assigned": report.assigned},
    )
    return report


__all__ = ["RoleReport", "run_assign_roles"]
