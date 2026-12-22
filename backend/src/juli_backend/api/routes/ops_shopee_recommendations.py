"""Juli Ops: the Shopee recommendation cards of one shop (P90 step 8, ADR-121).

Mounted beside ``api/routes/ops.py`` under ``/v1/ops`` with the same auth (Cloudflare Access ->
Supabase -> active staff row -> role) and the PII-masking route class. Writes run under the
shop's own tenant scope and are audited in ``ops_audit_log``.

- ``GET  /shops/{id}/shopee/recommendations`` / ``/{card_id}`` (Xem+) -- every card, drafts too.
- ``POST .../recommendations/generate`` (Vận hành) -- generate, rank and persist as drafts
  (optionally a ``mega_sale`` window).
- ``POST .../recommendations/publish`` -- draft -> sent: the client sees them.
- ``POST .../recommendations/{card_id}/whatif`` (Xem+) -- recompute, nothing recorded.
- ``POST .../recommendations/{card_id}/executed`` -- "Đã làm" by staff.
- ``POST .../recommendations/{card_id}/reverted`` -- "Đã hoàn tác" by staff.
- ``GET  .../recommendations/code/{code}`` (Xem+) -- one card by its code (P91 D-5).
- ``POST .../recommendations/requeue`` | ``/backfill-codes`` -- the idempotent product re-queue;
  card codes for the proposals that predate migration 116.
- ``POST .../recommendations/{card_id}/withdraw`` | ``/withdraw`` (bulk) -- "Gỡ thẻ" with a
  reason (not_fit / duplicate / done_outside / other), audited; the product's next card moves up.
- ``POST .../recommendations/rerun-stale`` -- recompute only the cards an import flagged.
- ``GET  .../recommendations/learning`` -- calibration, coverage and acceptance statistics.
- ``POST .../recommendations/learning/run`` | ``/backfill`` -- the calibration job; the one-off
  natural-experiment backfill from the ads change log and voucher history.
"""

from __future__ import annotations

import uuid
from datetime import UTC, date, datetime
from decimal import Decimal
from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException, Path, Query
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.ext.asyncio import AsyncSession

from juli_backend.api.capability_gate import require_ops_capability
from juli_backend.api.routes.ops import MaskedRoute, OpsContext, operator, viewer
from juli_backend.api.routes.shopee_recommendations_common import (
    ExecutedBody,
    RevertedBody,
    WhatIfBody,
    refused,
)
from juli_backend.database import get_session
from juli_backend.database.tenant_context import with_shop_scope
from juli_backend.services import shopee_recommendations as reco
from juli_backend.services.ops import audit
from juli_backend.services.shop_proposals import ProposalError
from juli_backend.services.shopee_recommendations import revert_fill

router = APIRouter(prefix="/ops", tags=["ops"], route_class=MaskedRoute)

_gate = require_ops_capability(None)
BASE = "/shops/{shop_id}/shopee/recommendations"

ACTION_GENERATE = "reco_generate"
ACTION_PUBLISH = "reco_publish"
ACTION_WITHDRAW = "reco_withdraw"
ACTION_EXECUTED = "reco_executed"
ACTION_REVERTED = "reco_reverted"
ACTION_REVERT_FILL = "reco_revert_fill"
ACTION_LEARNING = "reco_learning_run"
ACTION_BACKFILL = "reco_backfill"
ACTION_RERUN_STALE = "reco_rerun_stale"
ACTION_REQUEUE = "reco_requeue"
ACTION_BACKFILL_CODES = "reco_backfill_codes"


def _now() -> datetime:
    return datetime.now(UTC).replace(tzinfo=None)


class MegaBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    start: datetime
    end: datetime
    budget_cap_per_day: Decimal | None = Field(default=None, ge=0)


class GenerateBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    as_of: date | None = None
    top_n: int = Field(default=10, ge=1, le=100)
    explore_slot: bool = False
    persist: bool = True
    mega: MegaBody | None = None


class PublishBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    card_ids: list[uuid.UUID] | None = None


async def _audited(
    session: AsyncSession, ctx: OpsContext, shop_id: uuid.UUID, action: str, after: dict[str, Any]
) -> None:
    await audit.record(session, ctx.staff.actor, action, shop_id=shop_id, after=after)
    await session.commit()


@router.get(BASE)
async def ops_list_recommendations(
    shop_id: uuid.UUID,
    family: Annotated[str | None, Query(max_length=16)] = None,
    section: Annotated[str | None, Query(max_length=16)] = None,
    status: Annotated[str | None, Query(max_length=24)] = None,
    xep_theo: Annotated[str, Query(max_length=24)] = "diem",
    product_id: Annotated[str | None, Query(max_length=64)] = None,
    queue: Annotated[str, Query(pattern="^(top|all)$")] = "top",
    audience: Annotated[str, Query(pattern="^(ops|seller)$")] = "ops",
    ctx: OpsContext = Depends(viewer),
    session: AsyncSession = Depends(get_session),
    _shop_name: str = Depends(_gate),
) -> dict[str, Any]:
    try:
        async with with_shop_scope(session, shop_id):
            return await reco.list_cards(
                session,
                shop_id,
                audience=audience,
                family=family,
                section=section,
                status=status,
                xep_theo=xep_theo,
                product_id=product_id,
                queue=queue,
            )
    except ProposalError as exc:
        raise refused(exc) from None


@router.get(f"{BASE}/learning")
async def ops_learning(
    shop_id: uuid.UUID,
    ctx: OpsContext = Depends(viewer),
    session: AsyncSession = Depends(get_session),
    _shop_name: str = Depends(_gate),
) -> dict[str, Any]:
    async with with_shop_scope(session, shop_id):
        return await reco.learning_overview(session, shop_id)


@router.get(f"{BASE}/code/{{code}}")
async def ops_card_by_code(
    shop_id: uuid.UUID,
    code: Annotated[str, Path(max_length=32)],
    ctx: OpsContext = Depends(viewer),
    session: AsyncSession = Depends(get_session),
    _shop_name: str = Depends(_gate),
) -> dict[str, Any]:
    """One card by its code (``JC-2611-0007`` or ``JC-2611-0007-V2``): versions, chosen version,
    inputs before / after, status history and verification state."""
    try:
        async with with_shop_scope(session, shop_id):
            return await reco.card_by_code(session, shop_id, code, audience="ops")
    except ProposalError as exc:
        raise refused(exc) from None


@router.get(BASE + "/{card_id}")
async def ops_recommendation_detail(
    shop_id: uuid.UUID,
    card_id: uuid.UUID,
    audience: Annotated[str, Query(pattern="^(ops|seller)$")] = "ops",
    ctx: OpsContext = Depends(viewer),
    session: AsyncSession = Depends(get_session),
    _shop_name: str = Depends(_gate),
) -> dict[str, Any]:
    """``audience=seller`` is "Xem như shop": the card as the seller gets it (404 for a draft)."""
    try:
        async with with_shop_scope(session, shop_id):
            return await reco.card_detail(session, shop_id, card_id, audience=audience)
    except ProposalError as exc:
        raise refused(exc) from None


@router.post(f"{BASE}/generate", status_code=201)
async def ops_generate(
    shop_id: uuid.UUID,
    body: GenerateBody,
    ctx: OpsContext = Depends(operator),
    session: AsyncSession = Depends(get_session),
    _shop_name: str = Depends(_gate),
) -> dict[str, Any]:
    mega = None if body.mega is None else reco.MegaWindow(body.mega.start, body.mega.end)
    try:
        async with with_shop_scope(session, shop_id):
            report = await reco.generate_cards(
                session,
                shop_id,
                now=_now(),
                as_of=body.as_of,
                top_n=body.top_n,
                explore_slot=body.explore_slot,
                persist=body.persist,
                mega_window=mega,
                mega_budget_cap=None if body.mega is None else body.mega.budget_cap_per_day,
                staff_id=ctx.staff.id,
            )
        out = report.json()
        await _audited(
            session,
            ctx,
            shop_id,
            ACTION_GENERATE,
            {"persisted": report.persisted, "generated": report.generated},
        )
    except ProposalError as exc:
        await session.rollback()
        raise refused(exc) from None
    return {**out, "card_ids": report.card_ids}


@router.post(f"{BASE}/publish")
async def ops_publish(
    shop_id: uuid.UUID,
    body: PublishBody,
    ctx: OpsContext = Depends(operator),
    session: AsyncSession = Depends(get_session),
    _shop_name: str = Depends(_gate),
) -> dict[str, Any]:
    try:
        async with with_shop_scope(session, shop_id):
            sent = await reco.publish(session, shop_id, body.card_ids, now=_now())
        await _audited(session, ctx, shop_id, ACTION_PUBLISH, {"sent": len(sent)})
    except ProposalError as exc:
        await session.rollback()
        raise refused(exc) from None
    return {"sent": sent}


@router.post(BASE + "/requeue")
async def ops_requeue(
    shop_id: uuid.UUID,
    ctx: OpsContext = Depends(operator),
    session: AsyncSession = Depends(get_session),
    _shop_name: str = Depends(_gate),
) -> dict[str, Any]:
    """Idempotent: renumber every product's queue (a measurement window may have ended)."""
    async with with_shop_scope(session, shop_id):
        changed = await reco.requeue(session, shop_id, now=_now())
    await _audited(session, ctx, shop_id, ACTION_REQUEUE, {"changed": changed})
    return {"changed": changed}


@router.post(BASE + "/backfill-codes")
async def ops_backfill_codes(
    shop_id: uuid.UUID,
    ctx: OpsContext = Depends(operator),
    session: AsyncSession = Depends(get_session),
    _shop_name: str = Depends(_gate),
) -> dict[str, Any]:
    """Idempotent: give the Shopee proposals that predate migration 116 their card codes."""
    async with with_shop_scope(session, shop_id):
        coded = await reco.backfill_codes(session, shop_id, now=_now())
    await _audited(session, ctx, shop_id, ACTION_BACKFILL_CODES, {"coded": coded})
    return {"coded": coded}


@router.post(BASE + "/rerun-stale")
async def ops_rerun_stale(
    shop_id: uuid.UUID,
    ctx: OpsContext = Depends(operator),
    session: AsyncSession = Depends(get_session),
    _shop_name: str = Depends(_gate),
) -> dict[str, Any]:
    async with with_shop_scope(session, shop_id):
        counts = await reco.rerun_stale(session, shop_id, now=_now())
    await _audited(session, ctx, shop_id, ACTION_RERUN_STALE, counts)
    return counts


@router.post(BASE + "/{card_id}/whatif")
async def ops_whatif(
    shop_id: uuid.UUID,
    card_id: uuid.UUID,
    body: WhatIfBody,
    ctx: OpsContext = Depends(viewer),
    session: AsyncSession = Depends(get_session),
    _shop_name: str = Depends(_gate),
) -> dict[str, Any]:
    try:
        async with with_shop_scope(session, shop_id):
            card = await reco.recompute(
                session,
                shop_id,
                card_id,
                body.inputs,
                now=_now(),
                record=False,
                version=body.version,
            )
    except ProposalError as exc:
        raise refused(exc) from None
    return {"card": card}


class WithdrawBody(BaseModel):
    """ "Gỡ thẻ": why Ops takes the card off the list (default ``other``)."""

    model_config = ConfigDict(extra="forbid")
    reason_code: str = "other"
    note: str | None = Field(default=None, max_length=300)


class BulkWithdrawBody(WithdrawBody):
    card_ids: list[uuid.UUID] = Field(min_length=1, max_length=200)


@router.post(BASE + "/withdraw")
async def ops_withdraw_many(
    shop_id: uuid.UUID,
    body: BulkWithdrawBody,
    ctx: OpsContext = Depends(operator),
    session: AsyncSession = Depends(get_session),
    _shop_name: str = Depends(_gate),
) -> dict[str, Any]:
    """Bulk "Gỡ thẻ": each card closes on its own; one that cannot is listed, the rest go."""
    if body.reason_code not in reco.WITHDRAW_REASONS:
        raise HTTPException(422, f"reason_code must be one of {list(reco.WITHDRAW_REASONS)}")
    done: list[str] = []
    failed: list[dict[str, Any]] = []
    async with with_shop_scope(session, shop_id):
        for card_id in dict.fromkeys(body.card_ids):
            try:
                async with session.begin_nested():
                    await reco.withdraw(
                        session,
                        shop_id,
                        card_id,
                        now=_now(),
                        reason_code=body.reason_code,
                        note=body.note,
                        by=ctx.staff.actor.email,
                    )
                done.append(str(card_id))
            except ProposalError as exc:
                failed.append({"id": str(card_id), "error": exc.code, "status": exc.status})
    await _audited(
        session,
        ctx,
        shop_id,
        ACTION_WITHDRAW,
        {
            "card_ids": done,
            "reason_code": body.reason_code,
            "note": body.note,
            "refused": [f["id"] for f in failed],
        },
    )
    return {"withdrawn": done, "refused": failed, "status": "withdrawn"}


@router.post(BASE + "/{card_id}/withdraw")
async def ops_withdraw(
    shop_id: uuid.UUID,
    card_id: uuid.UUID,
    body: WithdrawBody | None = None,
    ctx: OpsContext = Depends(operator),
    session: AsyncSession = Depends(get_session),
    _shop_name: str = Depends(_gate),
) -> dict[str, Any]:
    body = body or WithdrawBody()
    try:
        async with with_shop_scope(session, shop_id):
            await reco.withdraw(
                session,
                shop_id,
                card_id,
                now=_now(),
                reason_code=body.reason_code,
                note=body.note,
                by=ctx.staff.actor.email,
            )
        await _audited(
            session,
            ctx,
            shop_id,
            ACTION_WITHDRAW,
            {"card_id": str(card_id), "reason_code": body.reason_code, "note": body.note},
        )
    except ProposalError as exc:
        await session.rollback()
        raise refused(exc) from None
    return {"id": str(card_id), "status": "withdrawn"}


@router.post(BASE + "/{card_id}/executed", status_code=201)
async def ops_executed(
    shop_id: uuid.UUID,
    card_id: uuid.UUID,
    body: ExecutedBody,
    ctx: OpsContext = Depends(operator),
    session: AsyncSession = Depends(get_session),
    _shop_name: str = Depends(_gate),
) -> dict[str, Any]:
    try:
        async with with_shop_scope(session, shop_id):
            out = await reco.mark_executed(
                session,
                shop_id,
                card_id,
                now=_now(),
                executed_at=body.executed_at,
                staff_id=ctx.staff.id,
                voucher_id=body.voucher_id,
                code=body.code,
                object_id=body.id,
                evidence_ref=body.evidence_ref,
                auto_plan=True,
            )
        await _audited(
            session,
            ctx,
            shop_id,
            ACTION_EXECUTED,
            {"card_id": str(card_id), "events": out["events"]},
        )
    except ProposalError as exc:
        await session.rollback()
        raise refused(exc) from None
    return out


@router.post(BASE + "/{card_id}/reverted", status_code=201)
async def ops_reverted(
    shop_id: uuid.UUID,
    card_id: uuid.UUID,
    body: RevertedBody,
    ctx: OpsContext = Depends(operator),
    session: AsyncSession = Depends(get_session),
    _shop_name: str = Depends(_gate),
) -> dict[str, Any]:
    try:
        async with with_shop_scope(session, shop_id):
            out = await reco.mark_reverted(
                session,
                shop_id,
                card_id,
                now=_now(),
                staff_id=ctx.staff.id,
                note=body.note,
                manual=body.manual,
            )
        await _audited(session, ctx, shop_id, ACTION_REVERTED, {"card_id": str(card_id)})
    except ProposalError as exc:
        await session.rollback()
        raise refused(exc) from None
    return out


@router.post(BASE + "/{card_id}/revert-fill", status_code=201)
async def ops_revert_fill(
    shop_id: uuid.UUID,
    card_id: uuid.UUID,
    ctx: OpsContext = Depends(operator),
    session: AsyncSession = Depends(get_session),
    _shop_name: str = Depends(_gate),
) -> dict[str, Any]:
    try:
        async with with_shop_scope(session, shop_id):
            out = await revert_fill.revert_fill(session, shop_id, card_id, now=_now())
        await _audited(session, ctx, shop_id, ACTION_REVERT_FILL, {"card_id": str(card_id)})
    except ProposalError as exc:
        await session.rollback()
        raise refused(exc) from None
    return out


@router.post(f"{BASE}/learning/run")
async def ops_learning_run(
    shop_id: uuid.UUID,
    ctx: OpsContext = Depends(operator),
    session: AsyncSession = Depends(get_session),
    _shop_name: str = Depends(_gate),
) -> dict[str, Any]:
    async with with_shop_scope(session, shop_id):
        report = await reco.run_learning(session, shop_id, now=_now())
    out = report.json()
    await _audited(session, ctx, shop_id, ACTION_LEARNING, out)
    return out


@router.post(f"{BASE}/learning/backfill")
async def ops_backfill(
    shop_id: uuid.UUID,
    ctx: OpsContext = Depends(operator),
    session: AsyncSession = Depends(get_session),
    _shop_name: str = Depends(_gate),
) -> dict[str, Any]:
    async with with_shop_scope(session, shop_id):
        report = await reco.apply_backfill(session, shop_id, now=_now())
    out = report.json()
    await _audited(session, ctx, shop_id, ACTION_BACKFILL, out)
    return out
