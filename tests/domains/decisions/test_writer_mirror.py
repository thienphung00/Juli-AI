"""ETL-R5: ``domains.decisions.writer`` writes the card tables and nothing else.

The legacy rows keep their own one writer (t1's gate): ``cycle.py`` for ``shop_proposals``,
``store`` for the Shopee ``action_cards`` row. Those call the writer for the same move, and
``test_legacy_hooks`` checks the two rows agree after every move (Q272) through
:func:`legacy_equals`, which lives here: status, the change, code, queue place, plan, the
folded ``action_cards`` fields and the metadata (with the typed lifecycle markers read from it).
Synthetic shop, no client data.
"""

from __future__ import annotations

import json
import uuid
from datetime import date, datetime

import pytest
from sqlalchemy import func, select

from juli_backend.domains.decisions import states, writer
from juli_backend.models.decision_cards import DecisionCard
from juli_backend.models.models import ActionCard
from juli_backend.models.shop_proposals import ShopProposal

pytestmark = pytest.mark.anyio
NOW = datetime(2026, 12, 20, 3, 0, 0)
LEGACY_CARD_STATUS = "shopee_reco"  # ``store.CARD_STATUS``


def _new(shop_id: uuid.UUID, **over) -> writer.NewCard:
    cid = over.pop("id", uuid.uuid4())
    base = dict(
        id=cid,
        shop_id=shop_id,
        cycle="2026-12",
        kind="price",
        subject_type="item",
        item_id="item-1",
        subject_label="Synthetic product",
        change_after={"change_kind": "price_cut", "price": 1},
        reason="synthetic",
        metric="gmv",
        origin=None,
        now=NOW,
        code=f"JC-2612-{cid.hex[:4]}",
        product_queue=1,
        workflow_key=f"shopee_reco:price_cut:{cid.hex[:12]}",
        priority=3,
        title="Synthetic card",
        meta={"source": "shopee_reco", "code": "x", "plan_days": 14},
    )
    base.update(over)
    return writer.NewCard(**base)


def _proposal(shop_id: uuid.UUID, cid: uuid.UUID, *, status: str = "draft") -> ShopProposal:
    """A legacy row as its writer holds it (not stored: the writer only reads its keys)."""
    return ShopProposal(id=cid, shop_id=shop_id, platform="shopee", status=status)


async def legacy_equals(session, shop_id: uuid.UUID, card_id: uuid.UUID) -> None:
    await session.flush()
    row = await session.scalar(select(DecisionCard).where(DecisionCard.id == card_id))
    p = await session.scalar(select(ShopProposal).where(ShopProposal.id == card_id))
    a = await session.scalar(select(ActionCard).where(ActionCard.id == card_id))
    assert row is not None and p is not None and a is not None
    for name in (
        "shop_id",
        "platform",
        "status",
        "cycle",
        "kind",
        "subject_type",
        "item_id",
        "subject_label",
        "change_before",
        "change_after",
        "reason",
        "planned_start",
        "revision",
        "supersedes_id",
        "code",
        "product_queue",
        "sent_at",
        "lever_plan_id",
    ):
        assert getattr(row, name) == getattr(p, name), name
    assert (row.workflow_key, row.priority, row.title) == (a.workflow_key, a.priority, a.title)
    assert a.status == LEGACY_CARD_STATUS
    assert row.meta == json.loads(a.metadata_json or "{}")
    life = row.meta.get("lifecycle") or {}
    assert (row.overdue_since is not None) == bool(life.get("overdue_since"))
    assert (row.closed_at is not None) == bool(life.get("closed_at"))
    assert row.closed_reason == life.get("closed_reason")
    assert row.withdrawn_reason == (row.meta.get("withdrawn") or {}).get("reason_code")


async def _counts(session, cid) -> list[int]:
    return [
        await session.scalar(select(func.count()).select_from(m).where(m.id == cid))
        for m in (DecisionCard, ShopProposal, ActionCard)
    ]


async def test_create_card_writes_the_card_row_only(session, shop):
    new = _new(shop.id)
    row = await writer.create_card(session, new)
    await session.flush()
    assert (row.status, row.origin, row.level, row.metric) == ("draft", "engine", "product", "gmv")
    assert await _counts(session, new.id) == [1, 0, 0]  # legacy rows: their own writers


@pytest.mark.parametrize("subject_type", ["shop", "campaign"])
async def test_shop_and_campaign_cards_have_no_item(session, shop, subject_type):
    row = await writer.create_card(session, _new(shop.id, subject_type=subject_type))
    assert (row.level, row.item_id) == ("shop", None)


@pytest.mark.parametrize(("raw", "origin"), [("agent", "chat"), ("import", "manual")])
async def test_origin_is_mapped_and_the_raw_value_stays_in_meta(session, shop, raw, origin):
    new = _new(shop.id, origin=raw, meta={"origin": raw})
    row = await writer.create_card(session, new)
    assert row.origin == origin and row.meta["origin"] == raw


async def test_every_card_but_the_bottleneck_engines_is_written_unenforced(session, shop):
    """D714: reco-engine, manual and Chat cards write ``key_enforced = false``."""
    rows = [
        await writer.create_card(session, _new(shop.id, origin=raw))
        for raw in (None, "manual", "agent")
    ]
    await session.flush()
    assert [r.key_enforced for r in rows] == [False, False, False]


async def test_the_bottleneck_entry_point_writes_an_enforced_engine_card(session, shop):
    new = _new(shop.id)
    row = await writer.create_bottleneck_card(session, new)
    await session.flush()
    assert (row.key_enforced, row.origin, row.metric, row.status) == (
        True,
        "engine",
        "gmv",
        "draft",
    )


@pytest.mark.parametrize("over", [{"origin": "manual"}, {"origin": "agent"}, {"metric": None}])
async def test_the_bottleneck_entry_point_takes_only_an_engine_card_with_a_metric(
    session, shop, over
):
    new = _new(shop.id, **over)
    with pytest.raises(ValueError):
        await writer.create_bottleneck_card(session, new)
    assert await session.get(DecisionCard, new.id) is None


async def test_an_unknown_origin_writes_nothing(session, shop):
    new = _new(shop.id, origin="robot")
    with pytest.raises(states.UnknownOrigin):
        await writer.create_card(session, new)
    assert await session.get(DecisionCard, new.id) is None


async def test_a_transition_follows_the_legacy_status_and_refuses_a_move_it_does_not_name(
    session, shop
):
    new = _new(shop.id)
    row = await writer.create_card(session, new)
    p = _proposal(shop.id, new.id)
    assert await writer.transition(session, p, "send", src="draft", now=NOW) == "sent"
    assert (row.status, row.sent_at, row.updated_at) == ("sent", NOW, NOW)
    with pytest.raises(states.IllegalTransition):
        await writer.transition(session, p, "execute", src="sent", now=NOW)
    assert row.status == "sent"


async def test_a_card_not_mirrored_yet_is_checked_and_left_to_the_backfill(session, shop):
    p = _proposal(shop.id, uuid.uuid4())
    assert await writer.transition(session, p, "send", src="draft", now=NOW) == "sent"
    with pytest.raises(states.IllegalTransition):
        await writer.transition(session, p, "plan_approve", src="sent", now=NOW)
    assert await writer.set_fields(session, p, code="X") is None
    assert await session.get(DecisionCard, p.id) is None


async def test_a_tiktok_card_is_never_written_d395(session, shop):
    p = ShopProposal(id=uuid.uuid4(), shop_id=shop.id, platform="tiktok", status="draft")
    await writer.transition(session, p, "send", src="draft", now=NOW)
    assert await writer.mirror_new(session, p) is None


async def test_markers_follow_the_metadata_and_are_checked(session, shop):
    from juli_backend.services.shop_proposals import lifecycle

    new = _new(shop.id)
    row = await writer.create_card(session, new)
    p = _proposal(shop.id, new.id)
    await writer.transition(session, p, "send", src="draft", now=NOW)
    await writer.transition(session, p, "approve", src="sent", now=NOW)
    patch = lifecycle.mark_overdue(row.meta, date(2026, 12, 21))
    await writer.mark(session, shop.id, new.id, "mark_overdue", patch=patch)
    assert row.overdue_since == date(2026, 12, 21) and row.status == "approved"
    with pytest.raises(states.IllegalTransition):  # already quá hạn
        await writer.mark(session, shop.id, new.id, "mark_overdue", patch={})
    patch = lifecycle.mark_closed(row.meta, lifecycle.CLOSED_OVERDUE, NOW)
    await writer.mark(session, shop.id, new.id, "close", patch=patch)
    assert row.closed_reason == "overdue" and row.status == "approved"


async def test_follow_meta_takes_the_stored_metadata_whole(session, shop):
    new = _new(shop.id)
    row = await writer.create_card(session, new)
    await writer.follow_meta(
        session, shop.id, new.id, {"withdrawn": {"reason_code": "expired"}, "at": date(2026, 1, 2)}
    )
    assert row.withdrawn_reason == "expired"
    assert row.meta == {"withdrawn": {"reason_code": "expired"}, "at": "2026-01-02"}


async def test_set_fields_refuses_a_status(session, shop):
    new = _new(shop.id)
    row = await writer.create_card(session, new)
    p = _proposal(shop.id, new.id)
    await writer.set_fields(session, p, product_queue=2, planned_start=date(2026, 12, 24))
    assert (row.product_queue, row.planned_start) == (2, date(2026, 12, 24))
    with pytest.raises(ValueError):
        await writer.set_fields(session, p, status="approved")


async def test_a_revision_fills_the_row_its_revise_made(session, shop):
    """``existing``: ADR-118's ``revise`` made the proposal and its manual row; the board card
    then fills that row (engine, metric, card fields), and keeps the revision's own fields."""
    old = uuid.uuid4()
    existing = ShopProposal(
        id=uuid.uuid4(),
        shop_id=shop.id,
        platform="shopee",
        cycle="2026-12",
        kind="price",
        subject_type="item",
        item_id="item-1",
        subject_label="Synthetic product",
        change_before={},
        change_after={"change_kind": "price_cut", "price": 1},
        reason="synthetic",
        status="draft",
        revision=2,
        supersedes_id=old,
        created_at=NOW,
        updated_at=NOW,
    )
    session.add(existing)
    await session.flush()
    made = await writer.mirror_new(session, existing)
    assert made is not None and (made.origin, made.metric) == ("manual", None)
    row = await writer.create_card(session, _new(shop.id, id=existing.id), existing=existing)
    await session.flush()
    assert row is made
    assert (row.origin, row.metric, row.revision, row.supersedes_id) == ("engine", "gmv", 2, old)
    assert row.key_enforced is False


def test_metric_of_reads_the_card_metric_and_drops_none():
    assert writer.metric_of({"metric": {"key": "orders"}}) == "orders"
    assert writer.metric_of({"metric": {"key": "none"}}) is None
    assert writer.metric_of({}) is None
