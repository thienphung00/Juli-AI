"""The stock alert's day for one shop: computed here, sent by ``email/`` (ETL-M8, D461).

``compute_day`` reads the variations' facts, stores the "Theo dõi" defaults, and picks the eligible
tracked variations that trigger (``alert`` / ``empty`` / ``no_read``, the new ones first). It sends
and writes nothing but those defaults. The per-shop chain runs it in its ``alerts`` step and marks
the day ready (``mark_ready``); the 07:00 GMT+7 sender asks ``ready_today`` and computes the day
itself when the chain did not (a shop with no compute that day is still checked).
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from juli_backend.domains.stock_alert.models.stock_alert import (
    KIND_ALERT,
    KIND_EMPTY,
    KIND_NO_READ,
    ShopeeStockAlertSend,
)
from juli_backend.domains.stock_alert.services import data, settings
from juli_backend.domains.stock_alert.services import stock_basis as sb
from juli_backend.domains.stock_alert.services.eligibility import (
    AlertRow,
    alerts,
    is_eligible,
    split_new,
)

#: the Ops audit action of "this shop's alert day was computed" (read by ``ready_today``)
READY_ACTION = "system_stock_alert_ready"
_VN = timedelta(hours=7)


@dataclass(frozen=True)
class DayAlert:
    """One shop's alert day. ``rows`` is the e-mail's order: new today first, then the rest."""

    day: date
    conf: settings.ShopSettings
    kind: str | None = None
    rows: list[AlertRow] = field(default_factory=list)
    new_keys: frozenset[str] = frozenset()
    previous: set[str] | None = None
    read_at: datetime | None = None
    deducted_orders: int = 0
    orders_through: date | None = None
    no_read_since: date | None = None

    @property
    def sends(self) -> bool:
        return self.conf.sends


def day_of(moment: datetime) -> date:
    """The GMT+7 local day of a moment (naive moments are UTC)."""
    if moment.tzinfo is not None:
        moment = moment.astimezone(UTC).replace(tzinfo=None)
    return sb.local_day(moment)


async def previous_keys(session: AsyncSession, shop_id: uuid.UUID, today: date) -> set[str] | None:
    """The variations listed in yesterday's e-mail; None when nothing went out yesterday."""
    row = await session.scalar(
        select(ShopeeStockAlertSend).where(
            ShopeeStockAlertSend.shop_id == shop_id,
            ShopeeStockAlertSend.local_date == today - timedelta(days=1),
        )
    )
    if row is None:
        return None
    return {str(r.get("key")) for r in row.rows or [] if isinstance(r, dict) and r.get("key")}


async def compute_day(
    session: AsyncSession,
    shop_id: uuid.UUID,
    *,
    now: datetime,
    conf: settings.ShopSettings | None = None,
) -> DayAlert:
    """The shop's alert day at ``now`` (naive UTC). Inside the shop's tenant scope; no commit."""
    moment = now.replace(tzinfo=None)
    today = sb.local_day(moment)
    conf = conf or await settings.load_settings(session, shop_id)
    if not conf.sends:
        return DayAlert(today, conf)
    states, _catalog = await data.load_states(session, shop_id, today, moment)
    eligible = {s.facts.key for s in states if s.stock is not None and is_eligible(s.facts, today)}
    tracked_map = await settings.sync_defaults(
        session, shop_id, [s.facts.key for s in states], eligible, now=moment
    )
    usable = [s for s in states if s.stock is not None]
    rows = (
        alerts(
            [s.facts for s in usable],
            today,
            alert_days=conf.days,
            tracked={k for k, on in tracked_map.items() if on},
        )
        if usable
        else []
    )
    kind = KIND_NO_READ if not usable else (KIND_ALERT if rows else KIND_EMPTY)
    read_at: datetime | None = None
    deducted = 0
    if usable:
        newest = max(usable, key=lambda s: s.stock.read_at if s.stock else datetime.min)
        read_at = newest.stock.read_at if newest.stock else None
        deducted = max((s.stock.deducted_orders for s in usable if s.stock), default=0)
    orders_through = max(
        (s.facts.orders_through for s in states if s.facts.orders_through is not None),
        default=None,
    )
    reads = [s.last_read_at for s in states if s.last_read_at is not None]
    no_read_since = sb.local_day(max(reads)) if reads else today
    previous = await previous_keys(session, shop_id, today)
    new, ongoing = split_new(rows, previous)
    return DayAlert(
        day=today,
        conf=conf,
        kind=kind,
        rows=[*new, *ongoing],
        new_keys=frozenset(r.facts.key for r in new),
        previous=previous,
        read_at=read_at,
        deducted_orders=deducted,
        orders_through=orders_through,
        no_read_since=no_read_since,
    )


async def mark_ready(
    session: AsyncSession, shop_id: uuid.UUID, alert: DayAlert, *, at: datetime
) -> None:
    """Record, in the Ops audit log, that the chain computed this shop's day (no commit)."""
    from juli_backend.services.ops import audit

    await audit.record(
        session,
        audit.SYSTEM_ACTOR,
        READY_ACTION,
        shop_id=shop_id,
        after={"day": alert.day.isoformat(), "kind": alert.kind, "rows": len(alert.rows)},
        at=at.astimezone(UTC).replace(tzinfo=None) if at.tzinfo else at,
    )


async def ready_today(session: AsyncSession, shop_id: uuid.UUID, day: date) -> bool:
    """True when the chain marked this shop's GMT+7 day ``day`` computed."""
    from juli_backend.models.ops import OpsAuditLog
    from juli_backend.services.ops.access import ops_role

    since = datetime.combine(day, datetime.min.time()) - _VN
    async with ops_role(session):
        found = await session.scalar(
            select(OpsAuditLog.id).where(
                OpsAuditLog.action == READY_ACTION,
                OpsAuditLog.shop_id == shop_id,
                OpsAuditLog.at >= since,
                OpsAuditLog.at < since + timedelta(days=1),
            )
        )
    return found is not None


__all__ = ["DayAlert", "READY_ACTION", "compute_day", "day_of", "mark_ready", "ready_today"]
