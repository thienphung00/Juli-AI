"""D524 items 2 and 3, producer-side: the real recorder, then the real ``store.record_read``.

Item 2: an approved card that is not closed expires 14 days after approval; a change after that
is never attributed to Juli by the open-card rule (the 72 h look-back applies again).

Item 3: the first read after Juli's write that matches the value Juli sent as plain text (TikTok
re-wrapping it in HTML, Q163) is Juli's, and its raw value becomes the reference. A later read is
Juli's only when its raw value equals that read-back: a seller edit of wording OR formatting
(HTML tags, whitespace, a line break) is a seller change.
"""

from __future__ import annotations

from datetime import datetime, timedelta

import pytest
from sqlalchemy import select

from juli_backend.models.run_changes import RunWriteValue
from juli_backend.services.agent.runner.write_capture import FieldWrite
from juli_backend.services.product_history import store
from tests.unit.test_own_write_attribution_producer import _baseline, _juli_writes, _read, _setup

# -- item 2: the open-card rule expires 14 days after approval ----------------------------------


@pytest.mark.asyncio
@pytest.mark.parametrize(("days", "label"), [(13, "juli"), (15, "seller_change")])
async def test_open_card_rule_holds_only_14_days_after_approval(session, days, label):
    shop, product, run, card = await _setup(session, card_status="approved")
    base = await _baseline(session, shop, product, title="Cũ")
    rec = await _juli_writes(
        session, shop, product, run, [FieldWrite("title", "Cũ", "Mới", "intended")]
    )
    card.approved_at = rec
    await session.flush()
    seen = rec + timedelta(days=days)
    out = await _read(session, shop, product, base.snapshot, seen, update_at=seen, title="Mới")
    [row] = out.changes
    assert row.attribution == label, row.field_attribution
    assert row.juli_write is (label == "juli")


@pytest.mark.asyncio
async def test_an_approved_card_without_an_approval_time_gets_no_open_card_rule(session):
    shop, product, run, card = await _setup(session, card_status="approved")
    card.approved_at = None
    base = await _baseline(session, shop, product, title="Cũ")
    rec = await _juli_writes(
        session, shop, product, run, [FieldWrite("title", "Cũ", "Mới", "intended")]
    )
    seen = rec + timedelta(hours=80)
    out = await _read(session, shop, product, base.snapshot, seen, update_at=seen, title="Mới")
    [row] = out.changes
    assert row.attribution == "seller_change"


@pytest.mark.asyncio
async def test_a_write_inside_the_lookback_is_juli_even_after_the_card_expired(session):
    """The 14 days bound only the open-card exemption, not the 72 h look-back of a fresh write."""
    shop, product, run, card = await _setup(session, card_status="approved")
    base = await _baseline(session, shop, product, title="Cũ")
    rec = await _juli_writes(
        session, shop, product, run, [FieldWrite("title", "Cũ", "Mới", "intended")]
    )
    card.approved_at = rec - timedelta(days=20)
    await session.flush()
    seen = rec + timedelta(hours=2)
    out = await _read(session, shop, product, base.snapshot, seen, update_at=seen, title="Mới")
    [row] = out.changes
    assert row.attribution == "juli"


# -- item 3: compare against the read-back of Juli's write --------------------------------------


async def _written(session, *, sent, before="<p>cũ</p>"):
    shop, product, run, _ = await _setup(session)
    base = await _baseline(session, shop, product, description=before)
    rec = await _juli_writes(
        session, shop, product, run, [FieldWrite("description", "cũ", sent, "intended")]
    )
    return shop, product, base.snapshot, rec


async def _seq(session, shop, product, previous, rec, values):
    """Read ``values`` one after the other (5 minutes apart); the description label of each."""
    labels = []
    for step, value in enumerate(values, start=1):
        out = await _read(
            session, shop, product, previous, rec + timedelta(minutes=5 * step), description=value
        )
        [row] = out.changes
        labels.append(row.field_attribution["description"])
        previous = out.snapshot
    return labels


@pytest.mark.asyncio
async def test_tiktok_rewrapping_the_exact_text_juli_sent_is_juli(session):
    """Q163 must not come back: Juli sends two lines, TikTok returns them as two <p>."""
    shop, product, prev, rec = await _written(session, sent="dòng một\ndòng hai")
    labels = await _seq(session, shop, product, prev, rec, ["<p>dòng một</p><p>dòng hai</p>"])
    assert labels == ["juli"]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "edited",
    [
        "<p><b>mới</b></p>",  # a tag added
        "<p>mới<br></p>",  # a line break
        "<p>mới  </p>",  # whitespace
        "<div>mới</div>",  # a tag changed
    ],
)
async def test_a_formatting_only_seller_edit_after_the_read_back_is_a_seller_change(
    session, edited
):
    shop, product, prev, rec = await _written(session, sent="mới")
    labels = await _seq(session, shop, product, prev, rec, ["<p>mới</p>", edited])
    assert labels == ["juli", "seller_change"]


@pytest.mark.asyncio
async def test_a_formatting_edit_of_a_read_back_equal_to_what_juli_sent_is_a_seller_change(
    session,
):
    """TikTok kept Juli's text as sent; the seller then wraps it in a tag."""
    shop, product, prev, rec = await _written(session, sent="mới")
    labels = await _seq(session, shop, product, prev, rec, ["mới", "<p>mới</p>"])
    assert labels == ["juli", "seller_change"]


@pytest.mark.asyncio
async def test_a_seller_wording_edit_after_the_read_back_is_a_seller_change(session):
    shop, product, prev, rec = await _written(session, sent="mới")
    labels = await _seq(session, shop, product, prev, rec, ["<p>mới</p>", "<p>mới hơn</p>"])
    assert labels == ["juli", "seller_change"]


@pytest.mark.asyncio
@pytest.mark.parametrize("written_at", [None, datetime(2026, 12, 26, 16, 56, 30)])
async def test_a_later_read_identical_to_the_read_back_is_juli(session, written_at):
    """``written_at`` pins the write 3.5 minutes before midnight UTC+7, where the +5 minute read
    falls on the next shop day; ``None`` keeps the database clock."""
    shop, product, prev, rec = await _written(session, sent="mới")
    if written_at is not None:
        row = (await session.execute(select(RunWriteValue))).scalars().one()
        row.recorded_at = rec = written_at
        await session.flush()
    labels = await _seq(session, shop, product, prev, rec, ["<p>mới</p>", "<p>khác</p>"])
    # two days later: always a later shop day than the first reads (a state already stored that
    # day is not stored twice, whatever the time of the write), and inside the 72 h look-back
    prev = (await store.latest_snapshots(session, shop.id, [product.tiktok_product_id]))[
        product.tiktok_product_id
    ]
    out = await _read(
        session, shop, product, prev, rec + timedelta(days=2), description="<p>mới</p>"
    )
    [row] = out.changes
    assert [*labels, row.field_attribution["description"]] == ["juli", "seller_change", "juli"]
