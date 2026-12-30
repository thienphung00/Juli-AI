"""ETL-G7 E19 (v10 §6.7 rule 8, D396): the E11 surfaces on a TikTok shop, at service level.

Tile (``channel_split`` kpis), funnel (its rows) and Chat (``ServiceData``) read one value per
metric; the Theo kênh table and the Excel export are n/a on TikTok (D396: no profit split, no
Tổng quan workbook). A metric TikTok lacks (Quảng cáo đơn / GMV, so the overlap the cap takes,
Q275) reads unknown on every surface, never 0. The fixture is the W3 t2 TikTok shop (synthetic,
invented figures).
"""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from typing import Any

import pytest

from juli_backend.services.analytics_agent.data_service import ServiceData
from juli_backend.services.metrics.compute import raw_value
from juli_backend.services.metrics.registry import CHANNEL_ADS_ORDERS
from juli_backend.services.shopee_analytics import channel_split
from tests.support import screen_payload as sp
from tests.support.tiktok_shop import seed_tiktok_shop

pytestmark = pytest.mark.timeout(240)


@pytest.fixture
async def tiktok(session):
    return await seed_tiktok_shop(session)


#: the fixture's settlement commission over the 7-day window (its gold ``cost_affiliate``)
COST_AFFILIATE = Decimal(8_000)


async def _surfaces(session: Any, shop_id: Any) -> dict[str, Any]:
    body = await channel_split.channel_split(session, shop_id, period="7d", platform="tiktok")
    a, b = date.fromisoformat(body["from"]), date.fromisoformat(body["to"])
    chat = ServiceData(sp.session_factory(session), shop_id, platform="tiktok")
    return {
        "body": body,
        "funnel": {r["key"]: r for r in body["rows"]},
        "chat_cost": await chat.cost_lines(a, b),
        "chat_affiliate": await chat.entity_totals("affiliate", a, b),
    }


async def test_affiliate_cost_is_one_value_on_tile_and_chat(session, tiktok):
    s = await _surfaces(session, tiktok.shop_id)
    assert Decimal(str(s["body"]["kpis"]["cost_affiliate"])) == COST_AFFILIATE
    assert Decimal(str(s["chat_cost"]["cost_affiliate"])) == COST_AFFILIATE
    # Chat's affiliate entity: the screen's figure or an explicit unknown, never a 0
    assert s["chat_affiliate"]["cost"] in (None, COST_AFFILIATE)


async def test_metrics_tiktok_lacks_read_unknown_never_zero(session, tiktok):
    s = await _surfaces(session, tiktok.shop_id)
    funnel = s["funnel"]
    for key in ("ads", "ads_product", "ads_shop"):
        assert (funnel[key]["gmv"], funnel[key]["orders"], funnel[key]["share"]) == (
            None,
            None,
            None,
        ), key
    # Q275: no ads figure, so no overlap is known: no overlap line, and the registry's overlap
    # orders over an unknown ads input are unknown, not 0
    assert channel_split.OVERLAP not in funnel
    assert (
        raw_value("channel_overlap_orders", {CHANNEL_ADS_ORDERS: None, "ads_orders_capped": None})
        is None
    )


async def test_ttlk_orders_and_gmv_are_one_value_on_funnel_and_chat(session, tiktok):
    """Coordinator ruling (2026-12-26, rule 9): TTLK đơn / GMV are the flagged affiliate order
    lines; TikTok's funnel figure is the analytics traffic source (A-34 ``lien_ket``), not lines,
    so the row reads unknown on TikTok, as Chat does: one value (unknown) on both surfaces. The
    views / clicks stay the traffic report's (funnel-only)."""
    s = await _surfaces(session, tiktok.shop_id)
    row, chat = s["funnel"]["affiliate"], s["chat_affiliate"]
    assert (row["gmv"], row["orders"]) == (chat["gmv"], chat["orders"]) == (None, None)
    assert row["share"] is None and row["aov"] is None
    assert row["clicks"] == 84  # the traffic report's, kept for the funnel


async def test_the_table_and_the_export_are_not_applicable_on_tiktok(session, tiktok):
    """D396: no Theo kênh profit table on TikTok (the export reads that table)."""
    s = await _surfaces(session, tiktok.shop_id)
    assert s["body"]["profit_split"] is None
    labels = {k: r["label"] for k, r in s["funnel"].items()}
    assert (labels["organic_shop"], labels["organic_live"], labels["ads_product"]) == (
        "Tab cửa hàng",
        "LIVE",
        "Quảng cáo",
    )
