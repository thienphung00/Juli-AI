"""D98 (owner 2026-11-25) under the two-ratio gate (D747): whenever the gate withholds the shop's
profit, every profit level of the KPI block (gộp, đóng góp, ròng), their margins and ROI are "—",
never a figure the ladder recomputes. Synthetic shop (``long_window_shop``): day 10 holds a large
order still in transit, so its known-cost share is below 70 %."""

from __future__ import annotations

import pytest

from juli_backend.services.shopee_analytics import channel_split
from tests.support import long_window_shop as lw

pytestmark = pytest.mark.timeout(240)

#: D98's list written out, not read from the code: every profit level (gộp, đóng góp, ròng),
#: their three margins and ROI. A KPI dropped from WITHHELD_KPIS turns the tests below red.
D98_KPIS = (
    "gross_profit", "contribution", "profit",
    "margin_gross_pct", "margin_contribution_pct", "margin_pct",
    "roi",
)  # fmt: skip


def test_the_withheld_list_is_d98s_list():
    assert sorted(channel_split.WITHHELD_KPIS) == sorted(D98_KPIS)


async def _kpis(session, shop_id, day):
    body = await channel_split.channel_split(session, shop_id, period="custom", start=day, end=day)
    return body["kpis"]


async def test_a_withheld_window_shows_every_profit_level_as_a_dash(session):
    shop = await lw.seed_long_window_shop(session)
    withheld = await _kpis(session, shop.shop_id, lw.DAYS[lw.UNKNOWN_COST_DAYS[0]])
    # each of D98's KPIs on the rendered payload, by its literal name
    assert {k: withheld[k] for k in D98_KPIS} == dict.fromkeys(D98_KPIS)
    assert withheld["gmv"] > 0  # the window has sales: only the profit levels are withheld


async def test_a_shown_window_keeps_its_ladder(session):
    shop = await lw.seed_long_window_shop(session)
    shown = await _kpis(session, shop.shop_id, lw.DAYS[lw.UNKNOWN_COST_DAYS[0] + 1])
    # the ladder rungs, each after more costs (D44): gộp > đóng góp (fees) > ròng (ads 20,000/day)
    assert shown["gross_profit"] > shown["contribution"] > shown["profit"]
    # the same literal list is filled when shown, so the dash above is the gate, not a gap
    assert [k for k in D98_KPIS if shown[k] is None] == []
