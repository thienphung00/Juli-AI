"""Celery: a notice for every Shopee grant ending within 7 days (spec v3 §6.3 row 8).

``juli_backend.shopee_grant_expiry_notice`` (queue ``credentials``, daily 01:00 UTC = 08:00 VN):
for each ACTIVE grant of every app whose ``grant_expires_at`` falls in the next 7 days, one
notice naming the app and the end date (dd/mm/yyyy, VN time). Once per grant per VN day: a
ledger (Redis ``SET NX`` with a 2-day TTL when ``REDIS_URL`` is set; in memory otherwise)
drops a second run's repeat.

Delivery in this slice is one structured log event per notice (``shopee_grant_expiry_notice``,
coordinator 2026-12-19); the seller sees the same fact as ``expires_soon`` on
``/v1/auth/shopee/status``. A seller-facing notice is a follow-up item. A grant whose end is
unknown (NULL) is never noticed: unknown is not "soon".
"""

from __future__ import annotations

import asyncio
import logging
import os
import uuid
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Protocol

from sqlalchemy.ext.asyncio import AsyncSession

from juli_backend.core.security import shopee_credential_refresh as refresh
from juli_backend.integrations.shopee.apps import REGISTRY
from juli_backend.repositories._base import utc_now_naive
from juli_backend.workers.celery_app import celery_app
from juli_backend.workers.tasks.database import get_async_database_url

logger = logging.getLogger(__name__)

SHOPEE_EXPIRY_NOTICE_TASK = "juli_backend.shopee_grant_expiry_notice"
NOTICE_WINDOW = timedelta(days=7)
VN_OFFSET = timedelta(hours=7)
_LEDGER_TTL_SECONDS = 2 * 24 * 3600


class NoticeLedger(Protocol):
    def first_today(self, grant_id: uuid.UUID, vn_date: str) -> bool:
        """``True`` the first time (grant, VN date) is seen, ``False`` after."""
        ...


class InMemoryNoticeLedger:
    def __init__(self) -> None:
        self._seen: set[tuple[uuid.UUID, str]] = set()

    def first_today(self, grant_id: uuid.UUID, vn_date: str) -> bool:
        key = (grant_id, vn_date)
        if key in self._seen:
            return False
        self._seen.add(key)
        return True


class RedisNoticeLedger:
    def __init__(self, client) -> None:
        self._client = client

    def first_today(self, grant_id: uuid.UUID, vn_date: str) -> bool:
        key = f"shopee_grant_expiry_notice:{grant_id}:{vn_date}"
        return bool(self._client.set(key, "1", nx=True, ex=_LEDGER_TTL_SECONDS))


@dataclass(frozen=True)
class ExpiryNotice:
    grant_id: uuid.UUID
    shop_id: uuid.UUID
    app: str
    app_label: str
    expires_on: str
    text: str


def vn_date(at: datetime) -> str:
    """A naive-UTC instant as dd/mm/yyyy in Vietnam (UTC+7)."""
    return (at + VN_OFFSET).strftime("%d/%m/%Y")


async def run_expiry_notice_cycle(
    session: AsyncSession, *, ledger: NoticeLedger, now: datetime | None = None
) -> list[ExpiryNotice]:
    reference = now or utc_now_naive()
    today = vn_date(reference)
    notices = []
    for grant in await refresh.list_active_grants(session):
        end = grant.grant_expires_at
        if end is None or not (reference < end <= reference + NOTICE_WINDOW):
            continue
        if not ledger.first_today(grant.grant_id, today):
            continue
        label = REGISTRY[grant.app].label_vi
        expires_on = vn_date(end)
        notice = ExpiryNotice(
            grant_id=grant.grant_id,
            shop_id=grant.shop_id,
            app=grant.app,
            app_label=label,
            expires_on=expires_on,
            text=(
                f"Kết nối Shopee ({label}) hết hạn ngày {expires_on}. "
                "Vào Cài đặt để kết nối lại trước ngày này."
            ),
        )
        logger.info(
            "shopee_grant_expiry_notice",
            extra={
                "shop_id": str(notice.shop_id),
                "grant_id": str(notice.grant_id),
                "shopee_app": notice.app,
                "expires_on": notice.expires_on,
                "notice_text": notice.text,
            },
        )
        notices.append(notice)
    return notices


def _ledger() -> NoticeLedger:
    redis_url = os.environ.get("REDIS_URL", "").strip()
    if not redis_url:
        return InMemoryNoticeLedger()
    import redis

    return RedisNoticeLedger(redis.from_url(redis_url))


async def _run_async() -> None:
    from juli_backend.database.database import ensure_worker_session_factory

    factory = ensure_worker_session_factory(get_async_database_url())
    async with factory() as session:
        notices = await run_expiry_notice_cycle(session, ledger=_ledger())
        logger.info("shopee_grant_expiry_notice_cycle_complete", extra={"notices": len(notices)})


@celery_app.task(name=SHOPEE_EXPIRY_NOTICE_TASK)
def shopee_grant_expiry_notice() -> None:
    asyncio.run(_run_async())
