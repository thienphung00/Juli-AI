"""Celery task: copy legacy cards and plans into ``decision_cards`` / ``decision_plans`` (ETL-R5).

``juli_backend.decisions_backfill`` (default queue), off the beat (D684 rule 4: the per-shop
chain's Shopee ``cards`` step runs the same backfill for its shop). Registered for a manual
run over every Shopee shop and so the job guards (dry run, A3 reach) cover it:

- with a shop id: that one shop;
- without: every Shopee shop of the Ops listing.

Idempotent. A failed shop is logged by type and left on the legacy read; it never raises out.
"""

from __future__ import annotations

import asyncio
import uuid
from typing import Any

from juli_backend.domains.decisions import facade as decisions
from juli_backend.workers.celery_app import celery_app
from juli_backend.workers.tasks.database import get_async_database_url

DECISIONS_BACKFILL_TASK = "juli_backend.decisions_backfill"


@celery_app.task(name=DECISIONS_BACKFILL_TASK)
def decisions_backfill(shop_id: str | None = None, dry_run: bool = False) -> dict[str, Any]:
    from juli_backend.database.database import ensure_worker_session_factory

    factory = ensure_worker_session_factory(get_async_database_url())
    if shop_id is None:
        return decisions.jobs.summary_json(
            asyncio.run(decisions.jobs.run_all(factory, dry_run=dry_run))
        )
    try:
        got = asyncio.run(decisions.jobs.run_shop(factory, uuid.UUID(shop_id), dry_run=dry_run))
    except Exception as exc:  # type only: a message can carry client values
        decisions.jobs.logger.error(
            "decisions_backfill_shop_failed",
            extra={"shop_id": shop_id, "error_type": type(exc).__name__},
        )
        return {"status": "failed", "failed": 1}
    return {
        "status": "done",
        "cards": got.cards,
        "plans": got.plans,
        "shared_keys": got.shared_keys,
        "by_status": dict(sorted(got.by_status.items())),
        "switched": got.switched,
    }


__all__ = ["DECISIONS_BACKFILL_TASK", "decisions_backfill"]
