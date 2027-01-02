"""D98 (owner 2026-11-25) under the two-ratio gate (D747): whenever the gate withholds the shop's
profit, every profit level of the KPI block (gộp, đóng góp, ròng), their margins and ROI are "—",
never a figure the ladder recomputes. Synthetic shop (``long_window_shop``): day 10 holds a large
order still in transit, so its known-cost share is below 70 %."""

from __future__ import annotations

import pytest

from juli_backend.services.shopee_analytics import channel_split
from tests.support import long_window_shop as lw

pytestmark = pytest.mark.timeout(240)


async def _kpis(session, shop_id, day):
    body = await channel_split.channel_split(session, shop_id, period="custom", start=day, end=day)
    return body["kpis"]


async def test_a_withheld_window_shows_every_profit_level_as_a_dash(session):
    shop = await lw.seed_long_window_shop(session)
    withheld = await _kpis(session, shop.shop_id, lw.DAYS[lw.UNKNOWN_COST_DAYS[0]])
    assert {k: withheld[k] for k in channel_split.WITHHELD_KPIS} == dict.fromkeys(
        channel_split.WITHHELD_KPIS
    )
    assert withheld["gmv"] > 0  # the window has sales: only the profit levels are withheld


async def test_a_shown_window_keeps_its_ladder(session):
    shop = await lw.seed_long_window_shop(session)
    shown = await _kpis(session, shop.shop_id, lw.DAYS[lw.UNKNOWN_COST_DAYS[0] + 1])
    # the ladder rungs, each after more costs (D44): gộp > đóng góp (fees) > ròng (ads 20,000/day)
    assert shown["gross_profit"] > shown["contribution"] > shown["profit"]
