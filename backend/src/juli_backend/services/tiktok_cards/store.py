"""Reads and writes of the TikTok card lifecycle: the cards, their facts, their metadata block.

A TikTok card is an ``action_cards`` row that an approval bound a run to
(``workflow_runs.action_card_id``); the Shopee proposals share the table but never get a run
(D395: the two stacks do not share card logic). Every query is scoped to one shop.
"""

from __future__ import annotations

import json
import uuid
from collections.abc import Iterable, Mapping, Sequence
from datetime import datetime
from typing import Any

from sqlalchemy import Select, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from juli_backend.models.lever_flows import FLOW_PROMOTION, RunLeverFlow, RunMeasurementFinal
from juli_backend.models.models import ActionCard, ToolExecution, WorkflowRun
from juli_backend.services.tiktok_cards import plan as plan_module
from juli_backend.services.tiktok_cards.facts import CardInputs

#: the ledger writes that change the listing on TikTok (``upload_product_image`` only stages)
CHANGE_TOOLS: tuple[str, ...] = ("update_product_listing", "update_product_price")
#: every ledger write that lands on TikTok and so executes the card: the edits above plus the
#: creations (a new product, a new discount). Creations are never retried by the lifecycle
#: (a retry could create a second product or discount), so they stay out of ``CHANGE_TOOLS``.
WRITTEN_TOOLS: tuple[str, ...] = (*CHANGE_TOOLS, "create_product", "create_product_discount")
STATUS_SUCCEEDED = "succeeded"
STATUS_FAILED = "failed"
#: the card statuses the lifecycle reads (an active card is still on Đề xuất)
LIFECYCLE_CARD_STATUSES: tuple[str, ...] = ("approved",)


def meta_of(card: ActionCard) -> dict[str, Any]:
    try:
        raw = json.loads(card.metadata_json or "{}")
    except json.JSONDecodeError:
        return {}
    return raw if isinstance(raw, dict) else {}


def set_meta(card: ActionCard, patch: Mapping[str, Any]) -> None:
    meta = meta_of(card)
    meta.update(patch)
    card.metadata_json = json.dumps(meta)


def lever_of(card: ActionCard) -> str | None:
    from juli_backend.services.shop_rules import card_lever_code

    return card_lever_code(card.recommendation_payload)


async def lifecycle_cards(
    session: AsyncSession, shop_id: uuid.UUID, card_ids: Iterable[uuid.UUID] | None = None
) -> list[ActionCard]:
    """The shop's approved TikTok cards (one query)."""
    query = select(ActionCard).where(
        ActionCard.shop_id == shop_id,
        ActionCard.status.in_(LIFECYCLE_CARD_STATUSES),
        select(WorkflowRun.id)
        .where(WorkflowRun.shop_id == shop_id, WorkflowRun.action_card_id == ActionCard.id)
        .exists(),
    )
    if card_ids is not None:
        ids = list(card_ids)
        if not ids:
            return []
        query = query.where(ActionCard.id.in_(ids))
    return list((await session.execute(query.order_by(ActionCard.approved_at))).scalars())


def lock_statement(shop_id: uuid.UUID, card_ids: Sequence[uuid.UUID]) -> Select[Any]:
    """``SELECT ... FOR UPDATE`` of the shop's approved cards ``card_ids`` (D420 F4), in id
    order (every holder takes them in that order), reloading the row the lock was waited for."""
    return (
        select(ActionCard)
        .where(
            ActionCard.shop_id == shop_id,
            ActionCard.id.in_(list(card_ids)),
            ActionCard.status.in_(LIFECYCLE_CARD_STATUSES),
        )
        .order_by(ActionCard.id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )


async def lock_card(
    session: AsyncSession, shop_id: uuid.UUID, card_id: uuid.UUID
) -> ActionCard | None:
    """The card's row lock, held to the caller's commit: the tick, the external-change hook and
    the seller's buttons all move a card under it, so a start write never goes out after the
    card was marked executed (D420 F4). ``None`` when the card is no longer approved."""
    return (await session.execute(lock_statement(shop_id, [card_id]))).scalars().first()


async def lock_cards(
    session: AsyncSession, shop_id: uuid.UUID, card_ids: Sequence[uuid.UUID]
) -> list[ActionCard]:
    if not card_ids:
        return []
    return list((await session.execute(lock_statement(shop_id, card_ids))).scalars())


async def runs_by_card(
    session: AsyncSession, shop_id: uuid.UUID, card_ids: Sequence[uuid.UUID]
) -> dict[uuid.UUID, list[WorkflowRun]]:
    """Each card's runs, oldest first."""
    if not card_ids:
        return {}
    rows = await session.execute(
        select(WorkflowRun)
        .where(WorkflowRun.shop_id == shop_id, WorkflowRun.action_card_id.in_(list(card_ids)))
        .order_by(WorkflowRun.created_at, WorkflowRun.id)
        # a run another transaction moved (a worker start, a cancel) is read as it is now
        .execution_options(populate_existing=True)
    )
    out: dict[uuid.UUID, list[WorkflowRun]] = {cid: [] for cid in card_ids}
    for run in rows.scalars():
        assert run.action_card_id is not None
        out.setdefault(run.action_card_id, []).append(run)
    for runs in out.values():
        # a retry inserted in the same second as the try before it sorts after it by its start
        runs.sort(key=lambda r: (r.created_at, r.started_at or datetime.min))
    return out


async def writes_by_run(
    session: AsyncSession, shop_id: uuid.UUID, run_ids: Sequence[uuid.UUID], status: str
) -> dict[uuid.UUID, list[ToolExecution]]:
    """The change writes of ``run_ids`` in ``status``, oldest first."""
    if not run_ids:
        return {}
    rows = await session.execute(
        select(ToolExecution)
        .where(
            ToolExecution.shop_id == shop_id,
            ToolExecution.workflow_run_id.in_(list(run_ids)),
            ToolExecution.tool_name.in_(CHANGE_TOOLS),
            ToolExecution.status == status,
        )
        .order_by(ToolExecution.updated_at)
    )
    out: dict[uuid.UUID, list[ToolExecution]] = {}
    for row in rows.scalars():
        assert row.workflow_run_id is not None
        out.setdefault(row.workflow_run_id, []).append(row)
    return out


async def inputs_for(
    session: AsyncSession, shop_id: uuid.UUID, cards: Sequence[ActionCard]
) -> dict[uuid.UUID, CardInputs]:
    """The facts of each card in four queries (cards, runs, writes, flows + finals)."""
    runs = await runs_by_card(session, shop_id, [c.id for c in cards])
    run_card = {run.id: cid for cid, rs in runs.items() for run in rs}
    run_ids = list(run_card)
    written: dict[uuid.UUID, datetime] = {}
    day0: dict[uuid.UUID, Any] = {}
    measured: set[uuid.UUID] = set()
    if run_ids:
        for run_id, at in await session.execute(
            select(ToolExecution.workflow_run_id, func.min(ToolExecution.updated_at))
            .where(
                ToolExecution.shop_id == shop_id,
                ToolExecution.workflow_run_id.in_(run_ids),
                ToolExecution.tool_name.in_(WRITTEN_TOOLS),
                ToolExecution.status == STATUS_SUCCEEDED,
            )
            .group_by(ToolExecution.workflow_run_id)
        ):
            cid = run_card[run_id]
            written[cid] = min(at, written.get(cid, at))
        for run_id, start in await session.execute(
            select(RunLeverFlow.workflow_run_id, RunLeverFlow.measurement_start).where(
                RunLeverFlow.shop_id == shop_id,
                RunLeverFlow.workflow_run_id.in_(run_ids),
                RunLeverFlow.kind == FLOW_PROMOTION,
                RunLeverFlow.measurement_start.is_not(None),
            )
        ):
            cid = run_card[run_id]
            day0[cid] = min(start, day0.get(cid, start))
        for (run_id,) in await session.execute(
            select(RunMeasurementFinal.workflow_run_id).where(
                RunMeasurementFinal.shop_id == shop_id,
                RunMeasurementFinal.workflow_run_id.in_(run_ids),
            )
        ):
            measured.add(run_card[run_id])
    out: dict[uuid.UUID, CardInputs] = {}
    for card in cards:
        meta = meta_of(card)
        out[card.id] = CardInputs(
            method=plan_module.method_of(meta, lever_of(card)),
            meta=meta,
            approved_at=card.approved_at,
            written_at=written.get(card.id),
            promotion_day0=day0.get(card.id),
            measured=card.id in measured,
        )
    return out
