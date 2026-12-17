"""Seller scope: the draft plan "Kế hoạch", its aggregate, the measurement window and the change
sets (P91 D-6, D-7, D-8), under ``/v1/demo/shopee/recommendations``.

- ``GET  /plan`` -- the shop's draft plan with its cards and the JOINT aggregate (today -> after,
  chi phí vs trần, floor breaches, per-card contribution and "bỏ thẻ này thì", windows).
- ``GET  /plan/stock`` -- Tồn kho of the plan's products (Cần nhập thêm, ``stock_alert.restock``).
- ``GET  /plan/aggregate`` -- the aggregate alone. ``GET /plans`` | ``/plans/{id}`` |
  ``/plans/code/{KH-...}`` -- plans of the shop (confirmed ones return the aggregate they were
  confirmed with).
- ``POST /plan/cards`` (add a card + version) | ``/plan/cards/{id}/remove`` | ``/move`` |
  ``/version`` | ``/whatif`` -- each answers with the re-aggregated plan.
- ``POST /plan/refresh-base`` -- "Cập nhật số": the base of the draft plan moves to the newest
  complete day (the only way it moves).
- ``POST /plan/confirm`` -- never blocked; a breach needs ``acknowledge_breaches``.
- ``POST /plan/window`` -- the plan's default window (3..90 days) or one product's.
- ``GET  /change-sets`` | ``POST /change-sets/{id}/window`` -- the unit of measurement.

Registered before the card routes: ``/plan`` must not be read as a ``{card_id}``.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Query, Response
from sqlalchemy.ext.asyncio import AsyncSession

from juli_backend.api.capability_gate import require_capability
from juli_backend.api.dependencies import require_writable_shop
from juli_backend.api.routes.shopee_reco_plan_common import (
    AddCardBody,
    ChangeSetStatus,
    ConfirmBody,
    CreateGroupBody,
    GroupMemberBody,
    GroupPeriodBody,
    MoveCardBody,
    PlanWhatIfBody,
    SetWindowBody,
    SwitchVersionBody,
    WindowBody,
    breach_refusal,
)
from juli_backend.api.routes.shopee_recommendations_common import refused
from juli_backend.core.security import get_current_user
from juli_backend.database import Shop, User, get_session
from juli_backend.facts import calendar as sale_calendar
from juli_backend.services.shop_proposals import ProposalError
from juli_backend.services.shopee_recommendations import change_sets, manual, month_plan, plans

router = APIRouter(prefix="/demo/shopee/recommendations", tags=["demo-shopee"])

_gate_r = require_capability(None)
_gate_w = require_capability(None, shop_dependency=require_writable_shop)


def _now() -> datetime:
    return datetime.now(UTC).replace(tzinfo=None)


@router.get("/plan")
async def get_plan(
    shop: Shop = Depends(_gate_r), session: AsyncSession = Depends(get_session)
) -> dict[str, Any]:
    try:
        return await month_plan.plan_with_month(session, shop.id, now=_now(), audience="seller")
    except ProposalError as exc:
        raise refused(exc) from None


@router.get("/plan/aggregate")
async def get_aggregate(
    shop: Shop = Depends(_gate_r), session: AsyncSession = Depends(get_session)
) -> dict[str, Any]:
    try:
        out = await plans.get_plan(session, shop.id, now=_now(), audience="seller")
    except ProposalError as exc:
        raise refused(exc) from None
    return {"plan": out["plan"], "aggregate": out["aggregate"], "windows": out["windows"]}


@router.get("/plan/stock")
async def get_plan_stock(
    shop: Shop = Depends(_gate_r), session: AsyncSession = Depends(get_session)
) -> dict[str, Any]:
    """ "Tồn kho" of the draft plan's products: Cần nhập thêm counting the plan's cards."""
    from juli_backend.services.stock_alert import restock

    await sale_calendar.refresh_or_base(session)  # R1-S1: an edited sale day reaches this read
    try:
        return await restock.plan_stock(session, shop.id, _now())
    except ProposalError as exc:
        raise refused(exc) from None


@router.get("/plans")
async def list_plans(
    shop: Shop = Depends(_gate_r), session: AsyncSession = Depends(get_session)
) -> dict[str, Any]:
    return {"plans": await plans.list_plans(session, shop.id)}


@router.get("/plans/code/{code}")
async def plan_by_code(
    code: str,
    shop: Shop = Depends(_gate_r),
    session: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    try:
        return await plans.plan_by_code(session, shop.id, code, now=_now(), audience="seller")
    except ProposalError as exc:
        raise refused(exc) from None


@router.get("/plans/{plan_id}")
async def get_plan_by_id(
    plan_id: uuid.UUID,
    shop: Shop = Depends(_gate_r),
    session: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    try:
        return await plans.get_plan(session, shop.id, plan_id, now=_now(), audience="seller")
    except ProposalError as exc:
        raise refused(exc) from None


async def _write(session: AsyncSession, call: Any, *args: Any, **kwargs: Any) -> dict[str, Any]:
    try:
        out: dict[str, Any] = await call(session, *args, **kwargs)
        await session.commit()
    except plans.PlanBreachNotAcknowledged as exc:
        await session.rollback()
        raise breach_refusal(exc) from None
    except ProposalError as exc:
        await session.rollback()
        raise refused(exc) from None
    return out


@router.post("/plan/cards", status_code=201)
async def add_card(
    body: AddCardBody,
    shop: Shop = Depends(_gate_w),
    user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    return await _write(
        session,
        plans.add_card,
        shop.id,
        body.card_id,
        chosen_version=body.chosen_version,
        actor=manual.Actor("seller", user.id),
        now=_now(),
        acknowledge_breaches=body.acknowledge_breaches,
    )


@router.post("/plan/refresh-base")
async def refresh_base(
    shop: Shop = Depends(_gate_w),
    user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    """ "Cập nhật số": move the draft plan's frozen base to the newest complete day (D85.4)."""
    return await _write(
        session,
        plans.refresh_base,
        shop.id,
        actor=manual.Actor("seller", user.id),
        now=_now(),
    )


@router.post("/plan/cards/{card_id}/remove")
async def remove_card(
    card_id: uuid.UUID,
    shop: Shop = Depends(_gate_w),
    user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    return await _write(
        session,
        plans.remove_card,
        shop.id,
        card_id,
        actor=manual.Actor("seller", user.id),
        now=_now(),
    )


@router.post("/plan/cards/{card_id}/move")
async def move_card(
    card_id: uuid.UUID,
    body: MoveCardBody,
    shop: Shop = Depends(_gate_w),
    user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    return await _write(
        session,
        plans.move_card,
        shop.id,
        card_id,
        body.position,
        actor=manual.Actor("seller", user.id),
        now=_now(),
    )


@router.post("/plan/cards/{card_id}/version")
async def switch_version(
    card_id: uuid.UUID,
    body: SwitchVersionBody,
    shop: Shop = Depends(_gate_w),
    user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    return await _write(
        session,
        plans.switch_version,
        shop.id,
        card_id,
        body.version,
        actor=manual.Actor("seller", user.id),
        now=_now(),
    )


@router.post("/plan/cards/{card_id}/whatif")
async def plan_whatif(
    card_id: uuid.UUID,
    body: PlanWhatIfBody,
    shop: Shop = Depends(_gate_w),
    user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    return await _write(
        session,
        plans.whatif,
        shop.id,
        card_id,
        body.inputs,
        actor=manual.Actor("seller", user.id),
        now=_now(),
    )


@router.post("/plan/groups", status_code=201)
async def create_group(
    body: CreateGroupBody,
    shop: Shop = Depends(_gate_w),
    user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    """ "Chạy cùng nhau": these versions become one group (Nhóm) with one period."""
    return await _write(
        session,
        plans.run_together,
        shop.id,
        [(m.card_id, m.version) for m in body.members],
        days=body.days,
        start=body.start,
        actor=manual.Actor("seller", user.id),
        now=_now(),
        acknowledge_breaches=body.acknowledge_breaches,
        audience="seller",
    )


@router.post("/plan/groups/{group_id}/period")
async def group_period(
    group_id: uuid.UUID,
    body: GroupPeriodBody,
    shop: Shop = Depends(_gate_w),
    session: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    return await _write(
        session,
        plans.set_group_period,
        shop.id,
        group_id,
        days=body.days,
        start=body.start,
        clear_start=body.clear_start,
        now=_now(),
        audience="seller",
    )


@router.post("/plan/groups/{group_id}/members/remove")
async def group_remove_member(
    group_id: uuid.UUID,
    body: GroupMemberBody,
    shop: Shop = Depends(_gate_w),
    session: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    return await _write(
        session,
        plans.remove_group_member,
        shop.id,
        group_id,
        body.card_id,
        body.version,
        now=_now(),
        audience="seller",
    )


@router.post("/plan/groups/{group_id}/cancel")
async def group_cancel(
    group_id: uuid.UUID,
    shop: Shop = Depends(_gate_w),
    session: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    return await _write(
        session,
        plans.cancel_group,
        shop.id,
        group_id,
        now=_now(),
        audience="seller",
    )


@router.get("/plan/export")
async def export_plan(
    shop: Shop = Depends(_gate_r), session: AsyncSession = Depends(get_session)
) -> Response:
    """The plan as an Excel file: group, versions and period, one row per version."""
    try:
        name, data = await plans.export_workbook(session, shop.id, None, now=_now())
    except ProposalError as exc:
        raise refused(exc) from None
    return Response(
        data,
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": f'attachment; filename="{name}"'},
    )


@router.post("/plan/confirm")
async def confirm_plan(
    body: ConfirmBody,
    shop: Shop = Depends(_gate_w),
    user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    return await _write(
        session,
        plans.confirm,
        shop.id,
        actor=manual.Actor("seller", user.id),
        now=_now(),
        acknowledge_breaches=body.acknowledge_breaches,
        planned_date=body.planned_date,
        note=body.note,
    )


@router.post("/plan/window")
async def plan_window(
    body: WindowBody,
    shop: Shop = Depends(_gate_w),
    session: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    return await _write(
        session,
        plans.set_window,
        shop.id,
        days=body.days,
        product_id=body.product_id,
        now=_now(),
    )


@router.get("/change-sets")
async def list_change_sets(
    product_id: Annotated[str | None, Query(max_length=64)] = None,
    status: ChangeSetStatus = None,
    shop: Shop = Depends(_gate_r),
    session: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    now = _now()
    rows = await change_sets.sets_for(
        session, shop.id, status=None if status is None else [status], product_id=product_id
    )
    return {"change_sets": [change_sets.to_json(r, now=now) for r in rows]}


@router.post("/change-sets/{set_id}/window")
async def change_set_window(
    set_id: uuid.UUID,
    body: SetWindowBody,
    shop: Shop = Depends(_gate_w),
    session: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    now = _now()
    try:
        cs = await change_sets.set_window(session, shop.id, set_id, body.days, now=now)
        out = change_sets.to_json(cs, now=now)
        await session.commit()
    except ProposalError as exc:
        await session.rollback()
        raise refused(exc) from None
    return out
