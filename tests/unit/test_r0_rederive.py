"""R0.B4 (batch 1215): the re-derive job fills historical ``item_performance`` clicks /
impressions / add-to-cart from the alias names kept in ``extra``. Synthetic rows only."""

from __future__ import annotations

import uuid
from datetime import date, datetime, timedelta
from decimal import Decimal
from typing import Any

from sqlalchemy import select

from juli_backend.models.ingest import PlatformDailyMetric
from juli_backend.workers.tasks import ingest_rederive
from tests.support.builders import make_tenant

DAY = date(2026, 11, 20)
CAPTURED = datetime(2026, 11, 22, 1, 0)


def _row(shop_id, day: date, *, extra: dict[str, Any], item_id: str = "1001", **kpis: Any):
    return PlatformDailyMetric(
        id=uuid.uuid4(),
        shop_id=shop_id,
        platform="shopee",
        dataset="item_performance",
        day=day,
        item_id=item_id,
        stream="total",
        segment="all",
        order_type="confirmed",
        source="extension",
        source_rank=3,
        source_version="0.3.42",
        confidence="high",
        captured_at=CAPTURED,
        updated_at=CAPTURED,
        extra=extra,
        **kpis,
    )


async def _rows(session, shop_id) -> list[PlatformDailyMetric]:
    stmt = (
        select(PlatformDailyMetric)
        .where(PlatformDailyMetric.shop_id == shop_id)
        .order_by(PlatformDailyMetric.day, PlatformDailyMetric.item_id)
        .execution_options(populate_existing=True)
    )
    return list((await session.execute(stmt)).scalars())


async def test_rederive_fills_from_extra(session):
    _user, shop = await make_tenant(session, platform="shopee", tiktok_shop_id=None)
    aliases = {"product_card_clicks": 40, "product_card_impressions": 900, "add_to_cart_buyers": 3}
    session.add_all(
        [
            _row(shop.id, DAY, extra=aliases),
            # a stored canonical value is never replaced
            _row(shop.id, DAY, item_id="1002", extra=aliases, clicks=Decimal(7)),
            # no alias: stays NULL (no data is not 0)
            _row(shop.id, DAY, item_id="1003", extra={"uv": 5}),
        ]
    )
    await session.flush()
    done = await ingest_rederive.rederive_shop(session, shop.id)
    assert done.filled == 2 and done.first_day == DAY == done.last_day
    first, second, third = await _rows(session, shop.id)
    assert (first.clicks, first.impressions, first.add_to_cart) == (
        Decimal(40),
        Decimal(900),
        Decimal(3),
    )
    assert second.clicks == Decimal(7) and second.impressions == Decimal(900)
    assert third.clicks is None and third.impressions is None and third.add_to_cart is None
    # the alias keys stay in extra (nothing else is rewritten)
    assert first.extra["product_card_clicks"] == 40


async def test_rederive_idempotent(session):
    _user, shop = await make_tenant(session, platform="shopee", tiktok_shop_id=None)
    session.add(_row(shop.id, DAY, extra={"product_card_clicks": 4}))
    await session.flush()
    assert (await ingest_rederive.rederive_shop(session, shop.id)).filled == 1
    again = await ingest_rederive.rederive_shop(session, shop.id)
    assert again.filled == 0 and again.first_day is None
    (row,) = await _rows(session, shop.id)
    assert row.clicks == Decimal(4)


async def test_rederive_batches_per_shop(session):
    _user, shop = await make_tenant(session, platform="shopee", tiktok_shop_id=None)
    _other_user, other = await make_tenant(session, platform="shopee", tiktok_shop_id=None)
    session.add_all(
        [
            _row(shop.id, DAY + timedelta(days=n), extra={"product_card_clicks": n + 1})
            for n in range(7)
        ]
    )
    session.add(_row(other.id, DAY, extra={"product_card_clicks": 99}))
    await session.flush()
    done = await ingest_rederive.rederive_shop(session, shop.id, batch=3)
    assert done.filled == 7
    assert (done.first_day, done.last_day) == (DAY, DAY + timedelta(days=6))
    assert [r.clicks for r in await _rows(session, shop.id)] == [Decimal(n + 1) for n in range(7)]
    # the other shop is not touched by this shop's run
    (untouched,) = await _rows(session, other.id)
    assert untouched.clicks is None


async def test_rederive_with_nothing_to_fill_is_a_no_op(session):
    _user, shop = await make_tenant(session, platform="shopee", tiktok_shop_id=None)
    done = await ingest_rederive.rederive_shop(session, shop.id)
    assert done.filled == 0


def test_rederive_task_is_registered_and_retired_from_the_beat():
    """ETL-R2 (D482): every Connector is >= 0.3.43 and nothing is left to fill, so the hourly
    beat retired; the task stays registered for a manual run."""
    from juli_backend.workers.celery_app import celery_app

    assert ingest_rederive.INGEST_REDERIVE_TASK in celery_app.tasks
    scheduled = {entry["task"] for entry in celery_app.conf.beat_schedule.values()}
    assert ingest_rederive.INGEST_REDERIVE_TASK not in scheduled
