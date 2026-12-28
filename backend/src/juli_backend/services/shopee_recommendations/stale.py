"""Staleness: which open recommendations an input change (Step 4's seller import) affects,
and the re-run of only those.

``mark_stale_for(session, shop_id, product_ids=..., sku_ids=..., shop_wide=...)`` is the
function the importer calls (through ``shop_inputs.register_recompute_hook`` -- this package
registers :func:`on_stale_request` at import). It flags open cards (``draft`` / ``sent`` /
``changes_requested`` / ``approved``) whose products or SKUs changed -- or, shop-wide (margin
target / marketing cap changes), every card of a target-sensitive family -- in
``action_cards.metadata_json`` (``stale`` + reason + time). It writes nothing else and returns
the number flagged. ``rerun_stale`` then recomputes ONLY those cards: a draft is replaced, a
sent / changes-requested one is revised through ADR-118's ``revise`` (the old text stays what
the client saw); an approved one is left as approved and stays flagged for a person to review.
"""

from __future__ import annotations

import json
import logging
import uuid
from collections.abc import Iterable
from datetime import UTC, date, datetime
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from juli_backend.core.observability import describe_error as describe
from juli_backend.domains.decisions import facade as decisions
from juli_backend.models.models import ActionCard
from juli_backend.models.shop_proposals import (
    STATUS_APPROVED,
    STATUS_CHANGES_REQUESTED,
    STATUS_DRAFT,
    STATUS_SENT,
    ShopProposal,
)
from juli_backend.services.ingest import events
from juli_backend.services.ingest.item_ids import UNRESOLVED_PREFIX, is_placeholder_item
from juli_backend.services.shop_inputs.affected import StaleRequest
from juli_backend.services.shop_proposals import cycle as proposals
from juli_backend.services.shopee_recommendations import freshness, product_queue, store
from juli_backend.services.shopee_recommendations.cards import proposal_fields
from juli_backend.services.shopee_recommendations.env import RecoEnv

logger = logging.getLogger(__name__)

OPEN = (STATUS_DRAFT, STATUS_SENT, STATUS_CHANGES_REQUESTED, STATUS_APPROVED)
#: Families judged against the operating floor / spend cap: a shop-wide target change moves them.
TARGET_SENSITIVE_FAMILIES = ("promotion", "voucher", "sale", "ads", "combo", "mega_sale")
REASON = "seller_inputs_changed"


def _sku_matches(card_skus: Iterable[str], items: Iterable[str], wanted: set[str]) -> bool:
    card_set = set(card_skus)
    if card_set & wanted:
        return True
    for w in wanted:  # "item_id:variation_id" scope of an imported rule
        head = w.split(":", 1)[0]
        if head in set(items):
            return True
    return False


async def mark_stale_for(
    session: AsyncSession,
    shop_id: uuid.UUID,
    product_ids: Iterable[str] | None = None,
    sku_ids: Iterable[str] | None = None,
    *,
    shop_wide: bool = False,
    reason: str = REASON,
    now: datetime | None = None,
) -> int:
    """Flag the open cards affected by a change to these products / SKUs (or shop-wide)."""
    items = {str(i) for i in (product_ids or ())}
    skus = {str(s) for s in (sku_ids or ())}
    if not items and not skus and not shop_wide:
        return 0
    rows = (
        await session.execute(
            select(ShopProposal.id, ActionCard)
            .join(ActionCard, ActionCard.id == ShopProposal.id)
            .where(
                ShopProposal.shop_id == shop_id,
                ActionCard.status == store.CARD_STATUS,
                ShopProposal.status.in_(OPEN),
            )
        )
    ).all()
    n = 0
    for _, card_row in rows:
        meta = json.loads(card_row.metadata_json or "{}")
        payload_items = set(meta.get("locked_items", []))
        hit = bool(items & payload_items)
        if not hit and skus:
            payload = await store.card_payload(session, shop_id, card_row.id)
            card_skus = (payload or {}).get("scope", {}).get("sku_ids", [])
            hit = _sku_matches(card_skus, payload_items, skus)
        if not hit and shop_wide and meta.get("family") in TARGET_SENSITIVE_FAMILIES:
            hit = True
        if hit and not meta.get("stale"):
            meta.update(
                {
                    "stale": True,
                    "stale_reason": reason,
                    "stale_at": (now or datetime.now(UTC).replace(tzinfo=None)).isoformat(),
                }
            )
            card_row.metadata_json = json.dumps(meta)
            await decisions.writer.follow_meta(session, card_row.shop_id, card_row.id, meta)
            n += 1
        elif hit:
            n += 1
    await session.flush()
    return n


async def on_stale_request(
    session: AsyncSession, shop_id: uuid.UUID, request: StaleRequest
) -> None:
    """The ``shop_inputs`` hook: SKU ids and item ids arrive together in ``item_ids``."""
    ids = list(request.item_ids)
    await mark_stale_for(
        session,
        shop_id,
        product_ids=ids,
        sku_ids=ids,
        shop_wide=request.shop_wide,
        reason=request.reason,
        now=request.changed_at,
    )
    # ETL-R2: once the write has committed, the shop's job chain recomputes what it touched (its
    # signals and cards steps; an input write has no gold day to rebuild).
    events.emit(session, events.input_changed(shop_id, request.changed_at))


async def stale_cards(session: AsyncSession, shop_id: uuid.UUID) -> list[uuid.UUID]:
    out: list[uuid.UUID] = []
    rows = (
        await session.execute(
            select(ActionCard.id, ActionCard.metadata_json)
            .join(ShopProposal, ShopProposal.id == ActionCard.id)
            .where(
                ShopProposal.shop_id == shop_id,
                ActionCard.status == store.CARD_STATUS,
                ShopProposal.status.in_(OPEN),
            )
        )
    ).all()
    for cid, meta in rows:
        if json.loads(meta or "{}").get("stale"):
            out.append(cid)
    return out


async def rerun_stale(
    session: AsyncSession,
    shop_id: uuid.UUID,
    *,
    now: datetime,
    resend: bool = False,
    env: RecoEnv | None = None,
) -> dict[str, Any]:
    """Recompute only the flagged cards on a fresh environment. Returns the counts.

    ``resend``: a card the shop had been sent comes back as a sent card (the automatic refresh), not
    as a draft Ops must send again, so the seller never loses it."""
    from juli_backend.services.shopee_recommendations.loader import load_env

    now = now.replace(tzinfo=None)
    ids = await stale_cards(session, shop_id)
    counts: dict[str, Any] = {
        "stale": len(ids),
        "replaced": 0,
        "revised": 0,
        "kept_approved": 0,
        "dropped": 0,
        "skipped_missing_item": 0,
        "failed_cards": 0,
        "failed_reasons": {},
    }
    if not ids:
        return counts
    env = env or await load_env(session, shop_id, now=now)
    if env is None:
        return counts
    for cid in ids:
        # one card, one SAVEPOINT: a card that fails is rolled back alone (left unchanged),
        # counted and logged (type / step / frames, never values); the other cards and the
        # shop's commit go on
        try:
            async with session.begin_nested():
                outcome = await _rerun_one(session, shop_id, env, cid, now=now, resend=resend)
        except proposals.ProposalError as exc:
            if exc.code == proposals.ERROR_UNKNOWN_ITEM:
                # the card's item is not in the shop's items: kept as it is (never withdrawn,
                # a seller-visible change nobody decided); the card id only in the log
                counts["skipped_missing_item"] += 1
                logger.warning("shopee_reco_rerun_card_skipped_missing_item card=%s", cid)
                continue
            _card_failed(counts, cid, exc, exc.code)
            continue
        except Exception as exc:
            _card_failed(counts, cid, exc, type(exc).__name__)
            continue
        if outcome is not None:
            counts[outcome] += 1
    await product_queue.requeue_shop(session, shop_id, now)
    return counts


async def withdraw_placeholder_cards(
    session: AsyncSession, shop_id: uuid.UUID, *, now: datetime
) -> dict[str, Any]:
    """Owner #132: an open card built on an ingest placeholder item (``sku:…``, no listing) is
    withdrawn through the normal withdraw path (no seller-facing text). Each card in its own
    SAVEPOINT; a failure is counted and logged like any card's."""
    counts: dict[str, Any] = {"withdrawn_placeholder": 0, "failed_cards": 0, "failed_reasons": {}}
    rows = (
        await session.scalars(
            select(ShopProposal).where(
                ShopProposal.shop_id == shop_id,
                ShopProposal.status.in_(OPEN),
                ShopProposal.item_id.startswith(UNRESOLVED_PREFIX),
            )
        )
    ).all()
    for p in rows:
        pid = p.id  # read before the savepoint: a rollback expires ``p``
        if not is_placeholder_item(p.item_id):
            continue
        try:
            async with session.begin_nested():
                await proposals.withdraw(session, p, now=now)
        except Exception as exc:
            _card_failed(counts, pid, exc, type(exc).__name__)
            continue
        counts["withdrawn_placeholder"] += 1
        logger.info("shopee_reco_card_withdrawn_placeholder card=%s", pid)
    return counts


def _card_failed(counts: dict[str, Any], cid: uuid.UUID, exc: Exception, reason: str) -> None:
    counts["failed_cards"] += 1
    counts["failed_reasons"][reason] = counts["failed_reasons"].get(reason, 0) + 1
    logger.warning("shopee_reco_rerun_card_failed card=%s step=rerun_card %s", cid, describe(exc))


async def _rerun_one(
    session: AsyncSession,
    shop_id: uuid.UUID,
    env: RecoEnv,
    cid: uuid.UUID,
    *,
    now: datetime,
    resend: bool,
) -> str | None:
    """Recompute one flagged card; returns the count it lands in (None = no such card)."""
    from juli_backend.services.shopee_recommendations import service

    p = await session.scalar(select(ShopProposal).where(ShopProposal.id == cid))
    card = await store.card_payload(session, shop_id, cid)
    if p is None or card is None:
        return None
    if p.status == STATUS_APPROVED:
        # an approved card (a manual "Tự tạo" one too) is the person's decision: never
        # re-issued, and an approval never carries to a new revision. A manual card that is
        # still draft / sent is refreshed like any other, keeping its variants (F1.3).
        return "kept_approved"
    new = service.refresh_card(env, card, now=now)
    if new is None:
        await proposals.withdraw(session, p, now=now)
        return "dropped"
    new["rank"] = card.get("rank")
    if await store.find_open_duplicate(session, shop_id, new, exclude_id=p.id) is not None:
        # S4: the refreshed card would twin ANOTHER open card (never itself): it closes
        await proposals.withdraw(session, p, now=now)
        return "dropped"
    if p.status == STATUS_DRAFT:
        await proposals.withdraw(session, p, now=now)
        await store.save_card(
            session,
            shop_id,
            new,
            cycle=p.cycle,
            position=(card.get("rank") or {}).get("position", 0),
            now=now,
            supersedes=p.id,
        )
        return "replaced"
    fields = proposal_fields(new, "")
    draft = proposals.ProposalDraft(
        cycle=p.cycle,
        kind=fields["kind"],
        subject_type=fields["subject_type"],
        subject_label=fields["subject_label"],
        change_after=fields["change_after"],
        reason=fields["reason"],
        item_id=fields["item_id"],
        change_before=fields["change_before"],
    )
    successor = await proposals.revise(session, p, draft, staff_id=None, now=now)
    await store.save_card(
        session,
        shop_id,
        new,
        cycle=p.cycle,
        position=(card.get("rank") or {}).get("position", 0),
        now=now,
        existing=successor,
    )
    if resend:
        await proposals.send(session, successor, now=now)
    return "revised"


async def mark_stale_by_freshness(
    session: AsyncSession, shop_id: uuid.UUID, env: RecoEnv, *, now: datetime
) -> dict[str, int]:
    """Flag every open card (or version) computed by another engine version or on other inputs
    than ``env`` reads now. Returns ``{checked, flagged}``; flags only, recomputes nothing."""
    rows = (
        (
            await session.execute(
                select(ActionCard)
                .join(ShopProposal, ShopProposal.id == ActionCard.id)
                .where(
                    ShopProposal.shop_id == shop_id,
                    ActionCard.status == store.CARD_STATUS,
                    ShopProposal.status.in_(OPEN),
                )
            )
        )
        .scalars()
        .all()
    )
    checked = flagged = data_advanced = 0
    for row in rows:
        card = await store.card_payload(session, shop_id, row.id)
        if card is None:
            continue
        checked += 1
        why = freshness.card_stale_reason(card, env)
        if why is None:
            continue
        if why == freshness.REASON_DATA:
            # F7.4: a new data day re-forecasts the card (``result_store.refresh_shop`` rewrites its
            # forecast and ``data_through``) without re-issuing or re-sending the card itself
            data_advanced += 1
            continue
        flagged += 1
        meta = json.loads(row.metadata_json or "{}")
        if not meta.get("stale"):
            meta.update({"stale": True, "stale_reason": why, "stale_at": now.isoformat()})
            row.metadata_json = json.dumps(meta)
            await decisions.writer.follow_meta(session, row.shop_id, row.id, meta)
    await session.flush()
    return {"checked": checked, "flagged": flagged, "data_advanced": data_advanced}


__all__ = [
    "mark_stale_by_freshness",
    "date",
    "mark_stale_for",
    "on_stale_request",
    "rerun_stale",
    "stale_cards",
    "withdraw_placeholder_cards",
]
