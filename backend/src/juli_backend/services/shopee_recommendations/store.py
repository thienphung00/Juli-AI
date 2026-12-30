"""Persistence of recommendation cards and their learning state (no business rules here).

A card is three rows sharing ONE id: an ``action_cards`` row (the id ``card_events`` needs;
status ``shopee_reco`` keeps it out of the TikTok Decision feed, which reads ``active``), a
``shop_proposals`` row (the change and its approval / execution / result cycle, ADR-118) and a
``proposed`` event in ``card_events`` freezing the whole payload (ADR-121 d.3). Everything runs
on the caller's session under the shop's scope and never commits.
"""

from __future__ import annotations

import copy
import json
import uuid
from collections.abc import Iterable, Mapping, Sequence
from datetime import datetime, timedelta
from decimal import Decimal
from typing import Any

from sqlalchemy import and_, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from juli_backend.domains.decisions import facade as decisions
from juli_backend.models.card_events import (
    ACTOR_JULI,
    EVENT_ACCEPTED,
    EVENT_DISMISSED,
    EVENT_EXPIRED,
    EVENT_PROPOSED,
    EVENT_WHATIF_ADJUSTED,
    CardEvent,
)
from juli_backend.models.models import ActionCard, Shop
from juli_backend.models.shop_proposals import (
    STATUS_APPROVED,
    STATUS_CHANGES_REQUESTED,
    STATUS_DRAFT,
    STATUS_EXECUTED,
    STATUS_PLANNED,
    STATUS_SENT,
    STATUS_WITHDRAWN,
    ShopProposal,
)
from juli_backend.models.shopee_recommendations import (
    SIM_STATUS_ACTIVE,
    SIM_STATUS_SUPERSEDED,
    ShopeeRecoCalibration,
    ShopeeSimPriorRun,
)
from juli_backend.services.card_events import keys
from juli_backend.services.card_events.writer import EventSpec, insert_event
from juli_backend.services.shop_proposals import cycle as proposals
from juli_backend.services.shop_proposals import lifecycle
from juli_backend.services.shopee_recommendations import codes, config, result_store
from juli_backend.services.shopee_recommendations.cards import proposal_fields
from juli_backend.services.shopee_recommendations.learning import (
    AcceptanceStats,
    CalibrationState,
    Observation,
    acceptance_from_events,
    calibrate,
)
from juli_backend.services.shopee_recommendations.sim_priors import SimPriors

CARD_STATUS = "shopee_reco"
#: ``shop_proposals.cycle.REASON_RESET``: the owner's board reset withdrew the card
RESET_REASON = "reset"
#: ``withdrawn.reason_code`` of a card that waited for approval until it expired
#: (``service.expire_old``, owner #184): it reads as ``expired`` and stays in the seller's history
EXPIRED_REASON = "expired"
ORIGIN_ENGINE = "engine"
WORKFLOW_PREFIX = "shopee_reco"
#: Proposal statuses of a card still open (Kế hoạch / Thực hiện). Q1 / Q2 / D404: they no longer
#: hold their products against a new card; only the duplicate-open rule (the same card twice) and
#: one product, one ad campaign read them.
LOCKING_STATUSES = (
    STATUS_SENT,
    STATUS_CHANGES_REQUESTED,
    STATUS_PLANNED,
    STATUS_APPROVED,
    STATUS_EXECUTED,
)


#: Statuses of a card that is still open for a new copy of it (S4): Đề xuất, Kế hoạch and Thực hiện;
#: a finished card, one in Đo lường, or one withdrawn / rejected / superseded never blocks.
OPEN_STATUSES = (STATUS_DRAFT, *LOCKING_STATUSES)


#: Origins of a card made by an outside-Juli import: each row is a change on its own date, so
#: imported cards never count as duplicates of one another (S4 / import rule).
IMPORT_ORIGINS = ("external", "import")


#: F12 / owner A (2026-12-02): one product, one ad campaign. A new Dịch vụ hiển thị Sản phẩm
#: campaign is refused for a product an open campaign card already holds (Chat and the builder).
ADS_NEW_CAMPAIGN = "ads_new_campaign"


def campaign_items(card: Mapping[str, Any]) -> set[str]:
    """The products of a stored new-campaign card. ``shop_proposals.item_id`` holds the first
    product only; the whole group is ``change_after.items`` (a dict, or JSON text from Chat's
    ``open_cards``)."""
    out = {str(card["item_id"])} if card.get("item_id") else set()
    raw = card.get("change_after")
    if isinstance(raw, str):
        try:
            raw = json.loads(raw)
        except ValueError:
            raw = None
    if isinstance(raw, Mapping):
        out.update(str(i) for i in raw.get("items") or [])
    return out


def open_campaign_of(
    rows: Iterable[Mapping[str, Any]], items: Iterable[str]
) -> Mapping[str, Any] | None:
    """The first open new-campaign card among ``rows`` (``kind`` / ``change_kind`` / ``status``
    / ``item_id`` / ``change_after`` / ``code``) that holds any of ``items``, else None. A
    withdrawn, expired, rejected, superseded or measured card never blocks."""
    want = {str(i) for i in items if i}
    for row in rows:
        if (
            row.get("change_kind") == ADS_NEW_CAMPAIGN
            and row.get("status") in OPEN_STATUSES
            and want & campaign_items(row)
        ):
            return row
    return None


def campaign_duplicate_message(code: str | None) -> str:
    """The refusal of a second campaign for a product (Chat's ``no_card`` and the builder's 409)."""
    return f"Đã có thẻ {code} cho sản phẩm này" if code else "Đã có thẻ cho sản phẩm này"


def is_reverted(meta_json: str | None) -> bool:
    """E145: whether a card's stored ``metadata_json`` marks it undone ("Đã hoàn tác")."""
    return bool(json.loads(meta_json or "{}").get("reverted"))


async def find_open_campaign(
    session: AsyncSession,
    shop_id: uuid.UUID,
    card: Mapping[str, Any],
    *,
    skip_origins: Sequence[str] = (),
    exclude_id: uuid.UUID | None = None,
) -> ShopProposal | None:
    """The shop's open new-campaign card holding any product of ``card`` (itself a new-campaign
    card), else None. Whatever the budget, dates or group: one product, one ad campaign. Cards
    of ``skip_origins`` are left out, as in :func:`find_open_duplicate` (historical imports)."""
    if card.get("change_kind") != ADS_NEW_CAMPAIGN:
        return None
    fields = proposal_fields(dict(card), "")
    items = campaign_items(fields)
    if not items:
        return None
    stmt = (
        select(ShopProposal, ActionCard.metadata_json)
        .join(ActionCard, ActionCard.id == ShopProposal.id)
        .where(
            ShopProposal.shop_id == shop_id,
            ShopProposal.kind == fields["kind"],
            ShopProposal.status.in_(OPEN_STATUSES),
        )
        .order_by(ShopProposal.created_at)
    )
    if exclude_id is not None:
        stmt = stmt.where(ShopProposal.id != exclude_id)
    for p, meta in (await session.execute(stmt)).all():
        if is_reverted(meta):  # E145: an undone card is not open
            continue
        if skip_origins and json.loads(meta or "{}").get("origin") in skip_origins:
            continue
        row = {
            "change_kind": (p.change_after or {}).get("change_kind"),
            "status": p.status,
            "item_id": p.item_id,
            "change_after": p.change_after,
        }
        if open_campaign_of([row], items) is not None:
            return p
    return None


def _change_key(change_after: Mapping[str, Any] | None) -> str:
    """The changed field and its target value, without the card's own inputs (dates, notes)."""
    after = {k: v for k, v in dict(change_after or {}).items() if k != "inputs"}
    return json.dumps(after, sort_keys=True, default=str)


async def find_open_duplicate(
    session: AsyncSession,
    shop_id: uuid.UUID,
    card: Mapping[str, Any],
    *,
    skip_origins: Sequence[str] = (),
    exclude_id: uuid.UUID | None = None,
) -> ShopProposal | None:
    """S4: the shop's open card with the same kind, the same target (item / campaign / shop), the
    same changed field and the same target value as ``card``, else None. Same for every origin."""
    fields = proposal_fields(dict(card), "")
    _, subject_id = _subject(card, uuid.uuid4())
    stmt = (
        select(ShopProposal)
        .join(ActionCard, ActionCard.id == ShopProposal.id)
        .where(
            ShopProposal.shop_id == shop_id,
            ShopProposal.kind == fields["kind"],
            ShopProposal.subject_type == fields["subject_type"],
            ShopProposal.status.in_(OPEN_STATUSES),
            ActionCard.subject_id == subject_id,
        )
    )
    if exclude_id is not None:  # a replacement is not a twin of the card it replaces
        stmt = stmt.where(ShopProposal.id != exclude_id)
    want = _change_key(fields["change_after"])
    rows = (await session.execute(stmt.add_columns(ActionCard.metadata_json))).all()
    for p, meta in sorted(rows, key=lambda r: r[0].created_at):
        if _change_key(p.change_after) != want:
            continue
        card_meta_json = json.loads(meta or "{}")
        if card_meta_json.get("reverted"):  # E145: an undone card (also by hand) is not open
            continue
        if lifecycle.is_closed_or_overdue(card_meta_json):  # D375: quá hạn / closed frees it
            continue
        if skip_origins and card_meta_json.get("origin") in skip_origins:
            continue
        return p
    return None


def workflow_key(card: Mapping[str, Any], card_id: uuid.UUID) -> str:
    return f"{WORKFLOW_PREFIX}:{card['change_kind']}:{card_id.hex[:12]}"[:64]


def _estimated(card: Mapping[str, Any]) -> bool | None:
    """Whether the card's stored result (version 1) is estimable; None without a result (the
    product queue then keeps the card where its score puts it)."""
    block = card.get("result")
    if not isinstance(block, Mapping):
        versions = card.get("versions") or []
        first = versions[0] if versions and isinstance(versions[0], Mapping) else {}
        block = first.get("result")
    if not isinstance(block, Mapping) or "estimable" not in block:
        return None
    return bool(block["estimable"])


def _subject(card: Mapping[str, Any], card_id: uuid.UUID) -> tuple[str, str]:
    items = card["scope"]["product_ids"]
    if items:
        return "item", str(items[0])[:64]
    return card["scope"]["level"] if card["scope"]["level"] in ("shop", "campaign") else "shop", (
        card["scope"].get("campaign_key") or ""
    )[:64]


async def save_card(
    session: AsyncSession,
    shop_id: uuid.UUID,
    card: dict[str, Any],
    *,
    cycle: str,
    position: int,
    now: datetime,
    supersedes: uuid.UUID | None = None,
    staff_id: uuid.UUID | None = None,
    card_id: uuid.UUID | None = None,
    existing: ShopProposal | None = None,
    product_queue: int | None = None,
) -> uuid.UUID:
    """Write a new card as a ``draft`` proposal (Ops publishes it) and freeze it. ``existing``
    is a proposal ADR-118's ``revise`` already created (its id is the card id). The card gets
    its code here (P91 D-5) and, for a card that replaces another, ``supersedes_code``."""
    cid = existing.id if existing is not None else (card_id or uuid.uuid4())
    card["id"] = str(cid)
    code = await codes.assign_code(session, shop_id, now)
    card["code"] = code
    for v in card.get("versions") or []:
        v["code"] = codes.version_code(code, int(v["version"]))
    old_id = supersedes or (existing.supersedes_id if existing is not None else None)
    if old_id is not None:
        card["supersedes_id"] = str(old_id)
        card["supersedes_code"] = await session.scalar(
            select(ShopProposal.code).where(ShopProposal.id == old_id)
        )
    subj_type, subj_id = _subject(card, cid)
    fields = proposal_fields(card, "")
    locked = sorted({*card["scope"]["product_ids"], *card.get("locked_items", [])})
    meta = {
        "source": "shopee_reco",
        "change_kind": card["change_kind"],
        "family": card["family"],
        "plan_days": card["measurement_plan"]["planned_days"],
        "locked_items": locked,
        "stale": False,
        "cycle": cycle,
        "lock_until": (card.get("lock") or {}).get("until"),
        "rank_score": (card.get("rank") or {}).get("score"),
        "code": code,
        "estimated": _estimated(card),
    }
    session.add(
        ActionCard(
            id=cid,
            shop_id=shop_id,
            workflow_key=workflow_key(card, cid),
            subject_type=subj_type,
            subject_id=subj_id,
            revision=1,
            priority=position,
            severity="info",
            title=card["title"][:255],
            description=(card.get("reason") or "")[:2000],
            recommendation_payload=json.dumps(
                {"change_kind": card["change_kind"], "rank": card.get("rank")}
            ),
            status=CARD_STATUS,
            metadata_json=json.dumps(meta),
            computed_at=now,
        )
    )
    if existing is not None:
        await proposals.assign_code(session, existing, code)
    if existing is None:
        proposals.add_card_draft(
            session,
            proposal_id=cid,
            shop_id=shop_id,
            platform="shopee",
            cycle=cycle,
            fields=fields,
            supersedes_id=supersedes,
            code=code,
            product_queue=product_queue,
            staff_id=staff_id,
            now=now,
        )
    await session.flush()
    # ETL-R5: the card's one call into domains/decisions (its decision_cards row, Q272)
    await decisions.writer.create_card(
        session,
        decisions.writer.NewCard(
            id=cid,
            shop_id=shop_id,
            cycle=cycle,
            kind=fields["kind"],
            subject_type=fields["subject_type"],
            item_id=fields["item_id"],
            subject_label=fields["subject_label"],
            change_before=fields["change_before"],
            change_after=fields["change_after"],
            reason=fields["reason"],
            metric=decisions.writer.metric_of(card),
            origin=card.get("origin"),
            now=now,
            code=code,
            product_queue=product_queue,
            supersedes_id=supersedes,
            staff_id=staff_id,
            workflow_key=workflow_key(card, cid),
            priority=position,
            title=card["title"][:255],
            meta=meta,
        ),
        existing=existing,
    )
    await insert_event(
        session,
        EventSpec(
            shop_id=shop_id,
            card_id=cid,
            event_type=EVENT_PROPOSED,
            actor=ACTOR_JULI,
            occurred_at=now,
            workflow_key=f"{WORKFLOW_PREFIX}:{card['family']}",
            subject_type=subj_type,
            subject_id=subj_id or str(cid),
            dedup_key=keys.proposed(cid),
            model_version=config.RULES_VERSION,
            payload=card,
        ),
    )
    return cid


async def card_payload(
    session: AsyncSession, shop_id: uuid.UUID, card_id: uuid.UUID
) -> dict[str, Any] | None:
    """The frozen ``proposed`` payload of a card, with its newest stored results laid over it
    (``result_store.apply``: a recomputed result lives in the card's metadata)."""
    ev = await session.scalar(
        select(CardEvent).where(
            CardEvent.shop_id == shop_id,
            CardEvent.card_id == card_id,
            CardEvent.event_type == EVENT_PROPOSED,
        )
    )
    if ev is None:
        return None
    meta = await session.scalar(
        select(ActionCard.metadata_json).where(
            ActionCard.id == card_id, ActionCard.shop_id == shop_id
        )
    )
    return result_store.apply(copy.deepcopy(dict(ev.payload)), json.loads(meta or "{}"))


async def card_payloads(
    session: AsyncSession, shop_id: uuid.UUID, card_ids: Sequence[uuid.UUID]
) -> dict[uuid.UUID, dict[str, Any] | None]:
    """:func:`card_payload` for many cards in two reads: one per card was 2 statements each, 428
    of a 636-statement Tổng quan request on a real shop (T1 section timing, D787)."""
    wanted = list(dict.fromkeys(card_ids))
    if not wanted:
        return {}
    events = {
        ev.card_id: ev
        for ev in (
            await session.scalars(
                select(CardEvent).where(
                    CardEvent.shop_id == shop_id,
                    CardEvent.card_id.in_(wanted),
                    CardEvent.event_type == EVENT_PROPOSED,
                )
            )
        ).all()
    }
    metas: dict[uuid.UUID, str | None] = {}
    if events:
        rows = await session.execute(
            select(ActionCard.id, ActionCard.metadata_json).where(
                ActionCard.id.in_(list(events)), ActionCard.shop_id == shop_id
            )
        )
        metas = {cid: meta for cid, meta in rows.all()}
    out: dict[uuid.UUID, dict[str, Any] | None] = {}
    for cid in wanted:
        ev = events.get(cid)
        out[cid] = (
            None
            if ev is None
            else result_store.apply(
                copy.deepcopy(dict(ev.payload)), json.loads(metas.get(cid) or "{}")
            )
        )
    return out


async def list_cards(
    session: AsyncSession,
    shop_id: uuid.UUID,
    *,
    statuses: Sequence[str] | None = None,
    cycle: str | None = None,
) -> list[tuple[ShopProposal, dict[str, Any]]]:
    """Proposals of this package (``action_cards.status = shopee_reco`` ids) with their frozen
    payload, newest first."""
    stmt = (
        select(ShopProposal)
        .join(ActionCard, ActionCard.id == ShopProposal.id)
        .where(ShopProposal.shop_id == shop_id, ActionCard.status == CARD_STATUS)
    )
    if statuses:
        stmt = stmt.where(ShopProposal.status.in_(list(statuses)))
    if cycle:
        stmt = stmt.where(ShopProposal.cycle == cycle)
    proposals = list((await session.scalars(stmt.order_by(ShopProposal.created_at.desc()))).all())
    if not proposals:
        return []
    events = (
        await session.scalars(
            select(CardEvent).where(
                CardEvent.shop_id == shop_id,
                CardEvent.event_type == EVENT_PROPOSED,
                CardEvent.card_id.in_([p.id for p in proposals]),
            )
        )
    ).all()
    rows = await session.execute(
        select(ActionCard.id, ActionCard.metadata_json).where(
            ActionCard.id.in_([p.id for p in proposals])
        )
    )
    metas: dict[uuid.UUID, str | None] = {r[0]: r[1] for r in rows.all()}
    by_card = {
        e.card_id: result_store.apply(
            copy.deepcopy(dict(e.payload)),
            json.loads((metas.get(e.card_id) if e.card_id else None) or "{}"),
        )
        for e in events
    }
    return [(p, by_card[p.id]) for p in proposals if p.id in by_card]


async def card_meta(
    session: AsyncSession, shop_id: uuid.UUID, card_id: uuid.UUID
) -> dict[str, Any]:
    row = await session.scalar(
        select(ActionCard).where(ActionCard.id == card_id, ActionCard.shop_id == shop_id)
    )
    return {} if row is None or not row.metadata_json else json.loads(row.metadata_json)


async def card_metas(
    session: AsyncSession, shop_id: uuid.UUID, card_ids: Iterable[uuid.UUID]
) -> dict[uuid.UUID, dict[str, Any]]:
    """``card_meta`` of many cards in one query (a card without a row reads ``{}``)."""
    ids = list(card_ids)
    if not ids:
        return {}
    rows = await session.execute(
        select(ActionCard.id, ActionCard.metadata_json).where(
            ActionCard.shop_id == shop_id, ActionCard.id.in_(ids)
        )
    )
    got = {i: json.loads(raw) if raw else {} for i, raw in rows.all()}
    return {i: got.get(i, {}) for i in ids}


async def set_meta(
    session: AsyncSession, shop_id: uuid.UUID, card_id: uuid.UUID, patch: Mapping[str, Any]
) -> None:
    row = await session.scalar(
        select(ActionCard).where(ActionCard.id == card_id, ActionCard.shop_id == shop_id)
    )
    if row is None:
        return
    meta = json.loads(row.metadata_json or "{}")
    meta.update(patch)
    row.metadata_json = json.dumps(meta)
    await decisions.writer.follow_meta(session, shop_id, card_id, meta)


async def reverted_card_ids(session: AsyncSession, shop_id: uuid.UUID) -> set[str]:
    """Ids of the shop's executed cards a person marked "Đã hoàn tác" (``reverted`` meta)."""
    rows = await session.execute(
        select(ActionCard.id, ActionCard.metadata_json).where(
            ActionCard.shop_id == shop_id,
            ActionCard.status == CARD_STATUS,
            ActionCard.metadata_json.like('%"reverted"%'),
        )
    )
    return {str(card_id) for card_id, raw in rows.all() if json.loads(raw or "{}").get("reverted")}


async def _withdrawn_for(session: AsyncSession, shop_id: uuid.UUID, reason: str) -> set[str]:
    """Ids of the shop's ``withdrawn`` cards whose ``withdrawn.reason_code`` is ``reason``."""
    rows = await session.execute(
        select(ActionCard.id, ActionCard.metadata_json)
        .join(ShopProposal, ShopProposal.id == ActionCard.id)
        .where(
            ActionCard.shop_id == shop_id,
            ActionCard.status == CARD_STATUS,
            ShopProposal.status == STATUS_WITHDRAWN,
        )
    )
    out: set[str] = set()
    for card_id, raw in rows.all():
        meta = json.loads(raw or "{}")
        if (meta.get("withdrawn") or {}).get("reason_code") == reason:
            out.add(str(card_id))
    return out


async def reset_card_ids(session: AsyncSession, shop_id: uuid.UUID) -> set[str]:
    """Ids of the cards that never calibrate: the owner's board reset withdrew them
    (``withdrawn.reason_code``) or a person reverted them (``reverted`` meta)."""
    withdrawn = await _withdrawn_for(session, shop_id, RESET_REASON)
    return withdrawn | await reverted_card_ids(session, shop_id)


async def expired_card_ids(session: AsyncSession, shop_id: uuid.UUID) -> set[str]:
    """Ids of the shop's cards that expired unanswered (history, not an Ops removal)."""
    return await _withdrawn_for(session, shop_id, EXPIRED_REASON)


#: Owner #276 (2026-12-01): after a card expires, the same change on the same product is not
#: sent again for this many days.
EXPIRED_COOLDOWN_DAYS = 7


def cooldown_key(card: Mapping[str, Any]) -> tuple[str, tuple[str, ...]]:
    """The "same change on the same product" of owner #276: the change kind and its products
    (a campaign / shop-wide card: its campaign key / the shop) -- the verifier's reading of the
    owner's words, wider than a duplicate card (no target value)."""
    scope = card.get("scope") or {}
    items = tuple(sorted(str(i) for i in scope.get("product_ids") or ()))
    if not items:
        items = (f"{scope.get('level') or 'shop'}:{scope.get('campaign_key') or ''}",)
    return str(card.get("change_kind")), items


async def cooling_down(
    session: AsyncSession, shop_id: uuid.UUID, now: datetime
) -> set[tuple[str, tuple[str, ...]]]:
    """:func:`cooldown_key` of the engine's cards that expired less than
    :data:`EXPIRED_COOLDOWN_DAYS` days before ``now`` (imported and manual cards never hold one:
    the seller's own card is not the engine's to hold back)."""
    expired = await expired_card_ids(session, shop_id)
    if not expired:
        return set()
    out: set[tuple[str, tuple[str, ...]]] = set()
    for p, card in await list_cards(session, shop_id, statuses=[STATUS_WITHDRAWN]):
        if str(p.id) not in expired or (card.get("origin") or ORIGIN_ENGINE) != ORIGIN_ENGINE:
            continue
        at = ((await card_meta(session, shop_id, p.id)).get("withdrawn") or {}).get("at")
        if not at:
            continue
        when = datetime.fromisoformat(str(at)).replace(tzinfo=None)
        if now - when < timedelta(days=EXPIRED_COOLDOWN_DAYS):
            out.add(cooldown_key(card))
    return out


def provenance(card: Mapping[str, Any]) -> dict[str, Any]:
    """``{origin, created_by?}`` of a card: ``engine`` unless a person built it by hand."""
    out: dict[str, Any] = {"origin": card.get("origin") or ORIGIN_ENGINE}
    if card.get("created_by"):
        out["created_by"] = dict(card["created_by"])
    return out


async def write_event(
    session: AsyncSession,
    shop_id: uuid.UUID,
    card_id: uuid.UUID,
    *,
    event_type: str,
    actor: str,
    occurred_at: datetime,
    dedup_key: str,
    payload: Mapping[str, Any],
    family: str,
    change_kind: str,
    subject: tuple[str, str],
    reason_code: str | None = None,
    code: str | None = None,
    card: Mapping[str, Any] | None = None,
) -> bool:
    """Write one journey event. ``card`` (the frozen payload) adds who made the card
    (``origin`` engine / manual, and ``created_by`` for a manual one), so the learning
    statistics can be split by origin (P91 D-3)."""
    if card is not None:
        payload = {**provenance(card), **payload}
    if code is not None:
        payload = {"code": code, **payload}
    return await insert_event(
        session,
        EventSpec(
            shop_id=shop_id,
            card_id=card_id,
            event_type=event_type,
            actor=actor,
            occurred_at=occurred_at,
            workflow_key=f"{WORKFLOW_PREFIX}:{family}",
            subject_type=subject[0],
            subject_id=subject[1] or str(card_id),
            dedup_key=dedup_key,
            reason_code=reason_code,
            payload={"change_kind": change_kind, **payload},
        ),
    )


# ---------------------------------------------------------------------------- sim priors


async def load_sim(session: AsyncSession, shop_id: uuid.UUID) -> SimPriors | None:
    run = await session.scalar(
        select(ShopeeSimPriorRun)
        .where(ShopeeSimPriorRun.shop_id == shop_id, ShopeeSimPriorRun.status == SIM_STATUS_ACTIVE)
        .order_by(ShopeeSimPriorRun.imported_at.desc())
    )
    if run is None:
        return None
    return SimPriors.from_stored(
        {
            "run_id": run.run_id,
            "shop_alias": run.shop_alias,
            "model_version": run.model_version,
            "priors_version": run.priors_version,
            "gate": run.gate,
        },
        run.rows,
    )


async def save_sim(
    session: AsyncSession,
    shop_id: uuid.UUID,
    priors: SimPriors,
    *,
    sha256: str,
    staff_id: uuid.UUID | None,
    now: datetime,
) -> ShopeeSimPriorRun:
    """Store a run as the shop's active one; older runs become ``superseded``."""
    existing = await session.scalar(
        select(ShopeeSimPriorRun).where(
            ShopeeSimPriorRun.shop_id == shop_id, ShopeeSimPriorRun.run_id == priors.run_id[:64]
        )
    )
    await session.execute(
        update(ShopeeSimPriorRun)
        .where(
            ShopeeSimPriorRun.shop_id == shop_id,
            ShopeeSimPriorRun.status == SIM_STATUS_ACTIVE,
            ShopeeSimPriorRun.run_id != priors.run_id[:64],
        )
        .values(status=SIM_STATUS_SUPERSEDED)
    )
    run = existing or ShopeeSimPriorRun(id=uuid.uuid4(), shop_id=shop_id, run_id=priors.run_id[:64])
    # importing the same run again replaces it (a new gate override, a corrected file)
    run.shop_alias = priors.shop_alias[:64]
    run.model_version = priors.model_version[:64]
    run.priors_version = priors.priors_version[:64]
    run.gate = priors.gate
    run.rows = priors.to_stored()
    run.row_count = len(priors.rows)
    run.source_sha256 = sha256
    run.status = SIM_STATUS_ACTIVE
    run.imported_by_staff_id = staff_id
    run.imported_at = now
    session.add(run)
    await session.flush()
    return run


# ----------------------------------------------------------------------- calibration


async def load_calibrations(
    session: AsyncSession, shop_id: uuid.UUID
) -> dict[tuple[str, str], CalibrationState]:
    rows = (
        await session.scalars(
            select(ShopeeRecoCalibration).where(ShopeeRecoCalibration.shop_id == shop_id)
        )
    ).all()
    return {
        (r.change_kind, r.metric): CalibrationState(
            r.change_kind,
            r.metric,
            r.n_results,
            None if r.pooled_ratio is None else float(r.pooled_ratio),
            r.coverage_n,
            r.coverage_hits,
            float(r.range_scale),
            r.n_bundle_excluded,
            dict(r.sources or {}),
        )
        for r in rows
    }


async def load_pooled_calibrations(
    session: AsyncSession,
) -> dict[tuple[str, str], CalibrationState]:
    """F6: the calibration pooled across every real Shopee shop, per (change_kind, metric).

    Computed on read from the per-shop rows' stored observations with the same statistics as a
    shop's own state (``learning.calibrate``): nothing new is stored, so deleting a shop's rows
    removes its share. Only ``platform = 'shopee'`` and ``kind = 'real'`` shops feed it (never
    TikTok; never the sample/reviewer or a sandbox shop)."""
    rows = (
        await session.scalars(
            select(ShopeeRecoCalibration)
            .join(Shop, Shop.id == ShopeeRecoCalibration.shop_id)
            .where(Shop.platform == "shopee", Shop.kind == "real")
        )
    ).all()
    return calibrate([Observation.from_json(o) for r in rows for o in (r.observations or [])])


async def load_observations(session: AsyncSession, shop_id: uuid.UUID) -> list[Observation]:
    rows = (
        await session.scalars(
            select(ShopeeRecoCalibration).where(ShopeeRecoCalibration.shop_id == shop_id)
        )
    ).all()
    return [Observation.from_json(o) for r in rows for o in (r.observations or [])]


async def save_calibrations(
    session: AsyncSession,
    shop_id: uuid.UUID,
    states: Mapping[tuple[str, str], CalibrationState],
    observations: Iterable[Observation],
    *,
    now: datetime,
) -> int:
    """Upsert one row per (change_kind, metric) with the scored observations behind it."""
    by_key: dict[tuple[str, str], list[dict[str, Any]]] = {}
    for o in observations:
        by_key.setdefault((o.change_kind, o.metric), []).append(o.json())
    existing = {
        (r.change_kind, r.metric): r
        for r in (
            await session.scalars(
                select(ShopeeRecoCalibration).where(ShopeeRecoCalibration.shop_id == shop_id)
            )
        ).all()
    }
    n = 0
    for key, st in states.items():
        row = existing.get(key)
        if row is None:
            row = ShopeeRecoCalibration(
                id=uuid.uuid4(), shop_id=shop_id, change_kind=key[0], metric=key[1]
            )
            session.add(row)
        row.n_results = st.n_results
        row.pooled_ratio = (
            None if st.pooled_ratio is None else Decimal(str(round(st.pooled_ratio, 6)))
        )
        row.coverage_n = st.coverage_n
        row.coverage_hits = st.coverage_hits
        row.range_scale = Decimal(str(round(st.range_scale, 4)))
        row.n_bundle_excluded = st.n_bundle_excluded
        row.sources = dict(st.sources)
        row.observations = by_key.get(key, [])
        row.computed_at = now
        n += 1
    await session.flush()
    return n


# ------------------------------------------------------------------------ acceptance


async def load_acceptance(
    session: AsyncSession, shop_id: uuid.UUID, *, origin: str | None = "engine"
) -> AcceptanceStats:
    """The decision statistics of the cards made by ``origin`` (default the engine's)."""
    rows = (
        await session.execute(
            select(CardEvent.event_type, CardEvent.reason_code, CardEvent.payload).where(
                CardEvent.shop_id == shop_id,
                CardEvent.workflow_key.like(f"{WORKFLOW_PREFIX}:%"),
                CardEvent.event_type.in_(
                    [EVENT_ACCEPTED, EVENT_DISMISSED, EVENT_EXPIRED, EVENT_WHATIF_ADJUSTED]
                ),
            )
        )
    ).all()
    return acceptance_from_events(
        (
            {"event_type": r.event_type, "reason_code": r.reason_code, "payload": r.payload}
            for r in rows
        ),
        origin,
    )


__all__ = ["and_"]
