"""t4-own-writes (batch-1217-w1-etl-w2): the races and edges the W1 verifier left open.

F1: a read dated inside a Juli run's window is Juli's although its ``run_write_values`` row
landed later and the run has since completed. Creation webhook before the ledger row is marked
succeeded: Juli's own creation. F2: the creation ids come from the real output models through the
real ledger writer, not hand-built outcomes. F3: the open-card rule is exactly 14 days, and a
close that happened after the change does not reach back. A2: the backfill's recomputed labels
use the same card state and read-backs as the live path. F7: queries per ``record_change``.
Synthetic data only; SQLite schema.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import event, select

from juli_backend.models.card_events import EVENT_SELLER_CHANGE, CardEvent
from juli_backend.services.agent.runner.ledger import ToolExecutionLedger
from juli_backend.services.agent.runner.write_capture import FieldWrite
from juli_backend.services.agent.tools.catalog_create import CreateProductOutput
from juli_backend.services.agent.tools.promotion_create import CreateProductDiscountOutput
from juli_backend.services.card_events import natural
from juli_backend.services.product_history import store
from juli_backend.services.tiktok_cards import match
from tests.unit.test_change_attribution import T0
from tests.unit.test_own_write_attribution_producer import (
    _baseline,
    _juli_writes,
    _Pid,
    _read,
    _sent,
    _setup,
)


def _now() -> datetime:
    return datetime.now(UTC).replace(tzinfo=None)


# -- F1: the run window ------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_a_read_before_its_write_row_is_juli_when_the_run_has_completed(session):
    """Original race, run already ``completed``: the read is dated before the recorder INSERT."""
    shop, product, run, card = await _setup(session, status="completed", card_status="approved")
    base = await _baseline(session, shop, product, title="Cũ")
    await _sent(session, shop, run, product, title="Mới")
    rec = await _juli_writes(
        session, shop, product, run, [FieldWrite("title", "Cũ", "Mới", "read_back")]
    )
    run.started_at = rec - timedelta(minutes=10)
    run.completed_at = rec + timedelta(minutes=1)
    await session.flush()
    out = await _read(
        session, shop, product, base.snapshot, rec - timedelta(seconds=20), title="Mới"
    )
    [row] = out.changes
    assert row.attribution == "juli", row.field_attribution
    assert row.details["card_id"] == str(card.id)


@pytest.mark.asyncio
async def test_a_read_long_after_the_run_window_without_a_write_row_stays_a_seller_change(session):
    """The window is the run's own: five hours after it ended, the same value is not Juli's."""
    shop, product, run, _ = await _setup(session, status="completed", card_status="approved")
    base = await _baseline(session, shop, product, title="Cũ")
    await _sent(session, shop, run, product, title="Mới")
    started = _now()
    run.started_at = started - timedelta(minutes=10)
    run.completed_at = started
    await session.flush()
    seen = started + timedelta(hours=5)
    out = await _read(session, shop, product, base.snapshot, seen, update_at=seen, title="Mới")
    [row] = out.changes
    assert row.attribution == "seller_change"


@pytest.mark.asyncio
async def test_a_read_inside_the_window_with_another_value_stays_a_seller_change(session):
    shop, product, run, _ = await _setup(session, status="completed", card_status="approved")
    base = await _baseline(session, shop, product, title="Cũ")
    await _sent(session, shop, run, product, title="Mới")
    started = _now()
    run.started_at = started - timedelta(minutes=10)
    run.completed_at = started + timedelta(minutes=5)
    await session.flush()
    out = await _read(
        session, shop, product, base.snapshot, started + timedelta(minutes=1), title="Khác"
    )
    [row] = out.changes
    assert row.attribution == "seller_change"


# -- creation webhook before the ledger row is succeeded --------------------------------------


async def _in_flight(session, shop, run, tool, call="call-1"):
    """The claim row the real ledger inserts before the vendor call (status ``in_flight``)."""

    def insert(sync_session):
        ToolExecutionLedger(sync_session, shop_id=shop.id)._insert_in_flight(run.id, call, tool)

    await session.run_sync(insert)


@pytest.mark.asyncio
async def test_a_creation_webhook_before_the_ledger_success_is_juli_with_the_card(session):
    shop, product, run, card = await _setup(session, status="running", card_status="approved")
    await _in_flight(session, shop, run, "create_product")
    out = await _read(session, shop, _Pid("tt-made-1"), None, _now() + timedelta(minutes=1))
    [row] = out.changes
    assert (row.kind, row.attribution, row.juli_write) == ("creation", "juli", True)
    assert row.details["card_id"] == str(card.id)


@pytest.mark.asyncio
async def test_a_creation_with_no_open_creation_run_is_a_seller_creation(session):
    shop, product, run, _ = await _setup(session, status="completed", card_status="approved")
    await _in_flight(session, shop, run, "create_product")
    out = await _read(session, shop, _Pid("tt-seller-1"), None, _now() + timedelta(minutes=1))
    assert out.changes[0].attribution == "seller_change"


@pytest.mark.asyncio
async def test_two_open_creation_runs_are_ambiguous_and_stay_a_seller_creation(session):
    shop, product, run, _ = await _setup(session, status="running", card_status="approved")
    await _in_flight(session, shop, run, "create_product", call="call-a")
    await _in_flight(session, shop, run, "create_product", call="call-b")
    out = await _read(session, shop, _Pid("tt-made-2"), None, _now() + timedelta(minutes=1))
    assert out.changes[0].attribution == "seller_change"


@pytest.mark.asyncio
async def test_a_discount_webhook_before_the_ledger_success_is_juli_with_the_card(session):
    shop, product, run, card = await _setup(session, status="running", card_status="approved")
    await _in_flight(session, shop, run, "create_product_discount")
    when = _now() + timedelta(minutes=1)
    row = await store.record_change(
        session,
        shop_id=shop.id,
        tiktok_product_id=product.tiktok_product_id,
        kind="promotion",
        fields=["start", "direct_discount"],
        occurred_at=when,
        detected_at=when,
        source="webhook_63",
        juli_write=False,
        details={"activity_id": "act-new"},
        dedup_key="promo:act-new:start",
    )
    assert row is not None
    assert (row.attribution, row.juli_write) == ("juli", True)
    assert row.details["card_id"] == str(card.id)


# -- F2: the real writers ----------------------------------------------------------------------


def test_the_ledger_keys_are_fields_of_the_real_output_models():
    assert match.CREATED_PRODUCT == ("create_product", "tiktok_product_id")
    assert match.CREATED_DISCOUNT == ("create_product_discount", "activity_id")
    assert match.CREATED_PRODUCT[1] in CreateProductOutput.model_fields
    assert match.CREATED_DISCOUNT[1] in CreateProductDiscountOutput.model_fields


@pytest.mark.asyncio
async def test_a_product_created_through_the_real_ledger_and_output_model_is_juli(session):
    shop, product, run, card = await _setup(session, status="running", card_status="approved")

    def write(sync_session):
        return ToolExecutionLedger(sync_session, shop_id=shop.id).execute_write(
            workflow_run_id=run.id,
            tool_call_id="call-1",
            operation="create_product",
            perform=lambda: CreateProductOutput(
                ok=True, tiktok_product_id="tt-made-9", status="ACTIVATE"
            ).model_dump(mode="json"),
        )

    await session.run_sync(write)
    out = await _read(session, shop, _Pid("tt-made-9"), None, T0)
    [row] = out.changes
    assert (row.kind, row.attribution, row.juli_write) == ("creation", "juli", True)
    assert row.details["card_id"] == str(card.id)
    other = await _read(session, shop, _Pid("tt-seller-9"), None, T0)
    assert other.changes[0].attribution == "seller_change"


@pytest.mark.asyncio
async def test_a_discount_created_through_the_real_ledger_and_output_model_is_juli(session):
    shop, product, run, card = await _setup(session, status="running", card_status="approved")

    def write(sync_session):
        return ToolExecutionLedger(sync_session, shop_id=shop.id).execute_write(
            workflow_run_id=run.id,
            tool_call_id="call-1",
            operation="create_product_discount",
            perform=lambda: CreateProductDiscountOutput(
                ok=True, activity_id="act-real-1", status="ONGOING"
            ).model_dump(mode="json"),
        )

    await session.run_sync(write)
    row = await store.record_change(
        session,
        shop_id=shop.id,
        tiktok_product_id=product.tiktok_product_id,
        kind="promotion",
        fields=["start", "direct_discount"],
        occurred_at=T0,
        detected_at=T0,
        source="webhook_63",
        juli_write=False,
        details={"activity_id": "act-real-1"},
        dedup_key="promo:act-real-1:start",
    )
    assert row is not None
    assert (row.attribution, row.juli_write) == ("juli", True)
    assert row.details["card_id"] == str(card.id)


# -- F3: the 14 days ----------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_exactly_14_days_after_the_approval_the_open_card_rule_has_expired(session):
    shop, product, run, card = await _setup(session, card_status="approved")
    base = await _baseline(session, shop, product, title="Cũ")
    rec = await _juli_writes(
        session, shop, product, run, [FieldWrite("title", "Cũ", "Mới", "intended")]
    )
    card.approved_at = rec
    await session.flush()
    seen = rec + timedelta(days=14)
    out = await _read(session, shop, product, base.snapshot, seen, update_at=seen, title="Mới")
    assert out.changes[0].attribution == "seller_change"


@pytest.mark.asyncio
async def test_a_card_closed_after_the_change_was_open_at_the_change(session):
    """A change dated while the card was open stays Juli's although the card closed since."""
    shop, product, run, card = await _setup(session, card_status="approved")
    base = await _baseline(session, shop, product, title="Cũ")
    rec = await _juli_writes(
        session, shop, product, run, [FieldWrite("title", "Cũ", "Mới", "intended")]
    )
    card.approved_at = rec
    card.metadata_json = json.dumps(
        {"lifecycle": {"closed_at": (rec + timedelta(days=10)).isoformat()}}
    )
    await session.flush()
    seen = rec + timedelta(days=5)
    out = await _read(session, shop, product, base.snapshot, seen, update_at=seen, title="Mới")
    [row] = out.changes
    assert row.attribution == "juli", row.field_attribution


@pytest.mark.asyncio
async def test_a_card_closed_before_the_change_is_not_open_at_the_change(session):
    shop, product, run, card = await _setup(session, card_status="approved")
    base = await _baseline(session, shop, product, title="Cũ")
    rec = await _juli_writes(
        session, shop, product, run, [FieldWrite("title", "Cũ", "Mới", "intended")]
    )
    card.approved_at = rec
    card.metadata_json = json.dumps(
        {"lifecycle": {"closed_at": (rec + timedelta(days=2)).isoformat()}}
    )
    await session.flush()
    seen = rec + timedelta(days=5)
    out = await _read(session, shop, product, base.snapshot, seen, update_at=seen, title="Mới")
    assert out.changes[0].attribution == "seller_change"


# -- A2: the backfill relabeller uses card state and read-backs ---------------------------------


async def _legacy(session, row):
    """Make ``row`` a row from before stored labels: the backfill has to compute them."""
    row.field_attribution = None
    row.juli_write = False
    await session.flush()


async def _specs_of(session, shop, row):
    """The backfill's ``seller_change`` specs of one change (the baseline read has its own)."""
    specs = await natural.seller_change_specs(session, shop.id)
    return [s for s in specs if s.payload["external_change_id"] == row.id]


@pytest.mark.asyncio
async def test_the_backfill_keeps_a_change_juli_while_its_card_was_open(session):
    shop, product, run, card = await _setup(session, card_status="approved")
    base = await _baseline(session, shop, product, title="Cũ")
    rec = await _juli_writes(
        session, shop, product, run, [FieldWrite("title", "Cũ", "Mới", "intended")]
    )
    card.approved_at = rec
    await session.flush()
    seen = rec + timedelta(hours=80)
    out = await _read(session, shop, product, base.snapshot, seen, update_at=seen, title="Mới")
    [row] = out.changes
    assert row.attribution == "juli"
    await _legacy(session, row)
    assert await _specs_of(session, shop, row) == []


@pytest.mark.asyncio
async def test_the_backfill_labels_a_change_after_the_card_expired_a_seller_change(session):
    shop, product, run, card = await _setup(session, card_status="approved")
    base = await _baseline(session, shop, product, title="Cũ")
    rec = await _juli_writes(
        session, shop, product, run, [FieldWrite("title", "Cũ", "Mới", "intended")]
    )
    card.approved_at = rec
    await session.flush()
    seen = rec + timedelta(days=15)
    out = await _read(session, shop, product, base.snapshot, seen, update_at=seen, title="Mới")
    [row] = out.changes
    await _legacy(session, row)
    [spec] = await _specs_of(session, shop, row)
    assert spec.payload["attribution"] == "seller_change"


@pytest.mark.asyncio
async def test_the_backfill_uses_the_read_back_of_the_description(session):
    """A formatting edit after the first read is a seller change in the backfill too (D524 F4)."""
    shop, product, run, _ = await _setup(session)
    base = await _baseline(session, shop, product, description="<p>cũ</p>")
    rec = await _juli_writes(
        session, shop, product, run, [FieldWrite("description", "cũ", "mới", "intended")]
    )
    first = await _read(
        session, shop, product, base.snapshot, rec + timedelta(minutes=5), description="<p>mới</p>"
    )
    second = await _read(
        session,
        shop,
        product,
        first.snapshot,
        rec + timedelta(minutes=10),
        description="<p><b>mới</b></p>",
    )
    [row] = second.changes
    assert row.field_attribution["description"] == "seller_change"
    await _legacy(session, row)
    [spec] = await _specs_of(session, shop, row)
    assert spec.payload["field_attribution"]["description"] == "seller_change"
    # the same row without the read-back would have matched the plain text: the backfill agrees
    # with the live label only because it read the read-back
    events = (
        (
            await session.execute(
                select(CardEvent).where(CardEvent.event_type == EVENT_SELLER_CHANGE)
            )
        )
        .scalars()
        .all()
    )
    assert events  # the live path wrote its own seller_change row for this change


# -- F7: queries per record_change ---------------------------------------------------------------

#: statements per ``record_change`` (SQLite, one row, nothing else recorded). Measured on the base
#: commit d277509ff and after this slice: seller content change 5 -> 5, Juli creation 2 -> 2,
#: seller promotion webhook row 6 -> 7 (+1: the in-flight creation lookup, ``open_creation``).
#: The budgets are the "after" numbers, so a new per-row query fails here.
RECORD_CHANGE_SELLER_MAX = 5
RECORD_CHANGE_JULI_MAX = 2
RECORD_CHANGE_PROMOTION_MAX = 7


async def _count_statements(engine, call):
    statements: list[str] = []

    def _count(conn, cursor, statement, *args):
        statements.append(statement)

    event.listen(engine.sync_engine, "before_cursor_execute", _count)
    try:
        result = await call()
    finally:
        event.remove(engine.sync_engine, "before_cursor_execute", _count)
    return result, statements


@pytest.mark.asyncio
async def test_record_change_query_count_of_a_seller_content_change(session, engine):
    shop, product, run, _ = await _setup(session)
    await _baseline(session, shop, product, title="Cũ")

    async def call():
        return await store.record_change(
            session,
            shop_id=shop.id,
            tiktok_product_id=product.tiktok_product_id,
            kind="content",
            fields=["attributes"],
            occurred_at=T0,
            detected_at=T0,
            source="webhook_15",
            juli_write=False,
            details={},
            dedup_key="count:seller-1",
        )

    row, statements = await _count_statements(engine, call)
    assert row is not None and row.attribution == "seller_change"
    print(f"RECORD_CHANGE_QUERIES seller_change={len(statements)}")
    assert len(statements) <= RECORD_CHANGE_SELLER_MAX


@pytest.mark.asyncio
async def test_record_change_query_count_of_a_juli_creation_with_its_card(session, engine):
    shop, product, run, _ = await _setup(session, status="running", card_status="approved")
    await _in_flight(session, shop, run, "create_product")
    when = _now() + timedelta(minutes=1)

    async def call():
        return await store.record_change(
            session,
            shop_id=shop.id,
            tiktok_product_id="tt-made-count",
            kind="creation",
            fields=["product"],
            occurred_at=when,
            detected_at=when,
            source="webhook_15",
            juli_write=True,
            details={},
            dedup_key="count:created-1",
        )

    row, statements = await _count_statements(engine, call)
    assert row is not None
    print(f"RECORD_CHANGE_QUERIES juli_creation={len(statements)}")
    assert len(statements) <= RECORD_CHANGE_JULI_MAX


@pytest.mark.asyncio
async def test_record_change_query_count_of_a_seller_promotion_webhook_row(session, engine):
    shop, product, run, _ = await _setup(session)
    when = _now()

    async def call():
        return await store.record_change(
            session,
            shop_id=shop.id,
            tiktok_product_id=product.tiktok_product_id,
            kind="promotion",
            fields=["start", "direct_discount"],
            occurred_at=when,
            detected_at=when,
            source="webhook_63",
            juli_write=False,
            details={"activity_id": "act-seller"},
            dedup_key="count:promo-1",
        )

    row, statements = await _count_statements(engine, call)
    assert row is not None and row.attribution == "seller_change"
    print(f"RECORD_CHANGE_QUERIES promotion={len(statements)}")
    assert len(statements) <= RECORD_CHANGE_PROMOTION_MAX


# -- F6: the screen reads only the seller's rows --------------------------------------------------


@pytest.mark.asyncio
async def test_the_measurement_overlap_lists_the_seller_row_and_not_the_juli_row_with_a_card(
    session,
):
    """A Juli row (``details.card_id``) never reaches Đo lường's "Bị ảnh hưởng bởi thay đổi khác";
    the Demo test ``t4-juli-row-and-overdue-label.test.tsx`` renders the JSON this returns."""
    from juli_backend.services.product_history import overlap

    shop, product, run, card = await _setup(session, card_status="approved")
    base = await _baseline(session, shop, product, title="Cũ")
    rec = await _juli_writes(
        session, shop, product, run, [FieldWrite("title", "Cũ", "Mới", "intended")]
    )
    mine = await _read(
        session, shop, product, base.snapshot, rec + timedelta(minutes=5), title="Mới"
    )
    assert mine.changes[0].details["card_id"] == str(card.id)
    theirs = await _read(
        session, shop, product, mine.snapshot, rec + timedelta(hours=2), title="Của người bán"
    )
    assert theirs.changes[0].attribution == "seller_change"
    listed = await overlap.external_changes_overlapping(
        session,
        shop.id,
        product.tiktok_product_id,
        rec - timedelta(days=1),
        rec + timedelta(days=1),
    )
    kinds = [(c.kind, c.fields) for c in listed if c.kind != "creation"]
    assert kinds == [("content", ["title"])]
    assert len(kinds) == 1
    assert set(listed[-1].to_json()) == {"kind", "fields", "occurred_at", "source"}


# -- G-LINKED: the consumers of the close reason ---------------------------------------------------


@pytest.mark.parametrize(
    ("reason", "optimizable"), [("finished", True), ("khong_ket_luan", False), ("overdue", False)]
)
def test_the_optimize_button_is_offered_only_to_a_card_that_finished(reason, optimizable):
    """``execution_state._optimize_fields`` (Shopee ``measure.py`` reads no close reason): an
    ``overdue`` close is never "Tối ưu" material, like an inconclusive one."""
    from types import SimpleNamespace

    from juli_backend.services.shopee_recommendations import execution_state

    fields = execution_state._optimize_fields(
        SimpleNamespace(id="card-1", code="C1", item_id="p1"),
        {"change_kind": "title"},
        {"state": "closed", "closed_reason": reason},
        {"verdict": None},
        {"actual": None},
    )
    assert fields["can_optimize"] is optimizable
    assert fields["closed"] is True
