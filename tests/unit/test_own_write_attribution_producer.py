"""Producer-side: a Juli write recorded by the real recorder, then read back through the real
``store.record_read`` -> ``record_change`` path (B10-tiktok-own-write-as-seller-change).

Three suspects for "a Juli write stored as a seller change", one case each. The write rows
come from ``SqlWriteValueRecorder`` and ``record_listing_write_values``, never hand-built.
SQLite schema (the Postgres on this machine is unreachable from the sandbox); the Postgres
claim is in ``tests/integration/test_change_attribution_db.py``.
"""

from __future__ import annotations

import calendar
from datetime import timedelta

import pytest
from sqlalchemy import select

from juli_backend.models.run_changes import RunWriteValue
from juli_backend.services.agent.runner.write_capture import FieldWrite
from juli_backend.services.product_history import store
from juli_backend.services.product_history.normalize import normalize_detail
from juli_backend.services.run_changes.recorder import SqlWriteValueRecorder
from tests.support.builders import make_product, make_tenant
from tests.support.builders import make_workflow_run as _make_workflow_run
from tests.unit.test_change_attribution import T0, _raw


async def _setup(session):
    _, shop = await make_tenant(session)
    product = await make_product(session, shop)
    run = await _make_workflow_run(
        session, shop, product=product, status="completed", subject_ref="own-write"
    )
    return shop, product, run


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
    shop, product, run = await _setup(session)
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
    shop, product, run = await _setup(session)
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
    shop, product, run = await _setup(session)
    base = await _baseline(session, shop, product, title="Cũ")
    rec = await _juli_writes(
        session, shop, product, run, [FieldWrite("title", "Cũ", "Mới", "read_back")]
    )
    out = await _read(
        session, shop, product, base.snapshot, rec - timedelta(seconds=20), title="Mới"
    )
    [row] = out.changes
    assert row.attribution == "juli", row.field_attribution


@pytest.mark.asyncio
async def test_suspect_window_update_time_after_a_long_review(session):
    shop, product, run = await _setup(session)
    base = await _baseline(session, shop, product, title="Cũ")
    rec = await _juli_writes(
        session, shop, product, run, [FieldWrite("title", "Cũ", "Mới", "intended")]
    )
    seen = rec + timedelta(hours=80)
    out = await _read(session, shop, product, base.snapshot, seen, update_at=seen, title="Mới")
    [row] = out.changes
    assert row.attribution == "juli", row.field_attribution


@pytest.mark.asyncio
async def test_suspect_missing_row_is_a_seller_change_by_design(session):
    shop, product, run = await _setup(session)
    base = await _baseline(session, shop, product, title="Cũ")
    out = await _read(session, shop, product, base.snapshot, T0 + timedelta(minutes=5), title="Mới")
    [row] = out.changes
    assert row.attribution == "seller_change"
