"""R3 gold window guards (verifier findings 1 and 7).

1. A "soft" view (a comparison window, the builder, the analytics agent) whose window has a data day
   without its stored row reads GMV and đơn from the order lines; its profit and ladder must then
   come from the lines too, never from the sum of the fewer stored days (``gold_window`` None).
2. The materializer loads each day's view with the "raw" policy: the view that WRITES a stored day
   never reads the stored days (no circularity). Synthetic shop.
"""

from __future__ import annotations

import pytest
from sqlalchemy import delete, select

from juli_backend.core.windows import Window
from juli_backend.models.shopee_metrics import ShopeeShopMetricsDaily as Day
from juli_backend.services.shopee_analytics import loaders, materialize, service, shared
from juli_backend.services.shopee_analytics.gold_window import gold_window
from juli_backend.services.shopee_analytics.stored import ORDER_TYPE
from juli_backend.services.shopee_profit.shop_profit import known_cost_profit
from tests.support.shopee_analytics import CUR_END, CUR_START, seed_shopee_shop

pytestmark = [pytest.mark.usefixtures("ungated_profit"), pytest.mark.timeout(180)]


async def test_a_soft_view_missing_a_stored_day_keeps_profit_on_the_lines(session):
    seeded = await seed_shopee_shop(session, rules=True)
    sid = seeded.shop_id
    day = (
        (
            await session.execute(
                select(Day.day).where(
                    Day.shop_id == sid,
                    Day.order_type == ORDER_TYPE,
                    Day.orders > 0,
                    Day.day >= CUR_START,
                    Day.day <= CUR_END,
                )
            )
        )
        .scalars()
        .first()
    )
    await session.execute(delete(Day).where(Day.shop_id == sid, Day.day == day))
    await session.flush()
    ctx = await loaders.load_context(session, sid)
    view = await service.load_view(session, sid, ctx, Window(CUR_START, CUR_END), rows="soft")
    assert view.rows_missing  # the window's GMV / đơn come from the order lines
    assert gold_window(view) is None
    line = known_cost_profit(view.profit, view.pairs, view.metrics.gmv)
    assert shared.shop_profit_raw(view).profit == line.profit


async def test_the_materializer_builds_each_day_from_a_raw_view(session, monkeypatch):
    seeded = await seed_shopee_shop(session, rules=True)
    seen: list[str] = []
    real = service.load_view

    async def spy(*args, **kwargs):
        view = await real(*args, **kwargs)
        seen.append(view.data.rows_policy)
        return view

    monkeypatch.setattr(service, "load_view", spy)
    assert await materialize.rebuild_days(session, seeded.shop_id, [CUR_END]) == 1
    assert seen and set(seen) == {"raw"}
