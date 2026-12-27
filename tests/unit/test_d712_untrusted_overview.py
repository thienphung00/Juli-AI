"""D712 (narrows D708 ask 7): a shop_overview day S5's marker distrusts is unknown in gold.

The marker is ``services.ingest.read_days.untrusted_overview_days`` (S5); the gold writer
(``materialize.rebuild_days``) writes that day's overview gmv / orders / aov NULL with
``complete`` false, the line figures kept. Gold readers (windows, the anchor) and the two raw
shop_overview reads of ``measure`` then leave the day out. A Connector >= 0.3.54 re-post with
changed figures re-materializes the day (``materialize.after_ingest``) and it is known again.

The real marker decides every day here: a seeded day becomes a Connector post
(``tests.support.d712_days.connector_day``, rows from ``tests.support.overview_trust``). The
marker's own rules are S5's (``tests/unit/test_overview_trust.py``); these prove its consumers.
Synthetic shops, invented figures.
"""

from __future__ import annotations

from datetime import date, datetime, timedelta
from typing import Any

import pytest
from sqlalchemy import select, update

from juli_backend.database import Shop
from juli_backend.facts import anchor
from juli_backend.facts.channel_days import CHANNELS
from juli_backend.models.ingest import PlatformDailyMetric
from juli_backend.models.shopee_metrics import ShopeeShopMetricsDaily
from juli_backend.services.ingest import events, gateway
from juli_backend.services.ingest.rate_limit import InMemoryRateGate, set_ingest_rate_gate
from juli_backend.services.ingest.schemas import IngestBody
from juli_backend.services.shopee_analytics import channel_split, materialize
from juli_backend.services.shopee_kpi import job as kpi_job
from juli_backend.services.shopee_recommendations import measure
from juli_backend.workers import shop_chain
from tests.support.d712_days import SEEDED_ORDERS, connector_day
from tests.support.shopee_analytics import CUR_END, CUR_START, DAILY_SHOP_GMV, seed_shopee_shop
from tests.unit.test_shopee_file_datasets import _shop

pytestmark = pytest.mark.timeout(240)

DAY = date(2026, 10, 4)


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


async def test_a_marker_day_is_written_unknown_in_gold_and_its_lines_stay(session):
    seeded = await seed_shopee_shop(session, rules=True)
    before = await _gold(session, seeded.shop_id, DAY)
    assert before.gmv is not None and before.complete
    line_gmv, line_orders = before.line_gmv, before.line_orders
    await connector_day(session, seeded.shop_id, DAY)
    await materialize.rebuild_days(session, seeded.shop_id, [DAY])
    after = await _gold(session, seeded.shop_id, DAY)
    assert (after.gmv, after.orders, after.aov, after.complete) == (None, None, None, False)
    assert (after.line_gmv, after.line_orders) == (line_gmv, line_orders)


async def test_windows_baselines_and_the_anchor_leave_the_day_out(session):
    seeded = await seed_shopee_shop(session, rules=True)
    last = (await anchor.load_anchor(session, seeded.shop_id)).day
    days = await measure.load_shop_days(session, seeded.shop_id, CUR_START, CUR_END)
    assert DAY in days and last in days
    for day in (DAY, last):
        await connector_day(session, seeded.shop_id, day)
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


async def test_a_0354_repost_with_changed_figures_makes_the_day_known_again(session):
    """Proof (1): the re-read lands through the ingest hook (no extra trigger); the marker no
    longer names the day, so the rebuilt row is known."""
    seeded = await seed_shopee_shop(session, rules=True)
    await connector_day(session, seeded.shop_id, DAY)
    await materialize.rebuild_days(session, seeded.shop_id, [DAY])
    assert (await _gold(session, seeded.shop_id, DAY)).gmv is None
    await connector_day(session, seeded.shop_id, DAY, version="0.3.54", gmv=300_000, orders=6)
    await materialize.after_ingest(
        session, seeded.shop_id, platform="shopee", dataset="shop_overview", start=DAY, end=DAY
    )
    row = await _gold(session, seeded.shop_id, DAY)
    assert row.gmv is not None and row.orders == 6 and row.complete


async def test_tiktok_marker_day_is_unknown_too(session):
    """Proof (2), TikTok: the same gold writer asks the marker with the shop's own platform."""
    seeded = await seed_shopee_shop(session, rules=True)
    await session.execute(update(Shop).where(Shop.id == seeded.shop_id).values(platform="tiktok"))
    await connector_day(session, seeded.shop_id, DAY, platform="tiktok")
    await materialize.rebuild_days(session, seeded.shop_id, [DAY])
    row = await _gold(session, seeded.shop_id, DAY)
    assert (row.gmv, row.orders, row.complete) == (None, None, False)


async def test_a_marker_day_inside_a_week_leaves_the_channels_known_and_adding_up(session):
    """E14 / E16: the D712 day leaves the channel sums exactly as it leaves GMV / đơn, so Organic
    and Quảng cáo stay known over the other six days and add up to the headline."""
    seeded = await seed_shopee_shop(session, rules=True)
    start, end = DAY - timedelta(days=3), DAY + timedelta(days=3)
    await connector_day(session, seeded.shop_id, DAY)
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


async def test_the_kpi_job_leaves_a_marker_day_out_of_the_shop_flow(session):
    """D712: the KPI job's ``ca_shop`` flow reads raw shop_overview, so it calls the same marker:
    the day leaves that flow only; the traffic flows and the other days stay as read."""
    seeded = await seed_shopee_shop(session, rules=True)
    before = await kpi_job.load_series(session, seeded.shop_id)
    assert DAY in before["ca_shop"]
    await connector_day(session, seeded.shop_id, DAY)
    after = await kpi_job.load_series(session, seeded.shop_id)
    assert after["ca_shop"] == {d: v for d, v in before["ca_shop"].items() if d != DAY}
    assert {f: s for f, s in after.items() if f != "ca_shop"} == {
        f: s for f, s in before.items() if f != "ca_shop"
    }


# -- which posts the marker distrusts, as gold sees them (S5's rules, cbd76abd2) ------------------


async def _known(session: Any, shop_id: Any) -> bool:
    await materialize.rebuild_days(session, shop_id, [DAY])
    row = await _gold(session, shop_id, DAY)
    known = (row.gmv, row.orders) == (DAILY_SHOP_GMV, SEEDED_ORDERS)
    assert known or (row.gmv, row.orders, row.complete) == (None, None, False)
    return known


async def test_a_0354_row_version_on_every_gold_type_is_trusted(session):
    """An identical re-read stamps 0.3.54 on the rows (the payload keeps 0.3.53): trusted."""
    seeded = await seed_shopee_shop(session, rules=True)
    await connector_day(session, seeded.shop_id, DAY, row_version="0.3.54")
    assert await _known(session, seeded.shop_id)


async def test_a_multi_day_post_is_not_marked(session):
    seeded = await seed_shopee_shop(session, rules=True)
    await connector_day(
        session,
        seeded.shop_id,
        DAY,
        period_start=DAY - timedelta(days=1),
        period_end=DAY + timedelta(days=1),
    )
    assert await _known(session, seeded.shop_id)


@pytest.mark.parametrize("source", ["file", "api"])
async def test_file_and_api_rows_are_never_marked(session, source):
    seeded = await seed_shopee_shop(session, rules=True)
    await connector_day(session, seeded.shop_id, DAY)
    await session.execute(
        update(PlatformDailyMetric)
        .where(
            PlatformDailyMetric.shop_id == seeded.shop_id,
            PlatformDailyMetric.dataset == "shop_overview",
            PlatformDailyMetric.day == DAY,
        )
        .values(source=source, source_rank=1)
    )
    assert await _known(session, seeded.shop_id)


@pytest.mark.parametrize(("stale", "fresh"), [("confirmed", "placed"), ("placed", "confirmed")])
async def test_a_gold_type_left_at_0353_keeps_the_day_unknown(session, stale, fresh):
    """Each order type is its own post: 0.3.54 for one gold type and 0.3.53 for the other."""
    seeded = await seed_shopee_shop(session, rules=True)
    await connector_day(session, seeded.shop_id, DAY, order_types=(stale,))
    await connector_day(session, seeded.shop_id, DAY, version="0.3.54", order_types=(fresh,))
    await materialize.rebuild_days(session, seeded.shop_id, [DAY])
    row = await _gold(session, seeded.shop_id, DAY)
    assert (row.gmv, row.orders, row.complete) == (None, None, False)
    assert row.sources["gmv"] == materialize.OVERVIEW_UNKNOWN


async def test_a_stale_paid_row_alone_leaves_the_day_trusted(session):
    """Gold reads placed and confirmed only; a 0.3.53 "paid" row is not one of them."""
    seeded = await seed_shopee_shop(session, rules=True)
    await connector_day(session, seeded.shop_id, DAY, version="0.3.54")
    await connector_day(session, seeded.shop_id, DAY, order_types=("paid",))
    assert await _known(session, seeded.shop_id)


# -- D713: an identical >= 0.3.54 duplicate rebuilds the day, and gold reads it trusted ----------

ZERO_DAY = date(2026, 12, 20)


@pytest.fixture
def _ingest_gate(monkeypatch):
    monkeypatch.setenv("CONNECTOR_MIN_VERSION", "0.0.0")
    set_ingest_rate_gate(InMemoryRateGate())
    yield
    set_ingest_rate_gate(None)


async def _post(session: Any, shop: Any, version: str, at: datetime) -> list[Any]:
    body = {
        "source": "extension",
        "source_version": version,
        "captured_at": at.isoformat() + "+00:00",
        "period": {"start": str(ZERO_DAY), "end": str(ZERO_DAY), "granularity": "day"},
        "order_type": "confirmed",
        "rows": [{"date": str(ZERO_DAY), "sales": 0, "orders": 0, "visitors": 0}],
    }
    await gateway.ingest(
        session,
        shop_id=shop.id,
        platform="shopee",
        dataset="shop_overview",
        body=IngestBody.model_validate(body),
        token_id=None,
        now=at + timedelta(minutes=1),
    )
    return events.take_pending(session)


async def _zero_day_gmv_source(session: Any, shop_id: Any) -> str:
    """The gold row's gmv basis: ``OVERVIEW_UNKNOWN`` is the D712 marker's (gmv / orders NULL)."""
    g = ShopeeShopMetricsDaily
    row = await session.scalar(
        select(g).where(g.shop_id == shop_id, g.day == ZERO_DAY, g.order_type == "confirmed")
    )
    assert row is not None
    await session.refresh(row)
    if row.sources["gmv"] == materialize.OVERVIEW_UNKNOWN:
        assert (row.gmv, row.orders, row.complete) == (None, None, False)
    return str(row.sources["gmv"])


@pytest.mark.usefixtures("_ingest_gate")
async def test_an_identical_0354_duplicate_rebuilds_the_day_and_gold_reads_it_trusted(session):
    shop = await _shop(session)
    first = await _post(session, shop, "0.3.53", datetime(2026, 12, 23, 3))
    await shop_chain.apply_gold(session, shop.id, first, set())
    await session.commit()
    assert await _zero_day_gmv_source(session, shop.id) == materialize.OVERVIEW_UNKNOWN
    posted = await _post(session, shop, "0.3.54", datetime(2026, 12, 29, 2))
    assert [(e.dataset, e.start, e.end, e.changed) for e in posted] == [
        ("shop_overview", ZERO_DAY, ZERO_DAY, True)
    ]
    rebuilt: set[date] = set()
    assert await shop_chain.apply_gold(session, shop.id, posted, rebuilt) == 1
    await session.commit()
    assert rebuilt == {ZERO_DAY}
    # trusted: the rebuilt day takes its usual basis (this empty shop: its order lines)
    assert await _zero_day_gmv_source(session, shop.id) == "order_lines"
