"""``GET /v1/connector/shopee/read-days``: the days the Connector still has to read (F4.2).

Same ingest-token auth as the Connector's other calls (the token names exactly one shop);
read-only. See ``services.ingest.read_days``. C5e: each hole day handed out is claimed for the
asking token, so two computers of one shop do not both read it
(``services.ingest.read_day_claims``).

batch-1201-c: the answer depends on the asking Connector's version (``X-Connector-Version``: the
``order_income_unsettled`` day list only from 0.3.38), unpaid orders are paused between tries
(``services.ingest.unpaid_retry``), and a computer that spent its budget or is blocked holds no
lease (R14).
"""

from __future__ import annotations

from datetime import UTC, datetime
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
    async with with_shop_scope(session, principal.shop_id):
        answer = await read_days.read_days(
            session, principal.shop_id, principal.platform, connector_version=connector_version
        )
        computers = await read_day_claims.computers(session, principal.shop_id, now=now)
    answer = await unpaid_retry.due_only(answer, shop_id=principal.shop_id, today=today)
    out = await read_day_claims.claim_holes(
        answer,
        shop_id=principal.shop_id,
        token_id=principal.token_id,
        now=now,
        released=computers.released,
        unavailable=computers.unavailable.get(str(principal.token_id), frozenset()),
    )
    await unpaid_retry.note_handed_out(out, shop_id=principal.shop_id, today=today)
    return out
