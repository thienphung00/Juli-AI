"""Change sets: the unit of measurement when changes run together (P91 D-7, D-8).

A **product change set** is every card of one product executed the same day; a **shop change
set** is every shop-wide card (shop voucher, shop ads budget, ...) executed the same day. A set is
measured against the product's (or the shop's) baseline and compared with the plan's joint
prediction for it (``predicted``, copied from the plan when the set is created).

- **Window.** Chosen per plan (default) and overridable per product before execution and per
  change set after: minimum 3, maximum 90 days, presets 7 / 14 / 28; when nobody chose, the
  shortest preset whose MDE is within 30 % for the product's volume (``plan.window_options``,
  frozen in the plan's aggregate). ``measure.py`` reads the card's ``window_days`` (set from the
  change set) instead of the card's own ``measurement_plan.planned_days``.
- **Executing on a product that is still being measured** is allowed (F7.6). The running set is
  no longer cut: the new set and the running one are ONE group (``running.py``), measured
  together, members listed, never ``clean`` (no calibration). A set an older release cut
  (``cut()``: "đo được N ngày" / "không kết luận") is re-read as a group by the daily job. The
  confirm of a plan still lists the products this happens to (:func:`cut_preview`, rows carry
  ``joins``).
- **Shop-wide cards** are measured at shop level; a product set that overlaps a shop-wide set
  carries ``with_shop_wide`` ("kèm thay đổi toàn shop") and does not calibrate any kind.
"""

from __future__ import annotations

import uuid
from collections.abc import Iterable, Sequence
from datetime import date, datetime, timedelta
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from juli_backend.models.shop_proposals import STATUS_EXECUTED, ShopProposal
from juli_backend.models.shopee_plans import (
    SCOPE_PRODUCT,
    SCOPE_SHOP,
    SET_CUT,
    SET_DONE,
    SET_MEASURING,
    ShopRecoChangeSet,
    ShopRecoPlan,
)
from juli_backend.services.shop_proposals import lifecycle
from juli_backend.services.shop_proposals.cycle import ProposalError
from juli_backend.services.shopee_recommendations import config, plan, store

ERROR_WINDOW = "reco_window_invalid"
ERROR_UNKNOWN_SET = "reco_change_set_not_found"
STATE_RUNNING = "running"
STATE_MEASURED = "measured"
STATE_KEPT = "kept_partial"
STATE_INCONCLUSIVE = "inconclusive"
LABEL_INCONCLUSIVE = "Không kết luận"


def kept_label(days: int) -> str:
    return f"Đo được {days} ngày"


def check_days(days: Any) -> int:
    try:
        return plan.check_window(days)
    except ValueError as exc:
        raise ProposalError(ERROR_WINDOW, 422, str(exc)) from None


def _day(when: datetime) -> date:
    """L5: the VN business day of a naive-UTC moment (an execution at 23:30 UTC is the next day)."""
    return lifecycle.vn_day(when)


def cut_outcome(days_measured: int) -> dict[str, Any]:
    """What a cut measurement keeps: ``>= CUT_MIN_DAYS`` -> "đo được N ngày" (lower confidence),
    fewer -> "không kết luận". Pure."""
    days = max(days_measured, 0)
    if days >= config.CUT_MIN_DAYS:
        return {
            "state": STATE_KEPT,
            "label": kept_label(days),
            "days": days,
            "low_confidence": True,
        }
    return {
        "state": STATE_INCONCLUSIVE,
        "label": LABEL_INCONCLUSIVE,
        "days": days,
        "low_confidence": True,
    }


# ------------------------------------------------------------------------------ the window


def measurement_window_days(
    plan_row: ShopRecoPlan | None,
    plan_aggregate: dict[str, Any] | None,
    product_id: str | None,
    card: dict[str, Any],
) -> tuple[int, str]:
    """``(days, source)``: the product's override in the plan, the plan's default, the auto
    recommendation frozen in the plan's aggregate, else the card's own measurement plan (a card
    that was not in a plan) or the default window."""
    if plan_row is not None:
        override = (plan_row.product_windows or {}).get(product_id or "")
        if override:
            return int(override), "custom"
        if plan_row.window_days:
            return int(plan_row.window_days), "plan"
        for block in (plan_aggregate or {}).get("products", []):
            if block["product_id"] == product_id:
                return int(block["window"]["default_days"]), "auto"
    planned = (card.get("measurement_plan") or {}).get("planned_days")
    return int(planned or config.QUEUE_DEFAULT_PLAN_DAYS), "auto"


def predicted_for(
    plan_row: ShopRecoPlan | None, plan_aggregate: dict[str, Any] | None, product_id: str | None
) -> dict[str, Any]:
    """The plan's joint prediction for this product (or its shop-wide cards), copied onto a set."""
    if plan_row is None or not plan_aggregate:
        return {}
    base = {"plan_id": str(plan_row.id), "plan_code": plan_row.code}
    if product_id is None:
        block = plan_aggregate.get("shop_wide")
        return {**base, "joint": block["joint"], "cards": block["cards"]} if block else base
    for block in plan_aggregate.get("products", []):
        if block["product_id"] == product_id:
            return {
                **base,
                "joint": block["joint"],
                "rel_gmv": block["predicted_rel_gmv"],
                "base_gmv_30d": block["base_gmv_30d"],
                "cards": block["cards"],
            }
    return base


# ------------------------------------------------------------------------------- storage


async def sets_for(
    session: AsyncSession,
    shop_id: uuid.UUID,
    *,
    status: Sequence[str] | None = None,
    product_id: str | None = None,
    scope: str | None = None,
    plan_id: uuid.UUID | None = None,
) -> list[ShopRecoChangeSet]:
    stmt = select(ShopRecoChangeSet).where(ShopRecoChangeSet.shop_id == shop_id)
    if status:
        stmt = stmt.where(ShopRecoChangeSet.status.in_(list(status)))
    if product_id is not None:
        stmt = stmt.where(ShopRecoChangeSet.product_id == product_id)
    if scope is not None:
        stmt = stmt.where(ShopRecoChangeSet.scope == scope)
    if plan_id is not None:
        stmt = stmt.where(ShopRecoChangeSet.plan_id == plan_id)
    return list(
        await session.scalars(stmt.order_by(ShopRecoChangeSet.started_at, ShopRecoChangeSet.id))
    )


async def get(session: AsyncSession, shop_id: uuid.UUID, set_id: uuid.UUID) -> ShopRecoChangeSet:
    row = await session.scalar(
        select(ShopRecoChangeSet).where(
            ShopRecoChangeSet.id == set_id, ShopRecoChangeSet.shop_id == shop_id
        )
    )
    if row is None:
        raise ProposalError(ERROR_UNKNOWN_SET, 404)
    return row


def to_json(cs: ShopRecoChangeSet, *, now: datetime | None = None) -> dict[str, Any]:
    end = _day(cs.started_at) + timedelta(days=cs.window_days)  # VN days (L5)
    left = None
    if cs.status == SET_MEASURING and now is not None:
        left = max((end - _day(lifecycle.utc_naive(now))).days, 0)
    return {
        "id": str(cs.id),
        "scope": cs.scope,
        "product_id": cs.product_id,
        "plan_id": None if cs.plan_id is None else str(cs.plan_id),
        "executed_on": cs.executed_on.isoformat(),
        "started_at": cs.started_at.isoformat(),
        "card_ids": list(cs.card_ids or []),
        "n_cards": len(cs.card_ids or []),
        "window_days": cs.window_days,
        "window_source": cs.window_source,
        "until": end.isoformat(),
        "days_left": left,
        "status": cs.status,
        "with_shop_wide": cs.with_shop_wide,
        "with_shop_wide_label": "Kèm thay đổi toàn shop" if cs.with_shop_wide else None,
        "predicted": cs.predicted,
        "result": cs.result,
        "cut_at": None if cs.cut_at is None else cs.cut_at.isoformat(),
        "cut_days": cs.cut_days,
    }


async def _member_meta(
    session: AsyncSession, shop_id: uuid.UUID, card_ids: Iterable[str], patch: dict[str, Any]
) -> None:
    for cid in card_ids:
        await store.set_meta(session, shop_id, uuid.UUID(str(cid)), patch)


# ---------------------------------------------------------------------- the board reset

LABEL_RESET = "Đã gỡ khỏi bảng"
LABEL_REVERTED = "Đã hoàn tác"


async def drop_card(
    session: AsyncSession,
    shop_id: uuid.UUID,
    card_id: uuid.UUID,
    *,
    now: datetime,
    reverted: bool = False,
) -> int:
    """A card withdrawn by the owner's board reset leaves every running set it is in: its id moves
    to ``result.reset_card_ids`` (history), and a set left with no card ends as "không kết luận"
    (``reset``), never read and never calibrated. ``reverted``: a person undid the change in
    Seller Centre ("Đã hoàn tác"), same treatment, labelled so. Returns the sets touched."""
    cid = str(card_id)
    n = 0
    for cs in await sets_for(session, shop_id, status=[SET_MEASURING]):
        if cid not in (cs.card_ids or []):
            continue
        n += 1
        cs.card_ids = [c for c in cs.card_ids or [] if c != cid]
        result = dict(cs.result or {})
        result["reset_card_ids"] = [*result.get("reset_card_ids", []), cid]
        if not cs.card_ids:
            cs.status = SET_CUT
            cs.cut_at = now
            cs.cut_days = max((_day(now) - _day(cs.started_at)).days, 0)
            result.update(
                {
                    "state": STATE_INCONCLUSIVE,
                    "label": LABEL_REVERTED if reverted else LABEL_RESET,
                    "reset": True,
                    "read": True,
                }
            )
        cs.result = result
        cs.updated_at = now
    await session.flush()
    return n


# ------------------------------------------------------------------------------ cutting


async def cut(
    session: AsyncSession, cs: ShopRecoChangeSet, *, at: datetime, by: str | None = None
) -> dict[str, Any]:
    """End a running measurement on ``at``: the days measured so far decide whether the result is
    kept ("đo được N ngày") or "không kết luận". The member cards stop holding the product."""
    days = max((_day(at) - _day(cs.started_at)).days, 0)
    outcome = cut_outcome(days)
    cs.status = SET_CUT
    cs.cut_at = at
    cs.cut_days = days
    cs.result = {**outcome, "cut_by_change_set": by, "cut_on": _day(at).isoformat()}
    cs.updated_at = at
    await _member_meta(session, cs.shop_id, cs.card_ids or [], {"measure_cut_at": at.isoformat()})
    await session.flush()
    return outcome


async def cut_preview(
    session: AsyncSession,
    shop_id: uuid.UUID,
    products: Iterable[str],
    on: date,
    names: dict[str, str] | None = None,
) -> list[dict[str, Any]]:
    """The running measurements an execution on ``on`` would cut, per product (the confirm
    dialog lists them): the days measured so far and what is kept."""
    wanted = sorted({p for p in products if p})
    if not wanted:
        return []
    out: list[dict[str, Any]] = []
    for cs in await sets_for(session, shop_id, status=[SET_MEASURING], scope=SCOPE_PRODUCT):
        if cs.product_id not in wanted or cs.executed_on >= on:
            continue
        days = (on - _day(cs.started_at)).days
        out.append(
            {
                "product_id": cs.product_id,
                "name": (names or {}).get(str(cs.product_id)),
                "change_set": str(cs.id),
                "started_on": _day(cs.started_at).isoformat(),
                "days_measured": days,
                "window_days": cs.window_days,
                "joins": True,
                **cut_outcome(days),
            }
        )
    return out


# ---------------------------------------------------------------------------- attaching


async def _shop_wide_flag(
    session: AsyncSession, shop_id: uuid.UUID, product_on: date, exclude: uuid.UUID | None = None
) -> bool:
    """A product set executed on ``product_on`` is "kèm thay đổi toàn shop" when a shop-wide set
    is inside its window then (started on or before that day, not ended)."""
    for cs in await sets_for(session, shop_id, scope=SCOPE_SHOP):
        if (
            cs.id == exclude
            or cs.status == SET_CUT
            and _day(cs.cut_at or cs.started_at) < product_on
        ):
            continue
        if cs.executed_on <= product_on <= cs.executed_on + timedelta(days=cs.window_days):
            return True
    return False


async def _live_members(session: AsyncSession, cs: ShopRecoChangeSet, *, exclude: str) -> list[str]:
    """The set's cards that may be measured again: still executed and not reset / reverted."""
    reset = set((cs.result or {}).get("reset_card_ids", []))
    keep: list[str] = []
    for member in cs.card_ids or []:
        if member == exclude or member in reset:
            continue
        p = await session.get(ShopProposal, uuid.UUID(str(member)))
        if p is not None and p.status == STATUS_EXECUTED:
            keep.append(str(member))
    return keep


def _reopen(
    cs: ShopRecoChangeSet,
    card_id: str,
    members: list[str],
    *,
    executed_at: datetime,
    now: datetime,
) -> None:
    """Back to measuring with the live members and the new card: the clock restarts at its
    ``executed_at``; the cut / read marks and the previous result go, the ids of the reset or
    reverted cards stay as history (``result.reset_card_ids``) so they never come back."""
    kept = {k: v for k, v in (cs.result or {}).items() if k == "reset_card_ids"}
    cs.status = SET_MEASURING
    cs.cut_at = None
    cs.cut_days = None
    cs.started_at = executed_at
    cs.card_ids = [*members, card_id]
    cs.result = kept or None
    cs.updated_at = now


async def attach_execution(
    session: AsyncSession,
    shop_id: uuid.UUID,
    proposal: ShopProposal,
    card: dict[str, Any],
    *,
    executed_at: datetime,
    now: datetime,
) -> ShopRecoChangeSet:
    """A card was executed: put it in the change set of its product (or the shop) for that day,
    creating the set (and cutting the product's running measurement) when it is the first."""
    product = proposal.item_id if proposal.subject_type == "item" else None
    scope = SCOPE_PRODUCT if product else SCOPE_SHOP
    day = _day(executed_at)
    plan_row = None
    aggregate = None
    if proposal.lever_plan_id is not None:
        plan_row = await session.get(ShopRecoPlan, proposal.lever_plan_id)
        aggregate = None if plan_row is None else plan_row.aggregate
    same_day = [
        cs
        for cs in await sets_for(session, shop_id, product_id=product, scope=scope)
        if cs.executed_on == day
    ]
    # one set per (product, day) (unique index): a measuring set takes the card in; a set in ANY
    # other status (cut: the day's only card was undone; done: its window closed) is re-opened for
    # it, so no path inserts a second row (F1.1).
    existing = sorted(same_day, key=lambda c: c.status != SET_MEASURING)
    cid = str(proposal.id)
    if existing:
        cs = existing[0]
        if cs.status != SET_MEASURING:
            members = await _live_members(session, cs, exclude=cid)
            _reopen(cs, cid, members, executed_at=executed_at, now=now)
            await _member_meta(session, shop_id, cs.card_ids, {"measure_cut_at": None})
        elif cid not in (cs.card_ids or []):
            cs.card_ids = [*(cs.card_ids or []), cid]
            cs.updated_at = now
    else:
        days, source = measurement_window_days(plan_row, aggregate, product, card)
        cs = ShopRecoChangeSet(
            id=uuid.uuid4(),
            shop_id=shop_id,
            plan_id=proposal.lever_plan_id,
            scope=scope,
            product_id=product,
            executed_on=day,
            started_at=executed_at,
            card_ids=[cid],
            window_days=days,
            window_source=source,
            status=SET_MEASURING,
            with_shop_wide=False,
            predicted=predicted_for(plan_row, aggregate, product),
            created_at=now,
            updated_at=now,
        )
        session.add(cs)
        await session.flush()
        # F7.6: a set still measuring on this product (or the shop) is NOT cut: the new set joins
        # it as one group (``running.regroup``, run right after and by the daily job).
        if scope == SCOPE_PRODUCT:
            cs.with_shop_wide = await _shop_wide_flag(session, shop_id, day)
        else:  # product sets started inside this shop-wide set's window now carry the flag
            for other in await sets_for(session, shop_id, scope=SCOPE_PRODUCT):
                if day <= other.executed_on <= day + timedelta(days=cs.window_days):
                    other.with_shop_wide = True
    await _member_meta(
        session,
        shop_id,
        [cid],
        {"change_set": str(cs.id), "window_days": cs.window_days, "plan_days": cs.window_days},
    )
    await session.flush()
    return cs


async def set_window(
    session: AsyncSession, shop_id: uuid.UUID, set_id: uuid.UUID, days: int, *, now: datetime
) -> ShopRecoChangeSet:
    """Override the window of one running change set (3..90 days)."""
    n = check_days(days)
    cs = await get(session, shop_id, set_id)
    if cs.status != SET_MEASURING:
        raise ProposalError(
            "reco_change_set_closed", 409, f"a {cs.status} change set has no window"
        )
    cs.window_days = n
    cs.window_source = "custom"
    cs.updated_at = now
    await _member_meta(session, shop_id, cs.card_ids or [], {"window_days": n, "plan_days": n})
    await session.flush()
    return cs


__all__ = [
    "SET_CUT",
    "SET_DONE",
    "SET_MEASURING",
    "attach_execution",
    "check_days",
    "cut",
    "cut_outcome",
    "cut_preview",
    "kept_label",
    "measurement_window_days",
    "set_window",
    "sets_for",
    "to_json",
]
