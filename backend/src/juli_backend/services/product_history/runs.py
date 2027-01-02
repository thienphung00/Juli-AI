"""The product-history run record (b0102): one ``ops_audit_log`` row per daily run per shop.

A run that stores nothing is either quiet (nothing changed) or broken; the row tells them apart.
Same shape as the shop chain's ``system_shop_chain`` row: ``audit.SYSTEM_ACTOR``, no migration.
Writing a record never raises (it is logged); the run it describes is never held up by it.

``silent_shops`` is the read side for the freshness alert. A polled shop is flagged when a
recorded fan-out enqueued it more than :data:`GRACE_HOURS` ago and no run row followed
(``no_run``); when the latest run did not finish (its outcome: ``failed`` / ``timeout`` /
``skipped``); or when the latest finished run listed nothing or failed reads. Every polled shop is
flagged ``no_fanout`` when the fan-out recorded before the window but not inside it. Nothing is
judged before the first recorded fan-out (a fresh deploy) or for a shop no fan-out enqueued yet
(a shop just past its fast phase). A run that listed products and stored no snapshot is clean:
"no new snapshot" is not a signal.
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
SILENT_NO_FANOUT = "no_fanout"
#: The window the alert reads (run and fan-out rows newer than this many days).
WINDOW_DAYS = 2
#: A shop enqueued by a fan-out this long ago with no run row since is ``no_run``.
GRACE_HOURS = 6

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
    session_factory: SessionFactory,
    *,
    shops: int,
    enqueued: int,
    shop_ids: list[str] | None = None,
    at: datetime | None = None,
) -> bool:
    """Write the fan-out row (shops enumerated, daily runs enqueued and which); never raises."""
    from juli_backend.services.ops import audit

    try:
        async with session_factory() as session:
            await audit.record(
                session,
                audit.SYSTEM_ACTOR,
                FANOUT_ACTION,
                after={"shops": shops, "enqueued": enqueued, "shop_ids": list(shop_ids or [])},
                at=at,
            )
            await session.commit()
        return True
    except Exception as exc:
        logger.error(
            "product_history_fanout_record_failed", extra={"error_type": type(exc).__name__}
        )
        return False


def _after(row: OpsAuditLog) -> dict[str, Any]:
    return row.after if isinstance(row.after, dict) else {}


def _verdict(latest: OpsAuditLog | None, any_run: bool) -> str | None:
    """The latest non-locked run in the window: a run that did not finish is named by its
    outcome (its counts are zero, not "listed nothing"); a finished run is judged on its counts."""
    if latest is None:
        return SILENT_LOCKED if any_run else None
    after = _after(latest)
    outcome = after.get("outcome")
    if outcome != OUTCOME_RAN:
        return str(outcome or OUTCOME_FAILED)
    if not int(after.get("listed") or 0):
        return SILENT_LISTED_ZERO
    if int(after.get("failed") or 0) > 0:
        return SILENT_FAILED_READS
    return None


async def silent_shops(
    session: Any, shop_ids: list[uuid.UUID], *, now: datetime
) -> dict[uuid.UUID, str]:
    """``{shop: reason}`` for the polled ``shop_ids`` whose history run looks dead. Read-only."""
    from sqlalchemy import func

    from juli_backend.services.ops.access import ops_role

    if not shop_ids:
        return {}
    naive_now = now.replace(tzinfo=None)
    since = naive_now - timedelta(days=WINDOW_DAYS)
    async with ops_role(session):
        runs_in_window = list(
            (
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
        )
        fanouts = list(
            (
                await session.execute(
                    select(OpsAuditLog)
                    .where(OpsAuditLog.action == FANOUT_ACTION, OpsAuditLog.at >= since)
                    .order_by(OpsAuditLog.at)
                )
            ).scalars()
        )
        older_fanouts = await session.scalar(
            select(func.count())
            .select_from(OpsAuditLog)
            .where(OpsAuditLog.action == FANOUT_ACTION, OpsAuditLog.at < since)
        )
    if not fanouts:
        # recording live for the whole window yet no fan-out in it: the nightly step stopped
        return {shop: SILENT_NO_FANOUT for shop in shop_ids} if older_fanouts else {}
    latest: dict[uuid.UUID, OpsAuditLog] = {}
    last_run_at: dict[uuid.UUID, datetime] = {}
    for row in runs_in_window:
        if row.shop_id is None:
            continue
        last_run_at[row.shop_id] = row.at
        if _after(row).get("outcome") != OUTCOME_LOCKED:
            latest[row.shop_id] = row
    due = [f for f in fanouts if f.at <= naive_now - timedelta(hours=GRACE_HOURS)]
    enqueued_at: dict[uuid.UUID, datetime] = {}
    for fanout in due:  # ascending: the latest due fan-out that enqueued the shop wins
        for raw in _after(fanout).get("shop_ids") or []:
            try:
                enqueued_at[uuid.UUID(str(raw))] = fanout.at
            except ValueError:
                continue
    out: dict[uuid.UUID, str] = {}
    for shop_id in shop_ids:
        since_enqueue = enqueued_at.get(shop_id)
        if since_enqueue is not None and last_run_at.get(shop_id, since) < since_enqueue:
            out[shop_id] = SILENT_NO_RUN
            continue
        verdict = _verdict(latest.get(shop_id), shop_id in last_run_at)
        if verdict is not None:
            out[shop_id] = verdict
    return out


__all__ = [
    "FANOUT_ACTION",
    "GRACE_HOURS",
    "OUTCOME_FAILED",
    "OUTCOME_LOCKED",
    "OUTCOME_RAN",
    "OUTCOME_SKIPPED",
    "OUTCOME_TIMEOUT",
    "RUN_ACTION",
    "SILENT_FAILED_READS",
    "SILENT_LISTED_ZERO",
    "SILENT_LOCKED",
    "SILENT_NO_FANOUT",
    "SILENT_NO_RUN",
    "WINDOW_DAYS",
    "record_fanout",
    "record_run",
    "silent_shops",
]
