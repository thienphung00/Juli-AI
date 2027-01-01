"""Copy one shop's legacy cards and plans into the new tables (ETL-R5 A5, D684 rule 4).

Triggered, never manual: the per-shop chain's Shopee ``cards`` step runs it before it generates
(``jobs/shop_chain._cards``), and the off-beat task ``juli_backend.decisions_backfill`` runs it
for every Shopee shop on demand (its read path is ``fasttrack/bin/dryrun_job.py``'s dry run).

- Shopee rows only (D395 fence): a TikTok proposal is counted and left; its shop keeps the
  legacy read (``reader.mirrored``).
- Idempotent: only rows with no ``decision_cards`` / ``decision_plans`` row are copied.
- Every card is kept (D714): a backfilled card is written ``key_enforced = false``, so open
  engine cards queued on one D690 key (normal reco-engine output) all migrate; nothing is
  refused, closed or merged. ``shared_keys`` only reports how many keys hold more than one.
- All or nothing per shop: an unknown origin raises ``states.UnknownOrigin`` (Q274) before
  anything is written.
- ``dry_run`` counts what a run would write (``by_status``: the cards per status, which the
  written rows then match) and writes nothing.
- The read switch (GAP-decision-read-switch, Q278 answer A): after a complete run whose
  ``decision_cards`` per status equal the shop's ``shop_proposals`` per status (TikTok rows
  included, so a shop with TikTok proposals keeps the legacy read) and whose plans all have
  their rows, this module inserts the shop's ``decision_read_switches`` row, its one writer.
  A dry run, a raise or a count mismatch leaves it unset; a later run never moves it.

Runs on the caller's session under the shop's scope; never commits.
"""

from __future__ import annotations

import logging
import uuid
from collections import Counter
from collections.abc import Mapping
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime

from sqlalchemy import exists, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from juli_backend.domains.decisions import states, writer
from juli_backend.domains.decisions.reader import proposed_payloads
from juli_backend.models.decision_cards import DecisionCard, DecisionPlan, DecisionReadSwitch
from juli_backend.models.models import ActionCard, Shop
from juli_backend.models.shop_proposals import ShopProposal
from juli_backend.models.shopee_plans import ShopRecoPlan, ShopRecoPlanCard

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class BackfillCounts:
    cards: int = 0
    plans: int = 0
    plan_cards: int = 0
    #: D690 keys holding more than one open engine card (reported, never refused: D714)
    shared_keys: int = 0
    skipped_tiktok: int = 0
    #: the cards to copy, per legacy status
    by_status: Mapping[str, int] = field(default_factory=dict)
    #: the shop reads ``decision_cards`` after this run (its read switch is set)
    switched: bool = False


@dataclass(frozen=True)
class _Planned:
    proposal: ShopProposal
    action: ActionCard | None
    metric: str | None
    origin: str
    level: str
    closed: bool


def _key(p: _Planned) -> tuple[str, str, str, str | None] | None:
    """The D690 key of an open engine card with a metric, for the ``shared_keys`` report; None
    otherwise. Informational only: a backfilled card is not key-enforced (D714)."""
    if p.origin != states.ENGINE or p.metric is None or p.closed:
        return None
    if p.proposal.status not in states.OPEN_STATUSES:
        return None
    return (p.proposal.platform, p.level, p.proposal.item_id or "", p.metric)


async def _plan_cards(session: AsyncSession, shop_id: uuid.UUID) -> tuple[list[_Planned], int, int]:
    """The shop's unmirrored legacy cards, oldest first, with their key facts; the TikTok
    proposals left; the D690 keys more than one of them shares while open (a report)."""
    rows = list(
        (
            await session.scalars(
                select(ShopProposal)
                .where(
                    ShopProposal.shop_id == shop_id,
                    ~exists().where(DecisionCard.id == ShopProposal.id),
                )
                .order_by(ShopProposal.created_at, ShopProposal.id)
            )
        ).all()
    )
    tiktok = sum(1 for p in rows if not states.mirrors(p.platform))
    rows = [p for p in rows if states.mirrors(p.platform)]
    ids = [p.id for p in rows]
    actions = (
        {
            a.id: a
            for a in await session.scalars(
                select(ActionCard).where(ActionCard.shop_id == shop_id, ActionCard.id.in_(ids))
            )
        }
        if ids
        else {}
    )
    payloads = await proposed_payloads(session, shop_id, [i for i in ids if i in actions])
    planned: list[_Planned] = []
    for p in rows:
        action = actions.get(p.id)
        meta = writer.meta_of(action)
        # an Ops-cycle proposal (``cycle.create``) has no action card: made by hand
        origin = states.origin_of(meta.get("origin")) if action is not None else states.MANUAL
        life = meta.get(writer.LIFECYCLE_KEY) or {}
        planned.append(
            _Planned(
                proposal=p,
                action=action,
                metric=writer.metric_of(payloads.get(p.id) or {}),
                origin=origin,
                level=states.level_of(p.subject_type),
                closed=bool(life.get("closed_at")),
            )
        )
    keys: Counter[tuple[str, str, str, str | None]] = Counter()
    for item in planned:
        k = _key(item)
        if k is not None:
            keys[k] += 1
    shared = sum(1 for n in keys.values() if n > 1)
    return planned, tiktok, shared


async def _cards_per_status(session: AsyncSession, shop_id: uuid.UUID) -> tuple[dict, dict]:
    """(legacy, decision): the shop's cards per status in ``shop_proposals`` and
    ``decision_cards``.

    The bottleneck engine's cards (the key-enforced ones, ``writer.create_bottleneck_card``,
    D714) are left out: card sync writes them, hidden, on a shop not yet switched (D690), and
    they never have a legacy row, so counting them would keep the switch off for good. Every
    other card has a legacy twin (the backfill writes them unenforced)."""
    legacy = await session.execute(
        select(ShopProposal.status, func.count())
        .where(ShopProposal.shop_id == shop_id)
        .group_by(ShopProposal.status)
    )
    mirrored = await session.execute(
        select(DecisionCard.status, func.count())
        .where(DecisionCard.shop_id == shop_id, DecisionCard.key_enforced.is_(False))
        .group_by(DecisionCard.status)
    )
    return (
        {status: int(n) for status, n in legacy.all()},
        {status: int(n) for status, n in mirrored.all()},
    )


async def _plan_counts(session: AsyncSession, shop_id: uuid.UUID) -> tuple[int, int]:
    """(legacy, decision): the shop's plans in ``shop_reco_plans`` and ``decision_plans``."""
    plans = await session.scalar(
        select(func.count()).select_from(ShopRecoPlan).where(ShopRecoPlan.shop_id == shop_id)
    )
    rows = await session.scalar(
        select(func.count()).select_from(DecisionPlan).where(DecisionPlan.shop_id == shop_id)
    )
    return int(plans or 0), int(rows or 0)


async def _switch(
    session: AsyncSession, shop_id: uuid.UUID, business_id: uuid.UUID | None, now: datetime
) -> bool:
    """Set the shop's read switch when its rows match; True when it is set."""
    if await session.get(DecisionReadSwitch, shop_id) is not None:
        return True
    legacy, mirrored = await _cards_per_status(session, shop_id)
    plans, plan_rows = await _plan_counts(session, shop_id)
    if legacy != mirrored or plans != plan_rows:
        logger.warning(
            "decisions_backfill_counts_differ",
            extra={
                "shop_id": str(shop_id),
                "legacy": legacy,
                "decision": mirrored,
                "plans": plans,
                "plan_rows": plan_rows,
            },
        )
        return False
    session.add(
        DecisionReadSwitch(
            shop_id=shop_id,
            business_id=business_id,
            switched_at=now,
            cards=sum(legacy.values()),
            by_status=legacy,
        )
    )
    await session.flush()
    return True


async def backfill_shop(
    session: AsyncSession,
    shop_id: uuid.UUID,
    *,
    dry_run: bool = False,
    now: datetime | None = None,
) -> BackfillCounts:
    planned, tiktok, shared = await _plan_cards(session, shop_id)
    plans = list(
        (
            await session.scalars(
                select(ShopRecoPlan)
                .where(
                    ShopRecoPlan.shop_id == shop_id,
                    ~exists().where(DecisionPlan.id == ShopRecoPlan.id),
                )
                .order_by(ShopRecoPlan.created_at, ShopRecoPlan.id)
            )
        ).all()
    )
    plan_ids = [p.id for p in plans]
    plan_cards: dict[uuid.UUID, list[ShopRecoPlanCard]] = {i: [] for i in plan_ids}
    if plan_ids:
        for c in await session.scalars(
            select(ShopRecoPlanCard)
            .where(ShopRecoPlanCard.plan_id.in_(plan_ids))
            .order_by(ShopRecoPlanCard.added_at, ShopRecoPlanCard.id)
        ):
            plan_cards[c.plan_id].append(c)
    counts = BackfillCounts(
        cards=len(planned),
        plans=len(plans),
        plan_cards=sum(len(v) for v in plan_cards.values()),
        shared_keys=shared,
        skipped_tiktok=tiktok,
        by_status=dict(Counter(item.proposal.status for item in planned)),
    )
    if dry_run:
        switched = await session.get(DecisionReadSwitch, shop_id) is not None
        return replace(counts, switched=switched)
    business_id = await session.scalar(select(Shop.business_id).where(Shop.id == shop_id))
    for item in planned:
        await writer.mirror_existing(
            session,
            item.proposal,
            item.action,
            metric=item.metric,
            origin=item.origin,
            business_id=business_id,
        )
    await session.flush()
    for plan in plans:
        await writer.mirror_plan(session, plan, plan_cards[plan.id], business_id=business_id)
    await session.flush()
    moment = now if now is not None else datetime.now(UTC).replace(tzinfo=None)
    return replace(counts, switched=await _switch(session, shop_id, business_id, moment))
