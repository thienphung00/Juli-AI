"""D712 (narrows D708 ask 7): a shop_overview day S5's marker distrusts is unknown in gold.

The marker is ``services.ingest.read_days.untrusted_overview_days`` (S5); the gold writer
(``materialize.rebuild_days``) writes that day's overview gmv / orders / aov NULL with
``complete`` false, the line figures kept. Gold readers (windows, the anchor) and the two raw
shop_overview reads of ``measure`` then leave the day out. A Connector >= 0.3.54 re-post with
changed figures re-materializes the day (``materialize.after_ingest``) and it is known again.

The marker is patched here (``materialize.untrusted_overview_days``): S5's code is not on the
tip yet. Synthetic shops, invented figures.
"""

from __future__ import annotations

from datetime import date, timedelta
from typing import Any

import pytest
from sqlalchemy import select, update

from juli_backend.facts import anchor
from juli_backend.facts.channel_days import CHANNELS
from juli_backend.models.ingest import PlatformDailyMetric
from juli_backend.models.shopee_metrics import ShopeeShopMetricsDaily
from juli_backend.services.shopee_analytics import channel_split, materialize
from juli_backend.services.shopee_kpi import job as kpi_job
from juli_backend.services.shopee_recommendations import measure
from tests.support.shopee_analytics import CUR_END, CUR_START, seed_shopee_shop

pytestmark = pytest.mark.timeout(240)

DAY = date(2026, 10, 4)


def _marker(days: set[date]) -> Any:
    async def marker(_s: Any, *, shop_id: Any, platform: str, start: date, end: date):
        return {d for d in days if start <= d <= end}

    return marker


async def _gold(session: Any, shop_id: Any, day: date) -> ShopeeShopMetricsDaily:
    row = await session.scalar(
        select(ShopeeShopMetricsDaily).where(
            ShopeeShopMetricsDaily.shop_id == shop_id,
            ShopeeShopMetricsDaily.day == day,
            ShopeeShopMetricsDaily.order_type == "confirmed",
        )
    )
    assert row is not None
    await session.refresh(row)
    return row


async def test_a_marker_day_is_written_unknown_in_gold_and_its_lines_stay(session, monkeypatch):
    seeded = await seed_shopee_shop(session, rules=True)
    before = await _gold(session, seeded.shop_id, DAY)
    assert before.gmv is not None and before.complete
    line_gmv, line_orders = before.line_gmv, before.line_orders
    monkeypatch.setattr(materialize, "untrusted_overview_days", _marker({DAY}))
    await materialize.rebuild_days(session, seeded.shop_id, [DAY])
    after = await _gold(session, seeded.shop_id, DAY)
    assert (after.gmv, after.orders, after.aov, after.complete) == (None, None, None, False)
    assert (after.line_gmv, after.line_orders) == (line_gmv, line_orders)


async def test_windows_baselines_and_the_anchor_leave_the_day_out(session, monkeypatch):
    seeded = await seed_shopee_shop(session, rules=True)
    last = (await anchor.load_anchor(session, seeded.shop_id)).day
    days = await measure.load_shop_days(session, seeded.shop_id, CUR_START, CUR_END)
    assert DAY in days and last in days
    monkeypatch.setattr(materialize, "untrusted_overview_days", _marker({DAY, last}))
    await materialize.rebuild_days(session, seeded.shop_id, [DAY, last])
    days = await measure.load_shop_days(session, seeded.shop_id, CUR_START, CUR_END)
    assert DAY not in days and last not in days  # baselines
    controls = await measure.load_traffic_controls(session, seeded.shop_id, CUR_START, CUR_END)
    assert DAY not in controls.get("visitors_overview", {})
    moved = await anchor.load_anchor(session, seeded.shop_id)
    assert moved is not None and moved.day < last  # the anchor never ends on it
    gold = (
        await session.execute(
            select(ShopeeShopMetricsDaily.gmv).where(
                ShopeeShopMetricsDaily.shop_id == seeded.shop_id,
                ShopeeShopMetricsDaily.order_type == "confirmed",
                ShopeeShopMetricsDaily.day >= CUR_START,
                ShopeeShopMetricsDaily.day <= CUR_END,
                ShopeeShopMetricsDaily.complete.is_(True),
            )
        )
    ).scalars()
    assert None not in list(gold)  # a window over complete days never sums an unknown day


async def test_a_0354_repost_with_changed_figures_makes_the_day_known_again(session, monkeypatch):
    """Proof (1): the re-read lands through the ingest hook (no extra trigger); the marker no
    longer names the day, so the rebuilt row is known."""
    seeded = await seed_shopee_shop(session, rules=True)
    monkeypatch.setattr(materialize, "untrusted_overview_days", _marker({DAY}))
    await materialize.rebuild_days(session, seeded.shop_id, [DAY])
    assert (await _gold(session, seeded.shop_id, DAY)).gmv is None
    await session.execute(
        update(PlatformDailyMetric)
        .where(
            PlatformDailyMetric.shop_id == seeded.shop_id,
            PlatformDailyMetric.dataset == "shop_overview",
            PlatformDailyMetric.day == DAY,
            PlatformDailyMetric.stream == "total",
            PlatformDailyMetric.segment == "all",
        )
        .values(gmv=300_000, orders=6)
    )
    monkeypatch.setattr(materialize, "untrusted_overview_days", _marker(set()))
    await materialize.after_ingest(
        session, seeded.shop_id, platform="shopee", dataset="shop_overview", start=DAY, end=DAY
    )
    row = await _gold(session, seeded.shop_id, DAY)
    assert row.gmv is not None and row.orders == 6 and row.complete


async def test_tiktok_marker_day_is_unknown_too(session, monkeypatch):
    """Proof (2), TikTok: the same gold writer handles a TikTok shop's marker day."""
    from juli_backend.database import Shop

    seeded = await seed_shopee_shop(session, rules=True)
    await session.execute(update(Shop).where(Shop.id == seeded.shop_id).values(platform="tiktok"))
    seen: list[str] = []

    async def marker(_s: Any, *, shop_id: Any, platform: str, start: date, end: date):
        seen.append(platform)
        return {DAY}

    monkeypatch.setattr(materialize, "untrusted_overview_days", marker)
    await materialize.rebuild_days(session, seeded.shop_id, [DAY])
    row = await _gold(session, seeded.shop_id, DAY)
    assert seen == ["tiktok"]
    assert (row.gmv, row.orders, row.complete) == (None, None, False)


async def test_a_marker_day_inside_a_week_leaves_the_channels_known_and_adding_up(
    session, monkeypatch
):
    """E14 / E16: the D712 day leaves the channel sums exactly as it leaves GMV / đơn, so Organic
    and Quảng cáo stay known over the other six days and add up to the headline."""
    seeded = await seed_shopee_shop(session, rules=True)
    start, end = DAY - timedelta(days=3), DAY + timedelta(days=3)
    monkeypatch.setattr(materialize, "untrusted_overview_days", _marker({DAY}))
    await materialize.rebuild_days(session, seeded.shop_id, [DAY])
    g = ShopeeShopMetricsDaily
    gold = (
        await session.execute(
            select(g.day, g.gmv, g.orders).where(
                g.shop_id == seeded.shop_id,
                g.order_type == "confirmed",
                g.day >= start,
                g.day <= end,
            )
        )
    ).all()
    known = [r for r in gold if r.gmv is not None]
    assert sorted(r.day for r in gold if r.gmv is None) == [DAY]
    assert len(known) == 6
    win = await channel_split.load_channel_window(session, seeded.shop_id, start, end)
    assert win is not None
    assert sum(win.gmv[ch] for ch in CHANNELS) == sum(r.gmv for r in known)
    assert sum(win.orders[ch] for ch in CHANNELS) == sum(r.orders for r in known)
    # the six days alone give the same figures: the marker day is out, not half in
    days = await channel_split.load_channel_days(session, seeded.shop_id, start, end)
    six = [d for d in days if d != DAY]
    assert len(six) == 6
    assert win == channel_split.channel_days.window_of(days, six)


async def test_the_kpi_job_leaves_a_marker_day_out_of_the_shop_flow(session, monkeypatch):
    """D712: the KPI job's ``ca_shop`` flow reads raw shop_overview, so it calls the same marker:
    the day leaves that flow only; the traffic flows and the other days stay as read."""
    seeded = await seed_shopee_shop(session, rules=True)
    before = await kpi_job.load_series(session, seeded.shop_id)
    assert DAY in before["ca_shop"]
    monkeypatch.setattr(materialize, "untrusted_overview_days", _marker({DAY}))
    after = await kpi_job.load_series(session, seeded.shop_id)
    assert after["ca_shop"] == {d: v for d, v in before["ca_shop"].items() if d != DAY}
    assert {f: s for f, s in after.items() if f != "ca_shop"} == {
        f: s for f, s in before.items() if f != "ca_shop"
    }
