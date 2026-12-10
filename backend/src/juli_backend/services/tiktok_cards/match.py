"""Seller changes found on TikTok that execute an open TikTok card (D419, Q111).

Called once per recorded ``external_changes`` row (``product_history.store.record_change``,
in the caller's transaction, inside a SAVEPOINT; never raises):

* **listing** (L10): a ``seller_change`` field of a content / price change on a product whose
  open ``api`` card (scheduled, approved, overdue) targets that field AND that value: the card is
  executed at TikTok's update time (day 0 = that VN day) and its pending start is cancelled. The
  card's target is its stored ``lifecycle.target`` (``{field: value}``), else the latest drafted
  write of its runs (``tool_executions.payload_json``); a card with neither matches nothing (Q114).
* **promotion** (L11): a new promotion (``[<type>, "start"]``) on a product whose open
  verify-only card has a lever covering that activity type, beginning on or before the card's
  planned end: the card is executed at the promotion's begin date, the run's lever flow records
  it as found (measurement day 0 = begin date), exactly as "Tôi đã áp dụng" would.

A change that matches no card changes nothing here (the ``seller_change`` annotation stays).
"""

from __future__ import annotations

import json
import logging
import uuid
from collections.abc import Mapping
from datetime import UTC, date, datetime
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from juli_backend.models.models import ActionCard, Product, ToolExecution, WorkflowRun
from juli_backend.services.shop_proposals import lifecycle
from juli_backend.services.tiktok_cards import facts as facts_module
from juli_backend.services.tiktok_cards import jobs, store
from juli_backend.services.tiktok_cards import plan as plan_module

logger = logging.getLogger(__name__)

#: listing fields a TikTok ``api`` card writes and a seller change can match by value
MATCHED_FIELDS: tuple[str, ...] = ("title", "description")
SELLER_CHANGE = "seller_change"
KIND_PROMOTION = "promotion"
VERB_START = "start"


async def _open_cards(
    session: AsyncSession, shop_id: uuid.UUID, tiktok_product_id: str, method: str, today: date
) -> list[tuple[ActionCard, facts_module.CardInputs, list[WorkflowRun]]]:
    """The product's TikTok cards of ``method`` that are not executed and not closed."""
    product_ids = list(
        (
            await session.execute(
                select(Product.id).where(
                    Product.shop_id == shop_id, Product.tiktok_product_id == tiktok_product_id
                )
            )
        ).scalars()
    )
    if not product_ids:
        return []
    card_ids = set(
        (
            await session.execute(
                select(WorkflowRun.action_card_id).where(
                    WorkflowRun.shop_id == shop_id,
                    WorkflowRun.product_id.in_(product_ids),
                    WorkflowRun.action_card_id.is_not(None),
                )
            )
        ).scalars()
    )
    cards = await store.lifecycle_cards(session, shop_id, [c for c in card_ids if c is not None])
    inputs = await store.inputs_for(session, shop_id, cards)
    runs = await store.runs_by_card(session, shop_id, [c.id for c in cards])
    out = []
    for card in cards:
        card_in = inputs[card.id]
        facts = facts_module.card_facts(card_in, today)
        if card_in.method != method or facts.closed_at is not None:
            continue
        if facts.status != "approved":
            continue
        out.append((card, card_in, runs.get(card.id, [])))
    return out


async def _drafted_target(
    session: AsyncSession,
    shop_id: uuid.UUID,
    card_in: facts_module.CardInputs,
    runs: list[WorkflowRun],
) -> dict[str, str]:
    stored = plan_module.block(card_in.meta).get("target")
    if isinstance(stored, Mapping):
        return {str(k): str(v) for k, v in stored.items() if v is not None}
    if not runs:
        return {}
    row = (
        await session.execute(
            select(ToolExecution.payload_json)
            .where(
                ToolExecution.shop_id == shop_id,
                ToolExecution.workflow_run_id.in_([r.id for r in runs]),
                ToolExecution.tool_name.in_(store.CHANGE_TOOLS),
            )
            .order_by(ToolExecution.created_at.desc())
            .limit(1)
        )
    ).scalar_one_or_none()
    try:
        payload = json.loads(row or "{}")
    except json.JSONDecodeError:
        return {}
    if not isinstance(payload, Mapping):
        return {}
    return {f: str(payload[f]) for f in MATCHED_FIELDS if payload.get(f) is not None}


async def _snapshot_hashes(session: AsyncSession, change: Any) -> Any | None:
    from juli_backend.models.history import ProductSnapshot
    from juli_backend.services.product_history.store import product_fields_of_snapshot

    raw = (change.details or {}).get("snapshot_id")
    try:
        snapshot_id = uuid.UUID(str(raw)) if raw else None
    except ValueError:
        return None
    if snapshot_id is None:
        return None
    snap = await session.get(ProductSnapshot, snapshot_id)
    return product_fields_of_snapshot(snap) if snap is not None else None


async def match_listing_change(
    session: AsyncSession, change: Any, *, now: datetime
) -> list[uuid.UUID]:
    """L10: the ``api`` cards this seller change executed (module docstring)."""
    from juli_backend.services.product_history.normalize import field_value_hash

    labels = dict(change.field_attribution or {})
    seller_fields = [f for f in MATCHED_FIELDS if labels.get(f) == SELLER_CHANGE]
    if not seller_fields or change.tiktok_product_id is None:
        return []
    state = await _snapshot_hashes(session, change)
    if state is None:
        return []
    today = lifecycle.vn_day(lifecycle.utc_naive(now))
    executed: list[uuid.UUID] = []
    for card, card_in, runs in await _open_cards(
        session, change.shop_id, str(change.tiktok_product_id), plan_module.METHOD_API, today
    ):
        target = await _drafted_target(session, change.shop_id, card_in, runs)
        hits = [
            f
            for f in seller_fields
            if f in target and field_value_hash(f, target[f]) == state.field_hash(f)
        ]
        if not hits:
            continue
        await jobs.mark_executed(
            session,
            change.shop_id,
            card.id,
            executed_at=change.occurred_at,
            now=now,
            source="tiktok",
        )
        executed.append(card.id)
    return executed


async def _promotion_begin(session: AsyncSession, change: Any) -> date:
    from juli_backend.models.history import PromotionActivity

    activity_id = (change.details or {}).get("activity_id")
    begin: datetime | None = None
    if activity_id:
        begin = (
            await session.execute(
                select(PromotionActivity.begin_time).where(
                    PromotionActivity.shop_id == change.shop_id,
                    PromotionActivity.activity_id == str(activity_id),
                )
            )
        ).scalar_one_or_none()
    return lifecycle.vn_day(begin or change.occurred_at)


def _levers_for(activity_type: object) -> set[str]:
    from juli_backend.services.agent.tools.product import PROMOTION_ACTIVITY_TYPES

    wanted = str(activity_type or "").strip().upper()
    return {lever for lever, types in PROMOTION_ACTIVITY_TYPES.items() if wanted in types}


async def match_promotion_change(
    session: AsyncSession, change: Any, *, now: datetime
) -> list[uuid.UUID]:
    """L11: the verify-only cards this new promotion executed (module docstring)."""
    from juli_backend.services import lever_flows

    fields = list(change.fields or [])
    if change.kind != KIND_PROMOTION or VERB_START not in fields or not change.tiktok_product_id:
        return []
    levers = _levers_for((change.details or {}).get("activity_type"))
    if not levers:
        return []
    begin = await _promotion_begin(session, change)
    today = lifecycle.vn_day(lifecycle.utc_naive(now))
    executed: list[uuid.UUID] = []
    for card, card_in, runs in await _open_cards(
        session, change.shop_id, str(change.tiktok_product_id), plan_module.METHOD_VERIFY, today
    ):
        if store.lever_of(card) not in levers:
            continue
        _, end = plan_module.planned_window(card_in.meta, card_in.approved_at)
        if end is not None and begin > end:
            continue
        for run in runs:
            flow = await lever_flows.get_flow(session, change.shop_id, run.id)
            if flow is None or flow.kind != "promotion" or flow.measurement_start is not None:
                continue
            flow.found = {
                "ref": _promotion_ref((change.details or {}).get("activity_id")),
                "status": str((change.details or {}).get("status") or ""),
                "begin_date": begin.isoformat(),
                "source": "product_history",
            }
            flow.measurement_start = begin
            lever_flows.touch(flow)
        await jobs.mark_executed(
            session,
            change.shop_id,
            card.id,
            executed_at=lifecycle.vn_midnight_utc(begin),
            now=now,
            source="tiktok",
        )
        executed.append(card.id)
    return executed


def _promotion_ref(activity_id: object) -> str | None:
    if not activity_id:
        return None
    from juli_backend.services.product_history.promotions import promotion_ref

    return promotion_ref(str(activity_id))


async def on_external_change(
    session: AsyncSession, change: Any, *, now: datetime | None = None
) -> None:
    """The ``record_change`` hook: one recorded change -> the TikTok cards it executed. Runs in
    a SAVEPOINT; a failure is logged (type only) and never fails the caller."""
    moment = lifecycle.utc_naive(
        now or change.detected_at or datetime.now(UTC).replace(tzinfo=None)
    )
    try:
        async with session.begin_nested():
            if change.kind == KIND_PROMOTION:
                done = await match_promotion_change(session, change, now=moment)
            else:
                done = await match_listing_change(session, change, now=moment)
    except Exception as exc:  # the hook never fails a product-history read
        logger.warning(
            "tiktok_card_match_failed",
            extra={"shop_id": str(change.shop_id), "error_type": type(exc).__name__},
        )
        return
    if done:
        logger.info(
            "tiktok_card_executed_by_change",
            extra={"shop_id": str(change.shop_id), "cards": [str(c) for c in done]},
        )
