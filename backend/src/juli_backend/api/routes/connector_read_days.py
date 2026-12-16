"""``GET /v1/connector/shopee/read-days``: the days the Connector still has to read (F4.2).

Same ingest-token auth as the Connector's other calls (the token names exactly one shop);
read-only in the database. See ``services.ingest.read_days``. C5e: each hole day handed out is
claimed for the asking token, so two computers of one shop do not both read it
(``services.ingest.read_day_claims``).

batch-1203 K3: a Connector >= 0.3.38 gets the v2 answer (``contract`` 2, ``windows``,
``already_fresh``, ``role`` / ``takeover_at``, ``not_available``; 60-day datasets); an older one the
v1 answer exactly, never a day older than 30.

batch-1201-c: the answer depends on the asking Connector's version (``X-Connector-Version``: the
``order_income_unsettled`` day list only from 0.3.38; the ``unsettled_orders`` refs only from
0.3.37, the first that reads them, so an older one never holds their lease), unpaid orders are
paused between tries (``services.ingest.unpaid_retry``) and a computer that spent its budget or is
blocked holds no lease (R14).

fix1 (F1/F2): the pause comes from proven tries only (the computers' run reports and their own
order-list posts, settled here before the answer is built), never from the hand-out itself; the
300-ref cap applies after the pause filter. Pauses and offers live in Redis, not the database.

batch 9 R2-4 (D417): the day's read lease (``services.ingest.read_lease``): the first Connector
>= 0.3.42 to ask on a VN day reads it; every other v2 caller gets ``skip_reads`` (and the
``standby`` role). The only write of this call.
"""

from __future__ import annotations

from datetime import UTC, date, datetime
from typing import Any

from fastapi import APIRouter, Depends, Header, HTTPException, Query
from sqlalchemy.ext.asyncio import AsyncSession

from juli_backend.api.routes.ingest import get_ingest_principal
from juli_backend.database import get_session
from juli_backend.database.tenant_context import with_shop_scope
from juli_backend.models.ingest import PLATFORM_SHOPEE
from juli_backend.services import ingest as ingest_service
from juli_backend.services.ingest import read_day_claims, read_days, read_lease, unpaid_retry
from juli_backend.services.ingest.schemas import ReadDaysAnswer

router = APIRouter(prefix="/connector/shopee", tags=["ingest"])


@router.get(
    "/read-days",
    response_model=ReadDaysAnswer,
    # keep the v1 answer exactly: a key the builder did not set is not added as null
    response_model_exclude_unset=True,
)
async def get_read_days(
    principal: ingest_service.IngestPrincipal = Depends(get_ingest_principal),
    session: AsyncSession = Depends(get_session),
    connector_version: str | None = Header(
        default=None, alias="X-Connector-Version", max_length=32
    ),
    # contract 2.1 (Connector >= 0.3.38; an older one sends none): which pass asks, the requests it
    # may still send today and the sections blocked now. Unknown names are ignored.
    pass_: str | None = Query(default=None, alias="pass", max_length=16),
    budget_left: int | None = Query(default=None, ge=0, le=800),
    blocked: str | None = Query(default=None, max_length=64),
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
    lease: read_lease.ReadLease | None = None
    if read_days.wants_v2(connector_version):
        async with with_shop_scope(session, principal.shop_id):
            # batch 9 R2-4 (D417): ONE computer reads the shop on a VN day (the read lease)
            lease = await read_lease.read_lease(
                session,
                shop_id=principal.shop_id,
                token_id=principal.token_id,
                now=now,
                connector_version=connector_version,
                reports=computers.reports,
            )
        if lease is not None:
            # the lease is the one write of this call: kept even if a later step fails
            await session.commit()
        if lease is not None and not lease.reads:
            answer = read_lease.apply(answer, lease)
        else:
            # batch-1203 K3 (contract 2.4): primary / standby by token; a standby before the 09:30
            # VN takeover gets no day and no ref, so it leases nothing
            async with with_shop_scope(session, principal.shop_id):
                decision = await read_day_claims.assign_role(
                    session,
                    shop_id=principal.shop_id,
                    token_id=principal.token_id,
                    comps=computers,
                    now=now,
                    connector_version=connector_version,
                    force_primary=lease is not None,
                )
            answer = read_day_claims.restrict(answer, decision)
            if lease is not None:
                answer = read_lease.apply(answer, lease)
    unavailable = computers.unavailable.get(str(principal.token_id), frozenset())
    if read_days.wants_v2(connector_version):
        asked = read_day_claims.query_unavailable(budget_left, blocked)
        unavailable = (
            read_day_claims.EVERYTHING
            if read_day_claims.EVERYTHING in (asked, unavailable)
            else unavailable | asked
        )
    out = await read_day_claims.claim_holes(
        answer,
        shop_id=principal.shop_id,
        token_id=principal.token_id,
        now=now,
        released=computers.released,
        unavailable=unavailable,
    )
    await unpaid_retry.note_offered(
        out,
        shop_id=principal.shop_id,
        token_id=principal.token_id,
        at=now,
        connector_version=connector_version,
    )
    return out
