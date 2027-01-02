"""The product-history run record (b0102): one ``ops_audit_log`` row per daily run per shop.

A run that stores nothing is either quiet (nothing changed) or broken; the row tells them apart.
Same shape as the shop chain's ``system_shop_chain`` row: ``audit.SYSTEM_ACTOR``, no migration.
Writing a record never raises (it is logged); the run it describes is never held up by it.

``silent_shops`` is the read side for the freshness alert: a polled shop with no run in
:data:`WINDOW_DAYS` days, or whose latest run listed nothing or failed reads. A run that listed
products and stored no snapshot is clean: "no new snapshot" is not a signal.
"""

from __future__ import annotations

import logging
import uuid
from collections.abc import Callable
from datetime import datetime, timedelta
from typing import Any

from sqlalchemy import select

from juli_backend.models.ops import OpsAuditLog

logger = logging.getLogger(__name__)

RUN_ACTION = "system_product_history_run"
FANOUT_ACTION = "system_product_history_fanout"

OUTCOME_RAN = "ran"
OUTCOME_SKIPPED = "skipped"
OUTCOME_LOCKED = "locked"
OUTCOME_TIMEOUT = "timeout"
OUTCOME_FAILED = "failed"

SILENT_NO_RUN = "no_run"
SILENT_LISTED_ZERO = "listed_zero"
SILENT_FAILED_READS = "failed_reads"
SILENT_LOCKED = "locked"
#: A polled shop with no recorded run in this many days is flagged.
WINDOW_DAYS = 2

_COUNTS = ("listed", "to_read", "read", "failed", "snapshots", "deferred")

SessionFactory = Callable[[], Any]


async def record_run(
    session_factory: SessionFactory,
    shop_id: uuid.UUID | str,
    *,
    outcome: str,
    reason: str | None = None,
    products: dict[str, Any] | None = None,
    at: datetime | None = None,
) -> bool:
    """Write the shop's run row; ``False`` (logged) when it could not be written."""
    from juli_backend.services.ops import audit

    counts = {key: int((products or {}).get(key) or 0) for key in _COUNTS}
    try:
        async with session_factory() as session:
            await audit.record(
                session,
                audit.SYSTEM_ACTOR,
                RUN_ACTION,
                shop_id=uuid.UUID(str(shop_id)),
                after={"outcome": outcome, "reason": reason, **counts},
                at=at,
            )
            await session.commit()
        return True
    except Exception as exc:
        logger.error(
            "product_history_run_record_failed",
            extra={"shop_id": str(shop_id), "error_type": type(exc).__name__},
        )
        return False


async def record_fanout(
    session_factory: SessionFactory, *, shops: int, enqueued: int, at: datetime | None = None
) -> bool:
    """Write the fan-out row (shops enumerated, daily runs enqueued); never raises."""
    from juli_backend.services.ops import audit

    try:
        async with session_factory() as session:
            await audit.record(
                session,
                audit.SYSTEM_ACTOR,
                FANOUT_ACTION,
                after={"shops": shops, "enqueued": enqueued},
                at=at,
            )
            await session.commit()
        return True
    except Exception as exc:
        logger.error(
            "product_history_fanout_record_failed", extra={"error_type": type(exc).__name__}
        )
        return False


def _verdict(latest: OpsAuditLog | None, any_run: bool) -> str | None:
    if latest is None:
        return SILENT_LOCKED if any_run else SILENT_NO_RUN
    after = latest.after if isinstance(latest.after, dict) else {}
    if not int(after.get("listed") or 0):
        return SILENT_LISTED_ZERO
    if int(after.get("failed") or 0) > 0:
        return SILENT_FAILED_READS
    return None


async def silent_shops(
    session: Any, shop_ids: list[uuid.UUID], *, now: datetime
) -> dict[uuid.UUID, str]:
    """``{shop: reason}`` for the polled ``shop_ids`` whose history run looks dead. Read-only."""
    from juli_backend.services.ops.access import ops_role

    if not shop_ids:
        return {}
    since = now.replace(tzinfo=None) - timedelta(days=WINDOW_DAYS)
    async with ops_role(session):
        rows = (
            await session.execute(
                select(OpsAuditLog)
                .where(
                    OpsAuditLog.action == RUN_ACTION,
                    OpsAuditLog.shop_id.in_(shop_ids),
                    OpsAuditLog.at >= since,
                )
                .order_by(OpsAuditLog.at)
            )
        ).scalars()
        recent = list(rows)
    latest: dict[uuid.UUID, OpsAuditLog] = {}
    seen: set[uuid.UUID] = set()
    for row in recent:
        if row.shop_id is None:
            continue
        seen.add(row.shop_id)
        after = row.after if isinstance(row.after, dict) else {}
        if after.get("outcome") != OUTCOME_LOCKED:
            latest[row.shop_id] = row
    out: dict[uuid.UUID, str] = {}
    for shop_id in shop_ids:
        verdict = _verdict(latest.get(shop_id), shop_id in seen)
        if verdict is not None:
            out[shop_id] = verdict
    return out


__all__ = [
    "FANOUT_ACTION",
    "OUTCOME_FAILED",
    "OUTCOME_LOCKED",
    "OUTCOME_RAN",
    "OUTCOME_SKIPPED",
    "OUTCOME_TIMEOUT",
    "RUN_ACTION",
    "SILENT_FAILED_READS",
    "SILENT_LISTED_ZERO",
    "SILENT_LOCKED",
    "SILENT_NO_RUN",
    "WINDOW_DAYS",
    "record_fanout",
    "record_run",
    "silent_shops",
]
