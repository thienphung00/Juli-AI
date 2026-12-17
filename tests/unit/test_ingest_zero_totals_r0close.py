"""R0-shopE-profit-gap-0344 (A10): a settled shop totals day stored as 0 orders / 0 GMV while the
day holds paid (not cancelled) order lines was posted as 0, not read: it stays a hole on the
Connector's list until two settled reads both say 0 (then it is a real 0 day for Shopee, D416's
bound). A 0/0 day with no order line, or only cancelled lines, is a real empty day.
Synthetic shop, no client data."""

from __future__ import annotations

import uuid
from datetime import datetime, timedelta
from decimal import Decimal

from juli_backend.models.ingest import PlatformDailyMetric
from juli_backend.services.ingest import read_days
from tests.unit import test_connector_b8_t2_settle_a7 as _settle
from tests.unit.test_connector_b8_t2_settle_a7 import DAY, TODAY, _raw
from tests.unit.test_connector_read_days import _order_line
from tests.unit.test_shopee_file_datasets import _shop

#: the module's own fixture, re-exported under its name so pytest collects it here
gate = _settle.gate

SETTLED = datetime(2026, 11, 19, 23, 40)  # D+2 06:40 VN: the day has settled
LATER = datetime(2026, 11, 20, 23, 40)


def _totals(shop_id, captured: datetime, orders: int, gmv: int) -> PlatformDailyMetric:
    return PlatformDailyMetric(
        id=uuid.uuid4(),
        shop_id=shop_id,
        platform="shopee",
        dataset="shop_overview",
        day=DAY,
        stream="total",
        segment="all",
        order_type="placed",
        orders=Decimal(orders),
        gmv=Decimal(gmv),
        source="extension",
        source_rank=3,
        source_version="0.3.44",
        confidence="high",
        captured_at=captured,
        updated_at=captured,
    )


async def _covered(session, shop_id) -> set:
    covered = await read_days.covered_days(
        session, shop_id, "shopee", TODAY + timedelta(days=1), settle=True
    )
    return covered.get("shop_overview", set())


def _placed():
    return datetime.combine(DAY, datetime.min.time()) + timedelta(hours=10)


async def test_a_settled_zero_total_with_paid_order_lines_is_read_again(session):
    shop = await _shop(session)
    session.add(_raw(shop.id, "shop_overview", SETTLED))
    session.add(_totals(shop.id, SETTLED, 0, 0))
    session.add(_order_line(shop.id, "o-1", _placed()))
    await session.commit()
    assert DAY not in await _covered(session, shop.id)


async def test_two_settled_zero_reads_end_the_re_read(session):
    shop = await _shop(session)
    session.add(_raw(shop.id, "shop_overview", SETTLED))
    session.add(_raw(shop.id, "shop_overview", LATER))
    session.add(_totals(shop.id, LATER, 0, 0))
    session.add(_order_line(shop.id, "o-1", _placed()))
    await session.commit()
    assert DAY in await _covered(session, shop.id)


async def test_a_zero_day_without_paid_lines_stays_read(session):
    shop = await _shop(session)
    session.add(_raw(shop.id, "shop_overview", SETTLED))
    session.add(_totals(shop.id, SETTLED, 0, 0))
    session.add(_order_line(shop.id, "o-1", _placed(), status="cancelled"))
    await session.commit()
    assert DAY in await _covered(session, shop.id)


async def test_a_day_with_figures_stays_read(session):
    shop = await _shop(session)
    session.add(_raw(shop.id, "shop_overview", SETTLED))
    session.add(_totals(shop.id, SETTLED, 1, 100000))
    session.add(_order_line(shop.id, "o-1", _placed()))
    await session.commit()
    assert DAY in await _covered(session, shop.id)
