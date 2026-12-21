"""Celery: the Shopee API pulls (spec G-1218-shopee-api v3 §6.3 rows 2-6, SAPI-R1).

One task per job, queue ``credentials`` (already in the worker's ``-Q``):

- ``juli_backend.shopee_orders_pull``, ``juli_backend.shopee_income_pull``,
  ``juli_backend.shopee_products_pull``, ``juli_backend.shopee_promotions_pull``,
  ``juli_backend.shopee_returns_pull`` (app ``erp``); ``juli_backend.shopee_ads_pull`` (app
  ``ads``, SAPI-R2); ``juli_backend.shopee_affiliate_pull`` (app ``ams``, SAPI-R2 Q209: shop
  totals only; an ``ams`` grant still pending the AMS terms is skipped). The affiliate task has
  no beat until a saved API-vs-Connector shop-total comparison exists (owner, Q209; SAPI-V1).

A cycle enumerates the ACTIVE grants (``list_active_grants``, SECURITY DEFINER, no token) of the
job's app, commits, then for each shop under its own scope opens the C1 client and runs the
adapter's ``pull``, committing after it (the commit emits ``shop.ingested``, which runs the
shop's chain). A shop with no client (no partner env in this environment, no grant) is skipped;
any exception of one shop is rolled back, counted and logged, and the cycle goes on
(G-NOBLOCK). Boundary: ``workers -> integrations`` is not an edge, so the client comes through
the ``services.shopee_connect`` facade.
"""

from __future__ import annotations

import asyncio
import logging
from collections import Counter
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from juli_backend.core.security import shopee_credential_refresh as refresh
from juli_backend.database.tenant_context import with_shop_scope
from juli_backend.ingest.adapters import shopee_api
from juli_backend.services import shopee_connect
from juli_backend.workers.celery_app import celery_app
from juli_backend.workers.tasks.database import get_async_database_url

logger = logging.getLogger(__name__)

TASK_NAMES: dict[str, str] = {job: f"juli_backend.shopee_{job}_pull" for job in shopee_api.JOBS}
STATE_NO_CLIENT = "no_client"
STATE_FAILED = "failed"
STATE_TERMS_PENDING = "terms_pending"
#: the app whose calls need the seller's acceptance of the AMS terms first
TERMS_APP = "ams"

GrantsFn = Callable[[AsyncSession], Awaitable[list[refresh.ActiveGrant]]]
OpenerFn = Callable[..., Awaitable[Any]]
PullFn = Callable[..., Awaitable[shopee_api.PullOutcome]]


@dataclass(frozen=True)
class PullCycleSummary:
    job: str
    scanned: int
    by_state: dict[str, int] = field(default_factory=dict)


def utc_now() -> datetime:
    return datetime.now(UTC)


async def run_shopee_api_pull_cycle(
    session: AsyncSession,
    job: str,
    *,
    now: datetime | None = None,
    grants: GrantsFn = refresh.list_active_grants,
    opener: OpenerFn = shopee_connect.open_client,
    pull_fn: PullFn = shopee_api.pull,
) -> PullCycleSummary:
    app = shopee_api.JOB_ENDPOINTS[job][0]
    at = now or utc_now()
    due = [g for g in await grants(session) if g.app == app]
    await session.commit()
    states: Counter[str] = Counter()
    for grant in due:
        if app == TERMS_APP and grant.terms_pending:
            states[STATE_TERMS_PENDING] += 1
            continue
        async with with_shop_scope(session, grant.shop_id):
            try:
                client = await opener(session, grant.shop_id, app, grant.environment)
                if client is None:
                    states[STATE_NO_CLIENT] += 1
                    continue
                outcome = await pull_fn(session, grant.shop_id, job, client=client, now=at)
                await session.commit()
                states[outcome.state] += 1
            except Exception:
                await session.rollback()
                states[STATE_FAILED] += 1
                logger.exception(
                    "shopee_api_pull_shop_failed",
                    extra={"shop_id": str(grant.shop_id), "job": job},
                )
    summary = PullCycleSummary(job, len(due), dict(states))
    logger.info(
        "shopee_api_pull_cycle_complete",
        extra={"job": job, "scanned": summary.scanned, "by_state": summary.by_state},
    )
    return summary


def _session_factory():
    from juli_backend.database.database import ensure_worker_session_factory

    return ensure_worker_session_factory(get_async_database_url())


async def _pull_async(job: str) -> None:
    async with _session_factory()() as session:
        await run_shopee_api_pull_cycle(session, job)


@celery_app.task(name=TASK_NAMES["orders"])
def shopee_orders_pull() -> None:
    asyncio.run(_pull_async("orders"))


@celery_app.task(name=TASK_NAMES["income"])
def shopee_income_pull() -> None:
    asyncio.run(_pull_async("income"))


@celery_app.task(name=TASK_NAMES["products"])
def shopee_products_pull() -> None:
    asyncio.run(_pull_async("products"))


@celery_app.task(name=TASK_NAMES["promotions"])
def shopee_promotions_pull() -> None:
    asyncio.run(_pull_async("promotions"))


@celery_app.task(name=TASK_NAMES["returns"])
def shopee_returns_pull() -> None:
    asyncio.run(_pull_async("returns"))


@celery_app.task(name=TASK_NAMES["ads"])
def shopee_ads_pull() -> None:
    asyncio.run(_pull_async("ads"))


@celery_app.task(name=TASK_NAMES["affiliate"])
def shopee_affiliate_pull() -> None:
    asyncio.run(_pull_async("affiliate"))
