"""Producer-side: a Juli write recorded by the real recorder, then read back through the real
``store.record_read`` -> ``record_change`` path (B10-tiktok-own-write-as-seller-change).

Three suspects for "a Juli write stored as a seller change", one case each. The write rows
come from ``SqlWriteValueRecorder`` and ``record_listing_write_values``, never hand-built.
SQLite schema (the Postgres on this machine is unreachable from the sandbox); the Postgres
claim is in ``tests/integration/test_change_attribution_db.py``.
"""

from __future__ import annotations

import calendar
import json
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import select

from juli_backend.models.models import ToolExecution
from juli_backend.models.run_changes import RunWriteValue
from juli_backend.services.agent.runner.write_capture import FieldWrite
from juli_backend.services.product_history import store
from juli_backend.services.product_history.normalize import normalize_detail
from juli_backend.services.run_changes.recorder import SqlWriteValueRecorder
from tests.support.builders import make_product, make_tenant
from tests.support.builders import make_workflow_run as _make_workflow_run
from tests.unit.test_change_attribution import T0, _card, _raw


async def _setup(session, *, status="completed", card_status=None):
    _, shop = await make_tenant(session)
    product = await make_product(session, shop)
    card = None
    if card_status is not None:
        card = await _card(session, shop, product)
        card.status = card_status
        if card_status == "approved":
            # Duyệt stamps the approval time (services/agent/approval.py); the open-card rule
            # runs from it (D524 item 2)
            card.approved_at = datetime.now(UTC).replace(tzinfo=None)
    run = await _make_workflow_run(
        session,
        shop,
        product=product,
        status=status,
        subject_ref="own-write",
        action_card_id=None if card is None else card.id,
    )
    return shop, product, run, card


async def _sent(session, shop, run, product, **payload):
    """The ledger row of the write the run is sending (what the runner stores before the call)."""
    session.add(
        ToolExecution(
            shop_id=shop.id,
            approval_id="appr-own-write",
            tool_name="update_product_listing",
            payload_json=json.dumps({"product_id": product.tiktok_product_id, **payload}),
            status="running",
            workflow_run_id=run.id,
        )
    )
    await session.flush()


async def _juli_writes(session, shop, product, run, writes):
    def record(sync_session):
        SqlWriteValueRecorder(sync_session, shop_id=shop.id, workflow_run_id=run.id).record(
            tool_name="update_product_listing",
            tool_call_id="call-1",
            tiktok_product_id=product.tiktok_product_id,
            writes=writes,
        )

    await session.run_sync(record)
    row = (await session.execute(select(RunWriteValue))).scalars().first()
    return row.recorded_at if row is not None else None


async def _read(session, shop, product, previous, at, *, update_at=None, **fields):
    raw = _raw(id=product.tiktok_product_id, **fields)
    raw["update_time"] = calendar.timegm(update_at.timetuple()) if update_at else None
    return await store.record_read(
        session,
        shop_id=shop.id,
        new=normalize_detail(raw),
        previous=previous,
        source="reconcile",
        now=at,
    )


async def _baseline(session, shop, product, **fields):
    return await _read(session, shop, product, None, T0, **fields)


@pytest.mark.asyncio
async def test_control_read_back_equal_to_the_write_is_juli(session):
    shop, product, run, _ = await _setup(session)
    base = await _baseline(session, shop, product, title="Cũ")
    rec = await _juli_writes(
        session, shop, product, run, [FieldWrite("title", "Cũ", "Mới", "read_back")]
    )
    out = await _read(
        session, shop, product, base.snapshot, rec + timedelta(minutes=5), title="Mới"
    )
    [row] = out.changes
    assert (row.juli_write, row.attribution) == (True, "juli")


@pytest.mark.asyncio
async def test_suspect_hash_intended_description_read_back_wrapped_in_html(session):
    """The review case: Juli's after is the value it SENT; TikTok later shows it as HTML."""
    shop, product, run, _ = await _setup(session)
    base = await _baseline(session, shop, product, description="<p>cũ</p>")
    rec = await _juli_writes(
        session, shop, product, run, [FieldWrite("description", "cũ", "mới", "intended")]
    )
    out = await _read(
        session, shop, product, base.snapshot, rec + timedelta(minutes=5), description="<p>mới</p>"
    )
    [row] = out.changes
    assert row.attribution == "juli", row.field_attribution


@pytest.mark.asyncio
async def test_suspect_window_read_before_the_write_row_was_recorded(session):
    """A webhook read lands between the vendor write and the recorder's INSERT."""
    shop, product, run, card = await _setup(session, status="running", card_status="approved")
    base = await _baseline(session, shop, product, title="Cũ")
    await _sent(session, shop, run, product, title="Mới")
    rec = await _juli_writes(
        session, shop, product, run, [FieldWrite("title", "Cũ", "Mới", "read_back")]
    )
    out = await _read(
        session, shop, product, base.snapshot, rec - timedelta(seconds=20), title="Mới"
    )
    [row] = out.changes
    assert row.attribution == "juli", row.field_attribution
    assert row.details["card_id"] == str(card.id)


@pytest.mark.asyncio
async def test_suspect_window_update_time_after_a_long_review(session):
    shop, product, run, card = await _setup(session, card_status="approved")
    base = await _baseline(session, shop, product, title="Cũ")
    rec = await _juli_writes(
        session, shop, product, run, [FieldWrite("title", "Cũ", "Mới", "intended")]
    )
    seen = rec + timedelta(hours=80)
    out = await _read(session, shop, product, base.snapshot, seen, update_at=seen, title="Mới")
    [row] = out.changes
    assert row.attribution == "juli", row.field_attribution
    assert row.details["card_id"] == str(card.id)


@pytest.mark.asyncio
async def test_suspect_missing_row_is_a_seller_change_by_design(session):
    shop, product, run, _ = await _setup(session)
    base = await _baseline(session, shop, product, title="Cũ")
    out = await _read(session, shop, product, base.snapshot, T0 + timedelta(minutes=5), title="Mới")
    [row] = out.changes
    assert row.attribution == "seller_change"


@pytest.mark.asyncio
async def test_a_seller_edit_during_an_open_run_with_another_value_stays_a_seller_change(session):
    shop, product, run, _ = await _setup(session, status="running", card_status="approved")
    base = await _baseline(session, shop, product, title="Cũ")
    await _sent(session, shop, run, product, title="Mới")
    out = await _read(
        session, shop, product, base.snapshot, T0 + timedelta(minutes=5), title="Khác"
    )
    [row] = out.changes
    assert row.attribution == "seller_change"


@pytest.mark.asyncio
async def test_after_the_card_closes_the_lookback_applies_again(session):
    shop, product, run, card = await _setup(session, card_status="approved")
    card.metadata_json = json.dumps({"lifecycle": {"closed_at": "2026-12-01T00:00:00"}})
    base = await _baseline(session, shop, product, title="Cũ")
    rec = await _juli_writes(
        session, shop, product, run, [FieldWrite("title", "Cũ", "Mới", "intended")]
    )
    seen = rec + timedelta(hours=80)
    out = await _read(session, shop, product, base.snapshot, seen, update_at=seen, title="Mới")
    [row] = out.changes
    assert row.attribution == "seller_change"


async def _created(session, shop, run, tool, **outcome):
    """The ledger row a succeeded creation leaves (outcome keys as prod holds them)."""
    session.add(
        ToolExecution(
            shop_id=shop.id,
            approval_id="appr-created",
            tool_name=tool,
            payload_json="{}",
            outcome_json=json.dumps({"ok": True, **outcome}),
            status="succeeded",
            workflow_run_id=run.id,
        )
    )
    await session.flush()


@pytest.mark.asyncio
async def test_a_product_juli_created_is_juli_with_the_card_not_a_seller_creation(session):
    """The 2026-12-08 sandbox cards: create_product came back as a ``creation`` seller_change."""
    shop, product, run, card = await _setup(session, card_status="approved")
    await _created(session, shop, run, "create_product", tiktok_product_id="tt-made-1")
    out = await _read(session, shop, _Pid("tt-made-1"), None, T0)
    [row] = out.changes
    assert (row.kind, row.attribution, row.juli_write) == ("creation", "juli", True)
    assert row.details["card_id"] == str(card.id)
    other = await _read(session, shop, _Pid("tt-seller-2"), None, T0)
    assert other.changes[0].attribution == "seller_change"


class _Pid:
    def __init__(self, tiktok_product_id):
        self.tiktok_product_id = tiktok_product_id


@pytest.mark.asyncio
async def test_a_discount_juli_created_is_juli_in_every_webhook_row(session):
    shop, product, run, card = await _setup(session, card_status="approved")
    await _created(session, shop, run, "create_product_discount", activity_id="act-1")
    for change_type, activity in (("start", "act-1"), ("update", "act-1"), ("start", "act-9")):
        row = await store.record_change(
            session,
            shop_id=shop.id,
            tiktok_product_id=product.tiktok_product_id,
            kind="promotion",
            fields=[change_type, "direct_discount"],
            occurred_at=T0,
            detected_at=T0,
            source="webhook_63",
            juli_write=False,
            details={"activity_id": activity},
            dedup_key=f"promo:{activity}:{change_type}",
        )
        assert row is not None
        if activity == "act-1":
            assert (row.attribution, row.juli_write) == ("juli", True)
            assert row.details["card_id"] == str(card.id)
        else:
            assert (row.attribution, row.juli_write) == ("seller_change", False)
