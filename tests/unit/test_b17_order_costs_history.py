"""ETL-B17 A9 (Q176 a): settlement transactions are read for every order the history walk
stored, not only the last 60 days; a refusal for an old order ends that order's read without
failing the poll.

Producer-side: the poll's own ``sync_order_costs`` reads a fake TikTok and the real store
writer (``replace_finance_rows``) lands ``order_finance_transactions`` rows.
"""

from __future__ import annotations

import pytest
from sqlalchemy import select

from juli_backend.integrations.tiktok import TikTokAPIError
from juli_backend.models.order_costs import OrderCostFetch, OrderFinanceTransaction
from juli_backend.services import order_costs
from tests.unit.test_order_costs import (
    NAIVE_NOW,
    FakeOrderCosts,
    _count,
    _order,
    _resources,
    _shop,
    _sync,
)

pytestmark = pytest.mark.asyncio


async def test_an_order_older_than_sixty_days_gets_its_settlement_rows(session):
    shop = await _shop(session, "b17fin")
    await _order(session, shop, "900200", status="DELIVERED", days_ago=200)
    await _order(session, shop, "900400", status="COMPLETED", days_ago=400)

    finance = await order_costs.orders_needing_finance(session, shop.id, now=NAIVE_NOW, limit=10)
    assert [r.tiktok_order_id for r in finance] == ["900200", "900400"]

    resources = _resources()
    result = await _sync(session, shop, resources, price_limit=0)

    assert sorted(resources.order_costs.finance_calls) == ["900200", "900400"]
    assert result.finance.fetched == 2
    rows = (
        await session.execute(
            select(OrderFinanceTransaction.tiktok_order_id).where(
                OrderFinanceTransaction.shop_id == shop.id
            )
        )
    ).scalars()
    assert set(rows) == {"900200", "900400"}


async def test_the_price_detail_keeps_its_sixty_day_window(session):
    shop = await _shop(session, "b17price")
    await _order(session, shop, "900061", status="DELIVERED", days_ago=61)
    price = await order_costs.orders_needing_price(session, shop.id, now=NAIVE_NOW, limit=10)
    assert price == []


async def test_a_refused_old_order_ends_its_read_and_never_fails_the_poll(session):
    shop = await _shop(session, "b17ref")
    await _order(session, shop, "900300", status="DELIVERED", days_ago=300)
    await _order(session, shop, "900010", status="DELIVERED", days_ago=10)

    def finance(order_id):
        if order_id == "900300":
            raise TikTokAPIError(36009004, "the order is out of the supported range")
        return order_costs_finance_fixture()

    resources = _resources(FakeOrderCosts(finance=finance))
    result = await _sync(session, shop, resources, price_limit=0)  # never raises

    assert result.finance.errors == 1 and result.finance.fetched == 1
    fetch = (
        await session.execute(
            select(OrderCostFetch).where(OrderCostFetch.tiktok_order_id == "900300")
        )
    ).scalar_one()
    await session.refresh(fetch)
    assert fetch.finance_attempts == 1
    assert fetch.last_error == "finance: TikTokAPIError code=36009004"
    # The recent order's settlement landed in the same cycle.
    assert await _count(session, OrderFinanceTransaction, shop.id) >= 1
    # The refused order is not asked again in the same day (FINANCE_RECHECK), and after
    # MAX_ATTEMPTS refusals it is left alone (the work list's attempts filter).
    again = await _sync(session, shop, resources, price_limit=0)
    assert again.finance.candidates == 0
    fetch.finance_attempts = order_costs.MAX_ATTEMPTS
    fetch.finance_fetched_at = None
    await session.commit()
    later = await order_costs.orders_needing_finance(
        session, shop.id, now=NAIVE_NOW + order_costs.FINANCE_RECHECK, limit=10
    )
    assert "900300" not in [r.tiktok_order_id for r in later]


def order_costs_finance_fixture():
    from tests.unit.test_order_costs import FINANCE

    return FINANCE
