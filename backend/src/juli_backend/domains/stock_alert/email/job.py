"""The 07:00 GMT+7 stock e-mail (Part S): one per shop per local day, idempotent.

``run_shop`` (inside the shop's tenant scope; the caller commits):

1. settings: ``off`` (default) or the reviewer's sample shop -> nothing; ``preview`` -> the Ops
   address only; ``on`` -> every member (``recipients``), Ops in BCC for the first 14 days.
2. a ``shopee_stock_alert_sends`` row for (shop, local day) already exists -> nothing. The row is
   written BEFORE the mail goes out, so a second run (or a parallel one) can never send twice.
3. the day's alert comes from the domain (``facade.day.compute_day``): the chain's ``alerts``
   step marked it ready (``source`` "chain"), or this run computes it (``source`` "catchup": a
   shop with no compute that day is still checked) -> ``alert``, ``empty`` or ``no_read``.
4. the rows not in yesterday's e-mail first ("Mới hôm nay"), then the rest ("Đang sắp hết");
   a variation is listed every morning while it triggers.
5. one message per recipient (each carries their own unsubscribe link).

No SMTP host: the row is still written (the day is "done") and the job logs
``stock_alert_mail_not_configured``; nothing is sent.
"""

from __future__ import annotations

import logging
import uuid
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, date, datetime
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

import juli_backend.domains.stock_alert.facade as facade
from juli_backend.domains.stock_alert.email import links, recipients
from juli_backend.domains.stock_alert.email.compose import compose, row_line, row_title
from juli_backend.domains.stock_alert.email.mail import (
    StockMail,
    StockMailer,
    get_stock_mailer,
    send_all,
)
from juli_backend.domains.stock_alert.facade import ShopeeStockAlertSend
from juli_backend.facts import calendar as sale_calendar

logger = logging.getLogger(__name__)

SessionFactory = Callable[[], Any]


@dataclass(frozen=True)
class ShopRun:
    status: str
    kind: str | None = None
    rows: int = 0
    recipients: int = 0
    sent: int = 0
    source: str | None = None  # "chain" (computed by the chain today) | "catchup"


def _now() -> datetime:
    return datetime.now(UTC).replace(tzinfo=None)


async def _first_send_day(session: AsyncSession, shop_id: uuid.UUID) -> date | None:
    return await session.scalar(
        select(func.min(ShopeeStockAlertSend.local_date)).where(
            ShopeeStockAlertSend.shop_id == shop_id, ShopeeStockAlertSend.preview.is_(False)
        )
    )


async def _already_sent(session: AsyncSession, shop_id: uuid.UUID, day: date) -> bool:
    found = await session.scalar(
        select(ShopeeStockAlertSend.id).where(
            ShopeeStockAlertSend.shop_id == shop_id, ShopeeStockAlertSend.local_date == day
        )
    )
    return found is not None


async def run_shop(
    session: AsyncSession,
    shop_id: uuid.UUID,
    *,
    now: datetime | None = None,
    mailer: StockMailer | None = None,
) -> ShopRun:
    moment = (now or _now()).replace(tzinfo=None)
    today = facade.day.day_of(moment)
    conf = await facade.settings.load_settings(session, shop_id)
    if not conf.sends:
        return ShopRun("sample" if conf.sample else "off")
    if await _already_sent(session, shop_id, today):
        return ShopRun("already_sent")

    source = "chain" if await facade.day.ready_today(session, shop_id, today) else "catchup"
    alert = await facade.day.compute_day(session, shop_id, now=moment, conf=conf)
    assert alert.kind is not None  # a sending shop always has a kind
    kind = alert.kind
    rows = alert.rows
    previous = alert.previous
    read_at = alert.read_at
    deducted = alert.deducted_orders
    orders_through = alert.orders_through
    no_read_since = alert.no_read_since

    if conf.status == facade.settings.STATUS_PREVIEW:
        people: list[recipients.Recipient] = []
        bcc: tuple[str, ...] = ()
    else:
        people = await recipients.members(session, shop_id)
        first = await _first_send_day(session, shop_id)
        bcc = (
            (recipients.ops_email(),)
            if first is None or (today - first).days < recipients.OPS_BCC_DAYS
            else ()
        )
    fresh = alert.new_keys
    keys = [r.facts.key for r in rows]
    log_rows = [
        {
            "key": r.facts.key,
            "reason": r.reason,
            "new": r.facts.key in fresh,
            "title": row_title(r),
            "line": row_line(r),
        }
        for r in rows
    ]
    # the day's row first: a second or parallel run finds it and sends nothing
    try:
        async with session.begin_nested():
            session.add(
                ShopeeStockAlertSend(
                    shop_id=shop_id,
                    local_date=today,
                    kind=kind,
                    rows=log_rows,
                    recipients=len(people) or 1,
                    preview=conf.status == facade.settings.STATUS_PREVIEW,
                )
            )
            await session.flush()
    except IntegrityError:
        return ShopRun("already_sent")

    def mail_for(to: str, user_id: uuid.UUID | None, extra_bcc: tuple[str, ...]) -> StockMail:
        unsub = links.unsubscribe_url(shop_id, user_id) if user_id else links.open_url()
        c = compose(
            kind,
            rows,
            today=today,
            alert_days=conf.days,
            open_url=links.open_url(keys),
            unsubscribe_url=unsub,
            read_at=read_at,
            deducted_orders=deducted,
            no_read_since=no_read_since,
            previous_keys=previous,
            orders_through=orders_through,
        )
        return StockMail(to=to, subject=c.subject, text=c.text, html=c.html, bcc=extra_bcc)

    if conf.status == facade.settings.STATUS_PREVIEW:
        mails = [mail_for(recipients.ops_email(), None, ())]
    else:
        mails = [mail_for(p.email, p.user_id, bcc if i == 0 else ()) for i, p in enumerate(people)]
    mailer = mailer or get_stock_mailer()
    sent = await send_all(mailer, mails) if mails else 0
    logger.info(
        "stock_alert_shop_run",
        extra={
            "shop_id": str(shop_id),
            "kind": kind,
            "rows": len(rows),
            "recipients": len(mails),
            "sent": sent,
            "preview": conf.status == facade.settings.STATUS_PREVIEW,
            "source": source,
        },
    )
    return ShopRun("done", kind, len(rows), len(mails), sent, source)


@dataclass(frozen=True)
class RunSummary:
    shops: int = 0
    done: int = 0
    failed: int = 0


async def run_all(factory: SessionFactory, *, now: datetime | None = None) -> RunSummary:
    """Every Shopee shop whose stock e-mail is on or in preview; one session each."""
    from juli_backend.database.tenant_context import with_shop_scope
    from juli_backend.services.ops.overview import list_shops

    async with factory() as session:
        # R1-S1: the forecast's sale days come from the table as read now, in this process
        await sale_calendar.refresh(session, force=True)
        shop_ids = [s.shop_id for s in await list_shops(session) if s.platform == "shopee"]
    done = failed = 0
    for shop_id in shop_ids:
        try:
            async with factory() as session:
                async with with_shop_scope(session, shop_id):
                    result = await run_shop(session, shop_id, now=now)
                    await session.commit()
            done += result.status == "done"
        except Exception as exc:  # type only: a message can carry client values
            failed += 1
            logger.error(
                "stock_alert_shop_failed",
                extra={"shop_id": str(shop_id), "error_type": type(exc).__name__},
            )
    return RunSummary(len(shop_ids), done, failed)


__all__ = ["RunSummary", "ShopRun", "run_all", "run_shop"]
