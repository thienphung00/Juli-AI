"""ETL-R5 A5: the backfill of legacy cards and plans into the new tables (Q271/Q273/Q274 proofs).

Fixtures follow the shape probes of shop_proposals, action_cards, shop_reco_plans and
shop_reco_plan_cards (work/.../t2-state-machine/evidence/probe-*.md, 2026-12-26), one per edge
case they report:

- the seven statuses seen live (superseded, withdrawn, executed, rejected, sent, approved,
  planned); subject types item / shop / campaign (item_id NULL for the last two);
- an Ops-cycle proposal with no ``action_cards`` row (no workflow key, no payload);
- ``metadata_json`` NULL; a withdrawn card whose reason is ``expired``; quá hạn / closed markers;
- a revision chain (``supersedes_id``); manual / import / agent origins in the metadata;
- a plan (draft and executed) with a card removed and ``prior_status`` sent / approved;
- two open ENGINE cards on one D690 key: the backfill refuses the shop and writes nothing
  (Q271: never silently dropped), while two open MANUAL cards on one key pass.

A dry run counts and writes nothing; a second run writes nothing more (idempotent); after it,
every mirrored card equals its legacy row (the writer test's ``legacy_equals``).
"""

from __future__ import annotations

import json
import uuid
from datetime import date, datetime

import pytest
from sqlalchemy import func, select

from juli_backend.domains.decisions import backfill, reader
from juli_backend.models.card_events import ACTOR_JULI, EVENT_PROPOSED
from juli_backend.models.decision_cards import DecisionCard, DecisionPlan, DecisionPlanCard
from juli_backend.models.models import ActionCard
from juli_backend.models.shop_proposals import ShopProposal
from juli_backend.models.shopee_plans import ShopRecoPlan, ShopRecoPlanCard
from juli_backend.services.card_events.writer import EventSpec, insert_event

pytestmark = pytest.mark.anyio
NOW = datetime(2026, 12, 20, 3, 0, 0)


async def _legacy(
    session,
    shop_id,
    *,
    status="sent",
    subject_type="item",
    item="item-1",
    metric="gmv",
    meta: dict | None | str = "default",
    action=True,
    supersedes=None,
    created=NOW,
) -> uuid.UUID:
    cid = uuid.uuid4()
    session.add(
        ShopProposal(
            id=cid,
            shop_id=shop_id,
            platform="shopee",
            cycle="2026-12",
            kind="price",
            subject_type=subject_type,
            item_id=item if subject_type == "item" else None,
            subject_label="Synthetic",
            change_before={},
            change_after={"change_kind": "price_cut"},
            reason="synthetic",
            status=status,
            revision=1,
            supersedes_id=supersedes,
            code=f"JC-2612-{cid.hex[:6]}",
            created_at=created,
            updated_at=created,
        )
    )
    if action:
        raw = {"source": "shopee_reco"} if meta == "default" else meta
        session.add(
            ActionCard(
                id=cid,
                shop_id=shop_id,
                workflow_key=f"shopee_reco:price_cut:{cid.hex[:12]}",
                subject_type=subject_type,
                subject_id=item or "",
                revision=1,
                priority=1,
                severity="info",
                title="Synthetic card",
                description="",
                recommendation_payload="{}",
                status="shopee_reco",
                metadata_json=None if raw is None else json.dumps(raw),
                computed_at=NOW,
            )
        )
        await session.flush()
        await insert_event(
            session,
            EventSpec(
                shop_id=shop_id,
                card_id=cid,
                event_type=EVENT_PROPOSED,
                actor=ACTOR_JULI,
                occurred_at=created,
                workflow_key="shopee_reco:price",
                subject_type=subject_type,
                subject_id=item or str(cid),
                dedup_key=f"proposed:{cid}",
                model_version="t",
                payload={"id": str(cid), "change_kind": "price_cut", "metric": {"key": metric}},
            ),
        )
    await session.flush()
    return cid


async def _count(session, model, shop_id) -> int:
    return await session.scalar(
        select(func.count()).select_from(model).where(model.shop_id == shop_id)
    )


async def _seed_probe_shapes(session, shop_id) -> dict[str, uuid.UUID]:
    ids: dict[str, uuid.UUID] = {}
    old = await _legacy(session, shop_id, status="superseded", created=datetime(2026, 11, 2))
    ids["superseded"] = old
    ids["sent"] = await _legacy(session, shop_id, status="sent", supersedes=old)
    ids["rejected"] = await _legacy(session, shop_id, status="rejected", item="item-2")
    ids["expired"] = await _legacy(
        session,
        shop_id,
        status="withdrawn",
        item="item-3",
        meta={"withdrawn": {"reason_code": "expired"}},
    )
    ids["null_meta"] = await _legacy(session, shop_id, status="withdrawn", item="item-4", meta=None)
    ids["approved_overdue"] = await _legacy(
        session,
        shop_id,
        status="approved",
        item="item-5",
        meta={"lifecycle": {"overdue_since": "2026-12-10"}},
    )
    ids["executed_closed"] = await _legacy(
        session,
        shop_id,
        status="executed",
        item="item-6",
        meta={"lifecycle": {"closed_at": "2026-12-15T00:00:00", "closed_reason": "finished"}},
    )
    ids["planned"] = await _legacy(session, shop_id, status="planned", item="item-7")
    ids["shop_level"] = await _legacy(session, shop_id, subject_type="shop", item=None)
    ids["campaign"] = await _legacy(
        session, shop_id, subject_type="campaign", item=None, metric="orders"
    )
    ids["no_metric"] = await _legacy(session, shop_id, item="item-8", metric="none")
    ids["chat"] = await _legacy(session, shop_id, item="item-9", meta={"origin": "agent"})
    ids["import"] = await _legacy(session, shop_id, item="item-9", meta={"origin": "import"})
    ids["manual_twin"] = await _legacy(session, shop_id, item="item-9", meta={"origin": "manual"})
    ids["ops_cycle"] = await _legacy(session, shop_id, status="sent", item="item-10", action=False)
    plan = ShopRecoPlan(
        id=uuid.uuid4(),
        shop_id=shop_id,
        status="executed",
        code="KH-1",
        product_windows={},
        created_by={"type": "seller"},
        created_at=NOW,
        updated_at=NOW,
        planned_date=date(2026, 12, 8),
    )
    draft = ShopRecoPlan(
        id=uuid.uuid4(),
        shop_id=shop_id,
        status="draft",
        product_windows={"item-7": 7},
        created_by={},
        created_at=NOW,
        updated_at=NOW,
    )
    session.add_all([plan, draft])
    await session.flush()
    for p, card, prior, removed in (
        (plan, ids["executed_closed"], "approved", None),
        (plan, ids["rejected"], "sent", NOW),
        (draft, ids["planned"], "sent", None),
    ):
        session.add(
            ShopRecoPlanCard(
                id=uuid.uuid4(),
                shop_id=shop_id,
                plan_id=p.id,
                proposal_id=card,
                prior_status=prior,
                added_by={},
                inputs={},
                added_at=NOW,
                removed_at=removed,
            )
        )
    await session.flush()
    ids["plan"], ids["draft_plan"] = plan.id, draft.id
    return ids


async def test_dry_run_counts_and_writes_nothing(session, shop):
    await _seed_probe_shapes(session, shop.id)
    got = await backfill.backfill_shop(session, shop.id, dry_run=True)
    assert (got.cards, got.plans, got.plan_cards, got.conflicts) == (15, 2, 3, 0)
    assert await _count(session, DecisionCard, shop.id) == 0
    assert await _count(session, DecisionPlan, shop.id) == 0


async def test_backfill_mirrors_every_probe_shape_and_is_idempotent(session, shop):
    from tests.domains.decisions.test_writer_mirror import legacy_equals

    ids = await _seed_probe_shapes(session, shop.id)
    assert not await reader.mirrored(session, shop.id)
    got = await backfill.backfill_shop(session, shop.id)
    assert (got.cards, got.plans, got.plan_cards, got.conflicts) == (15, 2, 3, 0)
    assert await reader.mirrored(session, shop.id)
    for name, cid in ids.items():
        if name in ("plan", "draft_plan", "ops_cycle"):
            continue
        await legacy_equals(session, shop.id, cid)
    rows = {r.id: r for r in await session.scalars(select(DecisionCard))}
    assert rows[ids["expired"]].withdrawn_reason == "expired"
    assert rows[ids["null_meta"]].meta == {}
    assert rows[ids["approved_overdue"]].overdue_since == date(2026, 12, 10)
    assert rows[ids["executed_closed"]].closed_reason == "finished"
    assert (rows[ids["shop_level"]].level, rows[ids["shop_level"]].item_id) == ("shop", None)
    assert (rows[ids["campaign"]].level, rows[ids["campaign"]].metric) == ("shop", "orders")
    assert rows[ids["no_metric"]].metric is None
    assert rows[ids["sent"]].supersedes_id == ids["superseded"]
    assert [rows[ids[k]].origin for k in ("chat", "import", "manual_twin", "sent")] == [
        "chat",
        "manual",
        "manual",
        "engine",
    ]
    ops = rows[ids["ops_cycle"]]  # an Ops-cycle proposal: no action card, made by hand
    assert (ops.origin, ops.workflow_key, ops.metric, ops.meta) == ("manual", None, None, {})
    plan_cards = list(await session.scalars(select(DecisionPlanCard)))
    assert {(c.card_id, c.prior_status, c.removed_at) for c in plan_cards} == {
        (ids["executed_closed"], "approved", None),
        (ids["rejected"], "sent", NOW),
        (ids["planned"], "sent", None),
    }
    again = await backfill.backfill_shop(session, shop.id)
    assert (again.cards, again.plans, again.plan_cards) == (0, 0, 0)
    assert await _count(session, DecisionCard, shop.id) == 15


async def test_two_open_engine_cards_on_one_key_refuse_the_shop(session, shop):
    await _legacy(session, shop.id, status="sent", item="item-1", metric="gmv")
    await _legacy(session, shop.id, status="executed", item="item-1", metric="gmv")
    dry = await backfill.backfill_shop(session, shop.id, dry_run=True)
    assert dry.conflicts == 1
    with pytest.raises(backfill.KeyConflict):
        await backfill.backfill_shop(session, shop.id)
    assert await _count(session, DecisionCard, shop.id) == 0
    assert not await reader.mirrored(session, shop.id)


async def test_a_closed_or_finished_twin_is_no_conflict(session, shop):
    await _legacy(session, shop.id, status="sent", item="item-1", metric="gmv")
    await _legacy(
        session,
        shop.id,
        status="executed",
        item="item-1",
        metric="gmv",
        meta={"lifecycle": {"closed_at": "2026-12-15T00:00:00", "closed_reason": "finished"}},
    )
    await _legacy(session, shop.id, status="measured", item="item-1", metric="gmv")
    got = await backfill.backfill_shop(session, shop.id)
    assert (got.cards, got.conflicts) == (3, 0)


async def test_an_unknown_origin_fails_the_shop_loudly(session, shop):
    from juli_backend.domains.decisions import states

    await _legacy(session, shop.id, meta={"origin": "robot"})
    with pytest.raises(states.UnknownOrigin):
        await backfill.backfill_shop(session, shop.id)
    assert await _count(session, DecisionCard, shop.id) == 0


async def test_a_tiktok_proposal_is_never_mirrored_d395(session, shop):
    cid = await _legacy(session, shop.id, action=False)
    p = await session.get(ShopProposal, cid)
    assert p is not None
    p.platform = "tiktok"
    await session.flush()
    got = await backfill.backfill_shop(session, shop.id)
    assert got.cards == 0 and got.skipped_tiktok == 1
    assert not await reader.mirrored(session, shop.id)  # the shop keeps its legacy read
