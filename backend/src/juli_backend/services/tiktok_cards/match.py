"""Seller changes found on TikTok that execute an open TikTok card (D419, Q111).

Called once per recorded ``external_changes`` row (``product_history.store.record_change``,
in the caller's transaction, inside a SAVEPOINT; never raises):

* **listing** (L10): a ``seller_change`` field (title, description, cover, per-SKU price) of a
  content / price change on a product whose open ``api`` card (scheduled, approved, overdue)
  targets that field AND that value: the card is executed at TikTok's update time (day 0 = that
  VN day) and its pending start is cancelled. The card's target is its stored
  ``lifecycle.target`` (``{field: value}``), else the latest drafted write of its runs
  (``tool_executions.payload_json``).
* **outside change** (Q114 / D420 F1, detect, don't block): a ``seller_change`` field with no
  value match that an open card not yet started would change (its target's fields, else its
  lever's): the new value and TikTok's time are stored on the card beside Juli's planned value
  (``lifecycle.outside_changes``) and shown on it. Nothing is cancelled, completed or held; the
  start write still runs unless the seller rejects the card.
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
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from juli_backend.models.models import ActionCard, Product, ToolExecution, WorkflowRun
from juli_backend.services.shop_proposals import lifecycle
from juli_backend.services.tiktok_cards import compare, jobs, store
from juli_backend.services.tiktok_cards import facts as facts_module
from juli_backend.services.tiktok_cards import plan as plan_module

logger = logging.getLogger(__name__)

#: listing fields a TikTok ``api`` card writes and a seller change can match by value
MATCHED_FIELDS: tuple[str, ...] = compare.FIELDS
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


#: what Juli's own TikTok creations leave in the ledger: ``(tool, outcome key)``
CREATED_PRODUCT = ("create_product", "tiktok_product_id")
CREATED_DISCOUNT = ("create_product_discount", "activity_id")


async def juli_created(
    session: AsyncSession, shop_id: uuid.UUID, created: tuple[str, str], value: str
) -> tuple[bool, uuid.UUID | None]:
    """``(True, card id)`` when a succeeded Juli creation write of this shop produced ``value``.

    ``created`` is :data:`CREATED_PRODUCT` or :data:`CREATED_DISCOUNT`: the tool and the key of its
    outcome that holds the new TikTok id. The webhook that reports the new product or discount is
    Juli's own write coming back, not a seller change.
    """
    tool, key = created
    rows = (
        await session.execute(
            select(ToolExecution.outcome_json, WorkflowRun.action_card_id)
            .outerjoin(WorkflowRun, WorkflowRun.id == ToolExecution.workflow_run_id)
            .where(
                ToolExecution.shop_id == shop_id,
                ToolExecution.tool_name == tool,
                ToolExecution.status == store.STATUS_SUCCEEDED,
                ToolExecution.outcome_json.contains(value),
            )
            .order_by(ToolExecution.updated_at.desc())
        )
    ).all()
    for outcome_json, card_id in rows:
        try:
            outcome = json.loads(outcome_json or "{}")
        except json.JSONDecodeError:
            continue
        if isinstance(outcome, Mapping) and str(outcome.get(key)) == value:
            return True, card_id
    return False, None


async def card_ids_of_runs(
    session: AsyncSession, shop_id: uuid.UUID, run_ids: Iterable[uuid.UUID]
) -> dict[uuid.UUID, uuid.UUID]:
    """``{run id: card id}`` of the runs that belong to a card (one query)."""
    ids = list(run_ids)
    if not ids:
        return {}
    rows = await session.execute(
        select(WorkflowRun.id, WorkflowRun.action_card_id).where(
            WorkflowRun.shop_id == shop_id,
            WorkflowRun.id.in_(ids),
            WorkflowRun.action_card_id.is_not(None),
        )
    )
    return {run_id: card_id for run_id, card_id in rows.all() if card_id is not None}


#: D524 (2) / Q185: an approved card that is not closed expires this long after the later of its
#: approval and its planned start (``lifecycle.overdue_clock_start``, the overdue close's clock); a
#: change after that is never attributed to Juli by the open-card rule
OPEN_CARD_EXPIRY = lifecycle.OVERDUE_CLOSE_AFTER


def _naive_utc(value: datetime) -> datetime:
    return value.astimezone(UTC).replace(tzinfo=None) if value.tzinfo is not None else value


def open_card_at(card: ActionCard, at: datetime) -> bool:
    """The card is on its open execution at ``at``: approved (``approved_at`` set), not closed
    by then (a close dated after ``at`` does not reach back), and ``at`` is less than
    :data:`OPEN_CARD_EXPIRY` after the later of the approval and 00:00 VN of the planned start
    (``lifecycle.overdue_clock_start``, the clock of the ``overdue`` close of D524 / D526 / Q185,
    so both end the window at the same moment; the approval alone when the card has no plan)."""
    if card.approved_at is None:
        return False
    moment = _naive_utc(at)
    closed = plan_module.block(store.meta_of(card)).get("closed_at")
    if closed:
        try:
            closed_at = _naive_utc(datetime.fromisoformat(str(closed)))
        except ValueError:
            return False
        if closed_at <= moment:
            return False
    start, _ = plan_module.planned_window(store.meta_of(card), card.approved_at)
    since = lifecycle.overdue_clock_start(_naive_utc(card.approved_at), start)
    return moment < since + OPEN_CARD_EXPIRY


async def open_execution_runs(
    session: AsyncSession, shop_id: uuid.UUID, run_ids: Iterable[uuid.UUID], *, at: datetime
) -> set[uuid.UUID]:
    """The runs whose card is still on its open execution at ``at`` (:func:`open_card_at`).

    A listing edit can sit in TikTok review for days; while the card is open, a read that shows
    the value Juli wrote is Juli's however old the write row is (the look-back does not apply).
    """
    by_run = await card_ids_of_runs(session, shop_id, run_ids)
    if not by_run:
        return set()
    cards = await store.lifecycle_cards(session, shop_id, set(by_run.values()))
    open_cards = {c.id for c in cards if open_card_at(c, at)}
    return {run_id for run_id, card_id in by_run.items() if card_id in open_cards}


@dataclass(frozen=True)
class OpenRunWrite:
    """What a running Juli write run is about to put on a product."""

    run_id: uuid.UUID
    card_id: uuid.UUID | None
    wanted: dict[str, Any]


#: a read dated up to this long outside a run's window still belongs to it (clock skew)
RUN_WINDOW_SKEW = timedelta(hours=1)


def _in_run_window(
    started: datetime | None, completed: datetime | None, at: datetime | None
) -> bool:
    """``at`` falls inside the run's window (its start and completion, each with the skew)."""
    if at is None:
        return completed is None
    moment = _naive_utc(at)
    if started is not None and moment < _naive_utc(started) - RUN_WINDOW_SKEW:
        return False
    return completed is None or moment <= _naive_utc(completed) + RUN_WINDOW_SKEW


async def open_run_writes(
    session: AsyncSession,
    shop_id: uuid.UUID,
    tiktok_product_id: str,
    *,
    at: datetime | None = None,
) -> list[OpenRunWrite]:
    """The product's Juli write runs that were open at ``at`` and the values they send.

    A read can land between the vendor write and the ``run_write_values`` INSERT; the table is
    append-only, so the read has to be labelled from the run that was open. Open = queued or
    running, or (F1) already completed but its window (start .. completion, with the clock skew)
    holds ``at``, the TikTok time of the read: the run finished after the change landed.
    """
    rows = (
        await session.execute(
            select(
                WorkflowRun.id,
                WorkflowRun.action_card_id,
                ToolExecution.payload_json,
                WorkflowRun.status,
                WorkflowRun.started_at,
                WorkflowRun.completed_at,
            )
            .join(ToolExecution, ToolExecution.workflow_run_id == WorkflowRun.id)
            .join(Product, Product.id == WorkflowRun.product_id)
            .where(
                WorkflowRun.shop_id == shop_id,
                Product.shop_id == shop_id,
                Product.tiktok_product_id == tiktok_product_id,
                ToolExecution.tool_name.in_(store.CHANGE_TOOLS),
                ToolExecution.status != store.STATUS_FAILED,
            )
        )
    ).all()
    out: list[OpenRunWrite] = []
    for run_id, card_id, payload_json, status, started, completed in rows:
        live = str(getattr(status, "value", status)) in ("queued", "running")
        if not live and not (
            at is not None and completed is not None and _in_run_window(started, completed, at)
        ):
            continue
        try:
            payload = json.loads(payload_json or "{}")
        except json.JSONDecodeError:
            continue
        if isinstance(payload, Mapping):
            out.append(OpenRunWrite(run_id, card_id, compare.wanted_of(payload)))
    return out


def _same_title(left: Any, right: Any) -> bool:
    """Titles equal ignoring case and spacing (TikTok re-flows whitespace)."""
    a, b = (
        " ".join(str(left or "").split()).casefold(),
        " ".join(str(right or "").split()).casefold(),
    )
    return bool(a) and a == b


def _intended_arguments(state: Any) -> Mapping[str, Any]:
    """The call a run's CONFIRM click froze (``state.pending_confirmation.arguments``)."""
    pending = state.get("pending_confirmation") if isinstance(state, Mapping) else None
    arguments = pending.get("arguments") if isinstance(pending, Mapping) else None
    return arguments if isinstance(arguments, Mapping) else {}


async def open_creation(
    session: AsyncSession,
    shop_id: uuid.UUID,
    created: tuple[str, str],
    *,
    at: datetime,
    title: str | None = None,
    product_ids: Iterable[str] = (),
) -> tuple[bool, uuid.UUID | None]:
    """``(True, card id)`` when an in-flight Juli creation call at ``at`` is what the webhook shows.

    The webhook that reports a new product or discount can arrive before the ledger row of the
    creation is marked succeeded (the tool reads the new object back first), so
    :func:`juli_created` finds no id yet. The in-flight claim row (tool of ``created``, not yet
    succeeded or failed, on a queued or running run, claimed before ``at`` plus the skew) is the
    evidence, matched to the webhook by the call the run is about to make
    (``run.state.pending_confirmation.arguments``): a product by its ``title`` (case and spacing
    ignored), a discount by one of its ``product_ids``. No match, no intended values, or matches
    from two different cards (ambiguous): nothing is claimed and the change stays a seller's.
    """
    tool, _ = created
    rows = (
        await session.execute(
            select(ToolExecution.created_at, WorkflowRun.action_card_id, WorkflowRun.state)
            .join(WorkflowRun, WorkflowRun.id == ToolExecution.workflow_run_id)
            .where(
                ToolExecution.shop_id == shop_id,
                ToolExecution.tool_name == tool,
                ToolExecution.status.notin_((store.STATUS_SUCCEEDED, store.STATUS_FAILED)),
                WorkflowRun.status.in_(("queued", "running")),
            )
        )
    ).all()
    moment = _naive_utc(at) + RUN_WINDOW_SKEW
    shown = {str(pid) for pid in product_ids if pid}
    cards: set[uuid.UUID | None] = set()
    for claimed, card_id, state in rows:
        if claimed is not None and _naive_utc(claimed) > moment:
            continue
        wanted = _intended_arguments(state)
        if tool == CREATED_PRODUCT[0]:
            hit = title is not None and _same_title(wanted.get("title"), title)
        else:
            ids = wanted.get("product_ids")
            hit = isinstance(ids, list) and bool(shown & {str(i) for i in ids})
        if hit:
            cards.add(card_id)
    if len(cards) != 1:
        return False, None
    return True, next(iter(cards))


async def _drafted_target(
    session: AsyncSession,
    shop_id: uuid.UUID,
    card_in: facts_module.CardInputs,
    runs: list[WorkflowRun],
) -> dict[str, Any]:
    """The card's target in ``compare.wanted_of`` form (``{}`` when nothing was drafted)."""
    stored = plan_module.block(card_in.meta).get("target")
    if isinstance(stored, Mapping):
        return compare.wanted_of(stored)
    if not runs:
        return {}
    row = (
        await session.execute(
            select(ToolExecution.payload_json, ToolExecution.workflow_run_id)
            .where(
                ToolExecution.shop_id == shop_id,
                ToolExecution.workflow_run_id.in_([r.id for r in runs]),
                ToolExecution.tool_name.in_(store.CHANGE_TOOLS),
            )
            .order_by(ToolExecution.created_at.desc())
            .limit(1)
        )
    ).one_or_none()
    if row is None:
        return {}
    try:
        payload = json.loads(row.payload_json or "{}")
    except json.JSONDecodeError:
        return {}
    if not isinstance(payload, Mapping):
        return {}
    from juli_backend.services.agent.tools.product import sku_ref_map

    # B9: the writing run's own closed sku_ref map (its product read, kept in its state)
    run = next((r for r in runs if r.id == row.workflow_run_id), None)
    detail = (
        run.state.get("product_detail")
        if run is not None and isinstance(run.state, Mapping)
        else None
    )
    return compare.wanted_of(payload, sku_ref_map(detail))


async def _snapshot_of(session: AsyncSession, change: Any) -> Any | None:
    from juli_backend.models.history import ProductSnapshot

    raw = (change.details or {}).get("snapshot_id")
    try:
        snapshot_id = uuid.UUID(str(raw)) if raw else None
    except ValueError:
        return None
    if snapshot_id is None:
        return None
    return await session.get(ProductSnapshot, snapshot_id)


async def _note_outside(
    session: AsyncSession,
    change: Any,
    card: ActionCard,
    fields: list[str],
    state: Any,
    snap: Any,
    target: Mapping[str, Any],
    *,
    now: datetime,
) -> None:
    """F1: store the seller's new value of ``fields`` on the card, beside Juli's planned value
    (under the card's row lock); the card's stored API fields are refreshed."""
    locked = await store.lock_card(session, change.shop_id, card.id)
    if locked is None:
        return
    life = plan_module.block(store.meta_of(locked))
    if life.get("started_at"):
        return
    outside = dict(life.get(facts_module.OUTSIDE_KEY) or {})
    at = lifecycle.utc_naive(change.occurred_at).isoformat()
    for name in fields:
        outside[name] = {
            "value": compare.shown_value(
                state, name, snap.description, target.get("price"), list(snap.skus or [])
            ),
            "at": at,
            "planned": compare.planned_value(name, target.get(name)),
        }
    store.set_meta(locked, {plan_module.META_KEY: {**life, facts_module.OUTSIDE_KEY: outside}})
    await session.flush()
    await jobs.refresh_fields(session, change.shop_id, now=now, card_ids=[locked.id])


async def match_listing_change(
    session: AsyncSession, change: Any, *, now: datetime
) -> list[uuid.UUID]:
    """L10: the ``api`` cards this seller change executed; F1: the outside changes it noted on
    the open cards it did not execute (module docstring)."""
    from juli_backend.services.product_history.store import product_fields_of_snapshot

    labels = dict(change.field_attribution or {})
    seller_fields = [f for f in MATCHED_FIELDS if labels.get(f) == SELLER_CHANGE]
    if not seller_fields or change.tiktok_product_id is None:
        return []
    snap = await _snapshot_of(session, change)
    if snap is None:
        return []
    state = product_fields_of_snapshot(snap)
    today = lifecycle.vn_day(lifecycle.utc_naive(now))
    executed: list[uuid.UUID] = []
    for card, card_in, runs in await _open_cards(
        session, change.shop_id, str(change.tiktok_product_id), plan_module.METHOD_API, today
    ):
        target = await _drafted_target(session, change.shop_id, card_in, runs)
        hits = [
            f
            for f in seller_fields
            if f in target
            and compare.field_verdict(state, f, target[f], list(snap.skus or [])) == compare.LANDED
        ]
        if not hits:
            if not plan_module.block(card_in.meta).get("started_at"):
                wanted = compare.card_fields(store.lever_of(card), target)
                noted = [f for f in seller_fields if f in wanted]
                if noted:
                    await _note_outside(session, change, card, noted, state, snap, target, now=now)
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
    try:
        # F6: computed inside the guard (an odd row's time must not fail record_change either)
        moment = lifecycle.utc_naive(
            now or change.detected_at or datetime.now(UTC).replace(tzinfo=None)
        )
        async with session.begin_nested():
            if change.kind == KIND_PROMOTION:
                done = await match_promotion_change(session, change, now=moment)
            else:
                done = await match_listing_change(session, change, now=moment)
    except Exception as exc:  # the hook never fails a product-history read
        logger.warning(
            "tiktok_card_match_failed",
            extra={
                "shop_id": str(getattr(change, "shop_id", None)),
                "error_type": type(exc).__name__,
            },
        )
        return
    if done:
        logger.info(
            "tiktok_card_executed_by_change",
            extra={"shop_id": str(change.shop_id), "cards": [str(c) for c in done]},
        )
