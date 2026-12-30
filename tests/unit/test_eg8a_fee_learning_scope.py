"""EG-8a (batch-1228-egress, app-chain): one unit of a shop's rebuild work learns the shop's fees
once (``loaders.fee_learning_scope``); a changed settlement or order line is seen by the next
scope, and nothing is kept outside a scope."""

from __future__ import annotations

import uuid
from datetime import date, timedelta
from decimal import Decimal

from sqlalchemy import select, update

from juli_backend.models.shopee_profit import ShopeeOrderIncome, ShopeeOrderLine
from juli_backend.services.shopee_analytics import loaders
from tests.support.shopee_analytics import _line, seed_shopee_shop

FIRST = date(2026, 11, 1)
ORDERS = 12  # above fee_table.FEE_ITEM_MIN_ORDERS, so the item gets its own rate
SKU = "EG8A"


async def _settled_orders(session, shop_id: uuid.UUID) -> None:
    """12 single-item orders of one item, each settled: phí cố định 15k on a 100k fee base
    (rate 0.15) and phí dịch vụ 5k on a 100k price (service rate 0.05)."""
    for i in range(ORDERS):
        day = FIRST + timedelta(days=i)
        line = _line(shop_id, 900 + i, day, SKU, deal=100_000, fees=None)
        session.add(line)
        session.add(
            ShopeeOrderIncome(
                shop_id=shop_id,
                platform="shopee",
                order_ref=line.order_ref,
                ordered_on=day,
                paid_on=day + timedelta(days=3),
                product_price=Decimal(100_000),
                fee_fixed=Decimal(15_000),
                fee_service=Decimal(5_000),
                source="file",
                source_rank=1,
                source_version="test",
            )
        )
    await session.flush()


async def _shop(session) -> uuid.UUID:
    seeded = await seed_shopee_shop(session, rules=True)
    await _settled_orders(session, seeded.shop_id)
    return seeded.shop_id


def _count_learning(monkeypatch) -> list[uuid.UUID]:
    calls: list[uuid.UUID] = []
    real = loaders._learn_fees

    async def spy(session, shop_id):
        calls.append(shop_id)
        return await real(session, shop_id)

    monkeypatch.setattr(loaders, "_learn_fees", spy)
    return calls


async def test_a_scope_learns_each_shop_once(session, monkeypatch):
    shop_id = await _shop(session)
    calls = _count_learning(monkeypatch)
    with loaders.fee_learning_scope():
        first = await loaders.fee_learning(session, shop_id)
        again = await loaders.fee_learning(session, shop_id)
        stamp = await loaders.fee_stamp(session, shop_id)
        other = await loaders.fee_learning(session, uuid.uuid4())
    assert calls.count(shop_id) == 1 and len(calls) == 2
    assert again is first and stamp == first.stamp
    assert first.item_rates and other.item_rates == {}


async def test_nothing_is_kept_outside_a_scope(session, monkeypatch):
    shop_id = await _shop(session)
    calls = _count_learning(monkeypatch)
    await loaders.fee_learning(session, shop_id)
    await loaders.fee_learning(session, shop_id)
    with loaders.fee_learning_scope():
        await loaders.fee_learning(session, shop_id)
    await loaders.fee_learning(session, shop_id)
    assert len(calls) == 4


async def test_a_changed_settlement_is_seen_by_the_next_scope(session):
    shop_id = await _shop(session)
    with loaders.fee_learning_scope():
        before = await loaders.fee_stamp(session, shop_id)
        await session.execute(
            update(ShopeeOrderIncome)
            .where(ShopeeOrderIncome.shop_id == shop_id, ShopeeOrderIncome.fee_fixed.is_not(None))
            .values(fee_fixed=Decimal(25_000), fee_service=Decimal(9_000))
        )
        await session.flush()
        assert await loaders.fee_stamp(session, shop_id) == before  # the scope's one learning
    with loaders.fee_learning_scope():
        after = await loaders.fee_stamp(session, shop_id)
    assert after != before
    assert after == await loaders.fee_stamp(session, shop_id)  # outside: read fresh, same data


async def test_a_changed_order_line_is_seen_by_the_next_scope(session):
    shop_id = await _shop(session)
    item = (
        (
            await session.execute(
                select(ShopeeOrderLine.item_id).where(
                    ShopeeOrderLine.shop_id == shop_id, ShopeeOrderLine.sku == SKU
                )
            )
        )
        .scalars()
        .first()
    )
    with loaders.fee_learning_scope():
        before = await loaders.fee_learning(session, shop_id)
        await session.execute(
            update(ShopeeOrderLine)
            .where(ShopeeOrderLine.shop_id == shop_id, ShopeeOrderLine.sku == SKU)
            .values(deal_price=Decimal(50_000))  # the fee base halves: the item's rate doubles
        )
        await session.flush()
        assert await loaders.fee_learning(session, shop_id) is before
    with loaders.fee_learning_scope():
        after = await loaders.fee_learning(session, shop_id)
    assert before.item_rates[item] == Decimal("0.150")
    assert after.item_rates[item] == Decimal("0.300")
    assert after.stamp != before.stamp
