"""ETL-R5 A3 / Q272: ``domains.decisions.writer`` is the one writer of the card tables and keeps
the legacy mirror (``shop_proposals`` + the Shopee ``action_cards`` row) equal to the
authoritative ``decision_cards`` row after every write and every transition.

The equality is checked field by field through :func:`legacy_equals`: status, the change,
code, queue place, the folded ``action_cards`` fields and the metadata (with the typed
lifecycle markers read from it). Synthetic shop, no client data.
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
        action_subject_type="item",
        action_subject_id="item-1",
        priority=3,
        title="Synthetic card",
        meta={"source": "shopee_reco", "code": "x", "plan_days": 14},
    )
    base.update(over)
    return writer.NewCard(**base)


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
    ):
        assert getattr(row, name) == getattr(p, name), name
    assert (row.workflow_key, row.priority, row.title) == (a.workflow_key, a.priority, a.title)
    assert a.status == writer.LEGACY_CARD_STATUS
    assert row.meta == json.loads(a.metadata_json or "{}")
    life = row.meta.get("lifecycle") or {}
    assert (row.overdue_since is not None) == bool(life.get("overdue_since"))
    assert (row.closed_at is not None) == bool(life.get("closed_at"))
    assert row.closed_reason == life.get("closed_reason")
    assert row.withdrawn_reason == (row.meta.get("withdrawn") or {}).get("reason_code")


async def test_create_card_writes_one_card_and_its_mirror(session, shop):
    new = _new(shop.id)
    row = await writer.create_card(session, new)
    await legacy_equals(session, shop.id, new.id)
    assert (row.status, row.origin, row.level, row.metric) == ("draft", "engine", "product", "gmv")
    counts = [
        await session.scalar(select(func.count()).select_from(m).where(m.id == new.id))
        for m in (DecisionCard, ShopProposal, ActionCard)
    ]
    assert counts == [1, 1, 1]


@pytest.mark.parametrize(
    ("subject_type", "item", "level", "stored_item"),
    [("shop", None, "shop", None), ("campaign", None, "shop", None)],
)
async def test_shop_and_campaign_cards_have_no_item(
    session, shop, subject_type, item, level, stored_item
):
    new = _new(shop.id, subject_type=subject_type, item_id=item, action_subject_type=subject_type)
    row = await writer.create_card(session, new)
    assert (row.level, row.item_id) == (level, stored_item)
    await legacy_equals(session, shop.id, new.id)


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
    assert [r.key_enforced for r in rows] == [False, False, False]


async def test_the_bottleneck_entry_point_writes_an_enforced_engine_card(session, shop):
    new = _new(shop.id)
    row = await writer.create_bottleneck_card(session, new)
    assert (row.key_enforced, row.origin, row.metric, row.status) == (
        True,
        "engine",
        "gmv",
        "draft",
    )
    await legacy_equals(session, shop.id, new.id)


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


async def test_the_mirror_holds_after_every_transition_of_a_card_life(session, shop):
    new = _new(shop.id)
    await writer.create_card(session, new)
    for name, to in (
        ("send", None),
        ("plan_add", None),
        ("plan_remove", "sent"),
        ("approve", None),
        ("execute", None),
        ("measure", None),
    ):
        await writer.transition(session, shop.id, new.id, name, now=NOW, to=to)
        await legacy_equals(session, shop.id, new.id)
    row = await session.get(DecisionCard, new.id)
    assert row is not None and row.status == "measured"


async def test_an_illegal_transition_raises_and_moves_nothing(session, shop):
    new = _new(shop.id)
    await writer.create_card(session, new)
    with pytest.raises(states.IllegalTransition):
        await writer.transition(session, shop.id, new.id, "execute", now=NOW)
    await legacy_equals(session, shop.id, new.id)
    row = await session.get(DecisionCard, new.id)
    assert row is not None and row.status == "draft"


async def test_markers_follow_the_metadata_and_a_closed_card_takes_no_move(session, shop):
    from juli_backend.services.shop_proposals import lifecycle

    new = _new(shop.id)
    await writer.create_card(session, new)
    for name in ("send", "approve"):
        await writer.transition(session, shop.id, new.id, name, now=NOW)
    row = await session.get(DecisionCard, new.id)
    assert row is not None
    await writer.mark(
        session,
        shop.id,
        new.id,
        "mark_overdue",
        patch=lifecycle.mark_overdue(row.meta, date(2026, 12, 21)),
    )
    await legacy_equals(session, shop.id, new.id)
    assert row.overdue_since == date(2026, 12, 21) and row.status == "approved"
    with pytest.raises(states.IllegalTransition):  # already quá hạn
        await writer.mark(session, shop.id, new.id, "mark_overdue", patch={})
    await writer.mark(
        session,
        shop.id,
        new.id,
        "close",
        patch=lifecycle.mark_closed(row.meta, lifecycle.CLOSED_OVERDUE, NOW),
    )
    await legacy_equals(session, shop.id, new.id)
    assert row.closed_reason == "overdue" and row.status == "approved"
    with pytest.raises(states.IllegalTransition):
        await writer.transition(session, shop.id, new.id, "execute", now=NOW)


async def test_withdrawn_reason_is_read_from_the_metadata(session, shop):
    new = _new(shop.id)
    await writer.create_card(session, new)
    await writer.transition(session, shop.id, new.id, "send", now=NOW)
    await writer.transition(session, shop.id, new.id, "withdraw", now=NOW)
    row = await writer.set_meta(session, shop.id, new.id, {"withdrawn": {"reason_code": "expired"}})
    assert row.withdrawn_reason == "expired"
    await legacy_equals(session, shop.id, new.id)
    await writer.transition(session, shop.id, new.id, "reopen_expired", now=NOW)
    await legacy_equals(session, shop.id, new.id)


async def test_set_fields_mirrors_and_refuses_a_status(session, shop):
    new = _new(shop.id)
    await writer.create_card(session, new)
    await writer.set_fields(
        session, shop.id, new.id, now=NOW, product_queue=2, planned_start=date(2026, 12, 24)
    )
    await legacy_equals(session, shop.id, new.id)
    with pytest.raises(ValueError):
        await writer.set_fields(session, shop.id, new.id, now=NOW, status="approved")


async def test_a_revision_keeps_the_proposal_cycle_made(session, shop):
    """``existing``: ADR-118's revise made the proposal; the writer adds the card, not a
    second proposal, and the code lands on the existing one."""
    cid = uuid.uuid4()
    existing = ShopProposal(
        id=cid,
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
        supersedes_id=uuid.uuid4(),
        created_at=NOW,
        updated_at=NOW,
    )
    session.add(existing)
    await session.flush()
    new = _new(shop.id, id=cid)
    row = await writer.create_card(session, new, existing=existing)
    assert (row.revision, row.supersedes_id) == (2, existing.supersedes_id)
    await legacy_equals(session, shop.id, cid)


def test_metric_of_reads_the_card_metric_and_drops_none():
    assert writer.metric_of({"metric": {"key": "orders"}}) == "orders"
    assert writer.metric_of({"metric": {"key": "none"}}) is None
    assert writer.metric_of({}) is None
