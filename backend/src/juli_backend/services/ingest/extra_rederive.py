"""Re-derive wiped ``extra`` keys from the raw payloads (t6a, batch-1227-connector-0357).

Before the key-by-key merge for every stream (S1 ruling 2026-12-30), a later equal-rank post that
did not state a key replaced the stored ``extra`` whole: Connector 0.3.46 wiped the day totals'
``cancelled_*`` / ``returned_*`` (owner rule 2026-12-28: an absent key means "not stated"; keep
the earlier stated figure). The raw copies (``ingest_raw_payloads``, append-only, D436) still hold
those keys.

This job walks a shop's raw payloads of :data:`REDERIVE_DATASETS` received in the last
:data:`REDERIVE_DAYS` days (best rank, then newest capture first) and hands them to
``gateway.reapply_missing_extra``, which re-applies, for every stored row whose ``extra`` lacks an
audited key (:data:`REDERIVE_KEY_PREFIXES`) a raw row states, just those keys through the
gateway's own upsert (``merge_extra``) and write guards, so the rank rules hold:

- only a raw that never wins is re-applied: a LOWER rank, or the SAME rank with a strictly OLDER
  capture. Its post only adds the keys the stored ``extra`` lacks; every other column (provenance
  and KPI figures) stays the stored row's (``rank_guard.ranked_value`` / ``equal_rank_older``).
  An equal-rank raw of the same or a newer capture, or a higher-ranked one, is skipped;
- the posted row carries no KPI value (None keeps the stored one) and only the missing keys;
- an all-zero Connector capture the gateway refused is never re-applied (verifier MED-1);
- idempotent: once the keys are back, a second run finds nothing to add.

The raw is never edited. Triggered by the nightly catch-up's gold step (``jobs/shop_chain.py``),
before the shop's gold rebuild, only once the owner turns :data:`ENV_FLAG` on (S1, D684); the
chain rebuilds the restored days. Logs carry counts only.
"""

from __future__ import annotations

import logging
import os
import uuid
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta
from typing import Any

from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession

from juli_backend.services.ingest import gateway

logger = logging.getLogger(__name__)

#: S1 (D684): the first real heal writes to prod, so it waits for the owner's own approval. The
#: nightly catch-up calls the re-derive only when ``EXTRA_REDERIVE_ENABLED`` is set true; unset
#: (the default) it logs one line and does what base did. The dry run reports either way.
ENV_FLAG = "EXTRA_REDERIVE_ENABLED"
_TRUTHY = frozenset({"1", "true", "yes", "on"})

#: How far back (raw ``received_at``) a run reads. Covers the 0.3.46 days (12-17..12-20) for a
#: deploy up to late January; a nightly run costs one raw read per shop. The job retires once the
#: LIVE check shows 12-17..12-20 healed on client shop A (coordinator 2026-12-30; a ledger item
#: tracks the retirement).
REDERIVE_DAYS = 45
#: Raw payloads loaded per read (a period post can hold hundreds of rows).
RAW_BATCH = 20

#: Verifier MED-2: the re-derive restores the audited wipe only, the t6c audit's finding (0.3.46
#: dropped the day totals' cancelled / returned figures): these datasets, and the ``extra`` keys
#: starting with these prefixes. A key a release dropped on purpose stays dropped.
REDERIVE_DATASETS = frozenset({"shop_overview", "shop_overview_period"})
REDERIVE_KEY_PREFIXES = ("cancelled_", "returned_")


def enabled() -> bool:
    """Whether the owner turned the nightly re-derive on (``EXTRA_REDERIVE_ENABLED``). Unset or
    any non-truthy value: off (fail safe: a forgotten variable never writes)."""
    return os.environ.get(ENV_FLAG, "").strip().lower() in _TRUTHY


def restorable_key(key: str) -> bool:
    """A key of the audited wipe (:data:`REDERIVE_KEY_PREFIXES`)."""
    return key.startswith(REDERIVE_KEY_PREFIXES)


@dataclass
class RederiveResult:
    """What one shop's run restored: rows changed, and the calendar days of the daily rows."""

    rows: int = 0
    days: set[date] = field(default_factory=set)
    #: the ``extra`` keys restored (or, in a dry run, that would be)
    keys: int = 0
    #: their names (the dry-run note prints them; names only, never a value)
    key_names: set[str] = field(default_factory=set)
    skipped_raw: int = 0


async def _walk(
    session: AsyncSession,
    shop_id: uuid.UUID,
    *,
    today: date,
    platform: str,
    apply: bool,
) -> RederiveResult:
    """Walk the shop's raws (best rank, then newest capture first) in batches; the gateway
    re-applies each batch's missing keys."""
    out = RederiveResult()
    since = datetime.combine(today - timedelta(days=REDERIVE_DAYS), datetime.min.time())
    ids = await gateway.metric_raw_ids(
        session, shop_id, platform=platform, datasets=REDERIVE_DATASETS, since=since
    )
    claimed: dict[tuple[Any, ...], set[str]] = {}
    for start in range(0, len(ids), RAW_BATCH):
        done = await gateway.reapply_missing_extra(
            session,
            ids[start : start + RAW_BATCH],
            keep_key=restorable_key,
            claimed=claimed,
            apply=apply,
        )
        out.skipped_raw += done.skipped_raw
        out.rows += len(done.values)
        for value in done.values:
            out.keys += len(value["extra"])
            out.key_names.update(value["extra"])
            if "day" in value:
                out.days.add(value["day"])
    return out


async def plan_detail(
    session: AsyncSession, shop_id: uuid.UUID, *, today: date, platform: str = "shopee"
) -> RederiveResult:
    """Read-only: the rows, days and keys a run would restore (the dry-run read path)."""
    return await _walk(session, shop_id, today=today, platform=platform, apply=False)


async def plan_shop(
    session: AsyncSession, shop_id: uuid.UUID, *, today: date, platform: str = "shopee"
) -> int:
    """Read-only: the rows a run would restore."""
    return (await plan_detail(session, shop_id, today=today, platform=platform)).rows


async def rederive_shop(
    session: AsyncSession, shop_id: uuid.UUID, *, today: date, platform: str = "shopee"
) -> RederiveResult:
    """Restore one shop's wiped ``extra`` keys (no commit: the caller's session)."""
    return await _walk(session, shop_id, today=today, platform=platform, apply=True)


async def run_shop(
    factory: Callable[[], Any], shop_id: uuid.UUID, *, now: datetime
) -> RederiveResult:
    """The chain's run for one shop: one session, the restore, one commit. The caller (the
    catch-up's gold step) rebuilds the restored days: ingest calls no level above it (ETL-R2). A
    failed restore is logged and rolled back; it never stops the catch-up's own gold rebuild
    (G-NOBLOCK). Logs counts and types only."""
    from juli_backend.database.tenant_context import with_shop_scope

    today = (now.astimezone(UTC) + gateway.PLATFORM_UTC_OFFSET).date()
    try:
        async with factory() as session:
            async with with_shop_scope(session, shop_id):
                done = await rederive_shop(session, shop_id, today=today)
                await session.commit()
    except _FAILURES as exc:
        # type only: a message can carry client values
        logger.error(
            "extra_rederive_failed",
            extra={"shop_id": str(shop_id), "error_type": type(exc).__name__},
        )
        return RederiveResult()
    logger.info(
        "extra_rederive_done",
        extra={
            "shop_id": str(shop_id),
            "rows": done.rows,
            "days": len(done.days),
            "skipped_raw": done.skipped_raw,
        },
    )
    return done


_FAILURES = (SQLAlchemyError, RuntimeError, ArithmeticError, LookupError, TypeError, ValueError)


__all__ = [
    "ENV_FLAG",
    "RAW_BATCH",
    "REDERIVE_DATASETS",
    "REDERIVE_DAYS",
    "REDERIVE_KEY_PREFIXES",
    "RederiveResult",
    "enabled",
    "plan_detail",
    "plan_shop",
    "rederive_shop",
    "restorable_key",
    "run_shop",
]
