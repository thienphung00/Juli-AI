"""``GET /v1/connector/shopee/read-days``: the days the Connector still has to read (F4.2).

Same ingest-token auth as the Connector's other calls (the token names exactly one shop);
read-only in the database. See ``services.ingest.read_days``. C5e: each hole day handed out is
claimed for the asking token, so two computers of one shop do not both read it
(``services.ingest.read_day_claims``).

batch-1201-c: the answer depends on the asking Connector's version (``X-Connector-Version``: the
``order_income_unsettled`` day list only from 0.3.38; the ``unsettled_orders`` refs only from
0.3.37, the first that reads them, so an older one never holds their lease), unpaid orders are
paused between tries (``services.ingest.unpaid_retry``) and a computer that spent its budget or is
blocked holds no lease (R14).

fix1 (F1/F2): the pause comes from proven tries only (the computers' run reports and their own
order-list posts, settled here before the answer is built), never from the hand-out itself; the
300-ref cap applies after the pause filter. Pauses and offers live in Redis, not the database.
"""

from __future__ import annotations

from datetime import UTC, date, datetime
from typing import Any

from fastapi import APIRouter, Depends, Header, HTTPException
from sqlalchemy.ext.asyncio import AsyncSession

from juli_backend.api.routes.ingest import get_ingest_principal
from juli_backend.database import get_session
from juli_backend.database.tenant_context import with_shop_scope
from juli_backend.models.ingest import PLATFORM_SHOPEE
from juli_backend.services import ingest as ingest_service
from juli_backend.services.ingest import read_day_claims, read_days, unpaid_retry

router = APIRouter(prefix="/connector/shopee", tags=["ingest"])


@router.get("/read-days")
async def get_read_days(
    principal: ingest_service.IngestPrincipal = Depends(get_ingest_principal),
    session: AsyncSession = Depends(get_session),
    connector_version: str | None = Header(
        default=None, alias="X-Connector-Version", max_length=32
    ),
) -> dict[str, Any]:
    if principal.platform != PLATFORM_SHOPEE:
        raise HTTPException(status_code=403, detail={"code": "platform_not_allowed"})
    now = datetime.now(UTC)
    today = read_days.vietnam_today(now)

    async def pick(refs: list[tuple[str, date]]) -> list[tuple[str, date]]:
        return await unpaid_retry.due_refs(refs, shop_id=principal.shop_id, today=today)

    async with with_shop_scope(session, principal.shop_id):
        computers = await read_day_claims.computers(
            session, principal.shop_id, now=now, today=today
        )
        await unpaid_retry.settle_offers(
            session,
            shop_id=principal.shop_id,
            platform=principal.platform,
            reports=computers.reports,
            today=today,
        )
        answer = await read_days.read_days(
            session,
            principal.shop_id,
            principal.platform,
            connector_version=connector_version,
            pick_refs=pick,
        )
    if not unpaid_retry.reads_refs(connector_version):
        answer.pop("unsettled_orders", None)
    out = await read_day_claims.claim_holes(
        answer,
        shop_id=principal.shop_id,
        token_id=principal.token_id,
        now=now,
        released=computers.released,
        unavailable=computers.unavailable.get(str(principal.token_id), frozenset()),
    )
    await unpaid_retry.note_offered(
        out,
        shop_id=principal.shop_id,
        token_id=principal.token_id,
        at=now,
        connector_version=connector_version,
    )
    return out
