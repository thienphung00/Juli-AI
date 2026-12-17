"""R2-4 (batch 9 round 2, D417): ONE reader computer per shop per GMT+7 day.

The Connector's 800-request daily budget lives in each computer's browser storage, so every paired
computer of a shop could spend a full budget on the same day. The read-days call
(``GET /v1/connector/shopee/read-days``, asked before every read pass) now hands the day's reads to
ONE ingest token, held in ``shopee_connector_state`` (migration 151):

- The first Connector >= 0.3.42 that asks on a GMT+7 day takes the day (one conditional UPDATE: a
  second asker at the same moment finds the day taken). The holder keeps it on each ask.
- Every other v2 caller (>= 0.3.38) of a day someone holds gets ``skip_reads`` (0.3.42 sends no
  reader request; fills and their read-backs still run) and the ``standby`` role an older v2
  Connector already obeys. A Connector older than 0.3.42 never takes the day itself.
- The day passes to the asking token when the holder's token was revoked or superseded (rotated),
  or the holder has shown no sign of life (read-days ask, poll heartbeat or run report) for
  :data:`READ_LEASE_SILENT`. The next GMT+7 day is a new lease: whoever asks first.
- The shop total stays inside one budget: the holder is told the requests the shop's OTHER
  computers reported today (``others_used``, from their run reports) and reads only what is left.

Never blocks: a database error leaves the answer as it was before this lease (logged
``connector_read_lease_unavailable``).
"""

from __future__ import annotations

import logging
import uuid
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from typing import Any

from sqlalchemy import and_, or_, select, update
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession

from juli_backend.models.ingest import IngestToken
from juli_backend.models.shopee_connector import ShopeeConnectorState, ShopeeConnectorTokenState
from juli_backend.services.ingest import min_version

logger = logging.getLogger(__name__)

#: The holder hands the day on after this long without a sign of life. The Connector polls (heart
#: beat) every ~3 min while its browser runs, so 3 h of silence means the computer sleeps or the
#: browser is closed (the same reading as D401's ``PRIMARY_HANDOFF``). The read passes are 7 h
#: apart (06:35 -> 13:35 -> 20:35, the 0.3.42 evening pass), so a holder that went to sleep after
#: one pass hands the next one to a live computer, while a pass that runs long (a run lasts at most
#: 3 h and keeps beating) never loses its day mid-run.
READ_LEASE_SILENT = timedelta(hours=3)
#: The Connector's daily request budget (the Connector's core `config.ts`
#: ``DAILY_REQUEST_BUDGET``, D417: not lifted). Only bounds ``others_used``.
DAILY_REQUEST_BUDGET = 800
_VN = timedelta(hours=7)


@dataclass(frozen=True)
class ReadLease:
    #: the asking token reads today
    reads: bool
    holder: uuid.UUID
    #: requests the shop's other computers reported today (0 .. DAILY_REQUEST_BUDGET)
    others_used: int = 0
    #: aware UTC: when a silent holder would hand the day on (``None`` for the holder)
    moves_at: datetime | None = None
    #: why the day changed hands in this call (``None``: it did not)
    moved: str | None = None


def takes_lease(connector_version: str | None) -> bool:
    """A Connector that takes and obeys the read lease (>= 0.3.42)."""
    return min_version.at_least(connector_version, min_version.VERSION_0_3_42)


def vn_day(moment: datetime) -> date:
    naive = moment.astimezone(UTC).replace(tzinfo=None) if moment.tzinfo else moment
    return (naive + _VN).date()


def others_used(
    reports: dict[str, list[tuple[datetime, dict[str, Any]]]], caller: str, day: date
) -> int:
    """The requests the shop's other computers spent on ``day`` (GMT+7): per computer the largest
    ``budget.used`` of its run reports of that day (contract 6.3; the counter only grows within a
    day)."""
    total = 0
    for token, entries in reports.items():
        if token == caller:
            continue
        used = 0
        for _at, after in entries:
            if after.get("day") != day.isoformat():
                continue
            budget = after.get("budget") if isinstance(after, dict) else None
            value = budget.get("used") if isinstance(budget, dict) else None
            if isinstance(value, int) and not isinstance(value, bool) and value > used:
                used = value
        total += min(used, DAILY_REQUEST_BUDGET)
    return min(total, DAILY_REQUEST_BUDGET)


async def _ensure_row(session: AsyncSession, shop_id: uuid.UUID) -> None:
    from juli_backend.services.ingest.gateway import _insert

    insert = _insert(session)
    await session.execute(
        insert(ShopeeConnectorState)
        .values(shop_id=shop_id)
        .on_conflict_do_nothing(index_elements=["shop_id"])
    )


async def _take(
    session: AsyncSession,
    shop_id: uuid.UUID,
    token_id: uuid.UUID,
    day: date,
    stamp: datetime,
    *,
    only_from: uuid.UUID | None = None,
) -> bool:
    """One conditional UPDATE: the day is free (no lease of ``day``), already the caller's, or
    (``only_from``) still held by the holder being replaced. True when the caller holds it."""
    state = ShopeeConnectorState
    if only_from is None:
        free = or_(
            state.read_lease_day.is_(None),
            state.read_lease_day != day,
            state.read_lease_token_id == token_id,
        )
    else:
        free = and_(state.read_lease_day == day, state.read_lease_token_id == only_from)
    result = await session.execute(
        update(state)
        .where(state.shop_id == shop_id, free)
        .values(read_lease_token_id=token_id, read_lease_day=day, read_lease_seen_at=stamp)
        .returning(state.read_lease_token_id)
        .execution_options(synchronize_session=False)
    )
    return result.scalar_one_or_none() == token_id


async def release_on_pairing(
    session: AsyncSession, *, shop_id: uuid.UUID, new_token_id: uuid.UUID
) -> None:
    """R0-lease-stale-token: a new pairing frees the shop's read lease held by another token.

    Pairing is the seller's own act on the computer they want to read from; an old install (a
    different install id, so not superseded) must not keep the day for 3 h. The next asker takes
    the day as on a free day (``_take``). No row, or the lease already the new token's: nothing."""
    state = ShopeeConnectorState
    result = await session.execute(
        update(state)
        .where(
            state.shop_id == shop_id,
            state.read_lease_token_id.is_not(None),
            state.read_lease_token_id != new_token_id,
        )
        .values(read_lease_token_id=None, read_lease_day=None, read_lease_seen_at=None)
        .returning(state.shop_id)
        .execution_options(synchronize_session=False)
    )
    if result.scalar_one_or_none() is not None:
        logger.info(
            "connector_read_lease_released",
            extra={"shop_id": str(shop_id), "reason": "pairing", "token_id": str(new_token_id)},
        )


async def _holder_gone(
    session: AsyncSession, holder: uuid.UUID, seen_at: datetime | None, stamp: datetime
) -> tuple[str | None, datetime | None]:
    """(why the holder no longer holds the day, or ``None``; when its silence would end it)."""
    token = (
        await session.execute(
            select(IngestToken.revoked_at, IngestToken.superseded_at).where(
                IngestToken.id == holder
            )
        )
    ).one_or_none()
    if token is None or token.revoked_at is not None:
        return "revoked", None
    if token.superseded_at is not None:
        return "superseded", None
    beat = (
        await session.execute(
            select(
                ShopeeConnectorTokenState.heartbeat_at, ShopeeConnectorTokenState.reader_blocks_at
            ).where(ShopeeConnectorTokenState.token_id == holder)
        )
    ).one_or_none()
    signs = [seen_at, *(beat or ())]
    last = max((s for s in signs if s is not None), default=None)
    if last is None or stamp - last > READ_LEASE_SILENT:
        return "silent", None
    return None, (last + READ_LEASE_SILENT).replace(tzinfo=UTC)


async def read_lease(
    session: AsyncSession,
    *,
    shop_id: uuid.UUID,
    token_id: uuid.UUID,
    now: datetime,
    connector_version: str | None,
    reports: dict[str, list[tuple[datetime, dict[str, Any]]]] | None = None,
) -> ReadLease | None:
    """The day's read lease for the asking token (see the module doc). ``None``: no lease applies
    (an older Connector on a day nobody holds) or the store could not answer; the caller then
    answers as before."""
    try:
        async with session.begin_nested():
            return await _decide(
                session,
                shop_id=shop_id,
                token_id=token_id,
                now=now,
                taker=takes_lease(connector_version),
                reports=reports or {},
            )
    except SQLAlchemyError as exc:
        logger.warning(
            "connector_read_lease_unavailable",
            extra={"shop_id": str(shop_id), "error_type": type(exc).__name__},
        )
        return None


async def _decide(
    session: AsyncSession,
    *,
    shop_id: uuid.UUID,
    token_id: uuid.UUID,
    now: datetime,
    taker: bool,
    reports: dict[str, list[tuple[datetime, dict[str, Any]]]],
) -> ReadLease | None:
    stamp = now.astimezone(UTC).replace(tzinfo=None) if now.tzinfo else now
    day = vn_day(stamp)
    caller = str(token_id)
    if taker:
        await _ensure_row(session, shop_id)
        if await _take(session, shop_id, token_id, day, stamp):
            return ReadLease(True, token_id, others_used(reports, caller, day))
    row = (
        await session.execute(
            select(
                ShopeeConnectorState.read_lease_token_id,
                ShopeeConnectorState.read_lease_day,
                ShopeeConnectorState.read_lease_seen_at,
            ).where(ShopeeConnectorState.shop_id == shop_id)
        )
    ).one_or_none()
    if row is None or row.read_lease_day != day or row.read_lease_token_id is None:
        return None  # an older Connector on a day nobody holds: as before
    holder = row.read_lease_token_id
    if holder == token_id:
        return ReadLease(True, holder, others_used(reports, caller, day))
    why, moves_at = await _holder_gone(session, holder, row.read_lease_seen_at, stamp)
    if (
        why is not None
        and taker
        and await _take(session, shop_id, token_id, day, stamp, only_from=holder)
    ):
        logger.info(
            "connector_read_lease_moved",
            extra={
                "shop_id": str(shop_id),
                "from_token": str(holder),
                "to_token": caller,
                "reason": why,
            },
        )
        return ReadLease(True, token_id, others_used(reports, caller, day), moved=why)
    return ReadLease(False, holder, moves_at=moves_at)


def apply(answer: dict[str, Any], lease: ReadLease) -> dict[str, Any]:
    """The read-days answer for a caller under ``lease``. The holder's answer gains
    ``others_used``; any other caller gets no day and no ref, ``skip_reads``, and the ``standby``
    role with ``takeover_at`` = when a silent holder would hand the day on (an older v2
    Connector sleeps until then)."""
    out = dict(answer)
    if lease.reads:
        out["skip_reads"] = False
        out["others_used"] = lease.others_used
        return out
    out["skip_reads"] = True
    out["role"] = "standby"
    out["takeover_at"] = lease.moves_at.isoformat() if lease.moves_at else None
    out["datasets"] = {}
    out.pop("unsettled_orders", None)
    out.pop("skip_readers", None)
    return out
