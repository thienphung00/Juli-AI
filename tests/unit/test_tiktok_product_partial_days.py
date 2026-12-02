"""S6 (owner #72): a TikTok shop's product page opens when some data days of a period have no
stored daily row. It shows the days it has; a figure the stored rows cannot give is ``None``,
never 0 and never the raw-table period split. The Shopee gate is unchanged.

The shop is the synthetic TikTok shop of the W3 golden fixture. Every figure is invented.
"""

from __future__ import annotations

from datetime import date, timedelta
from types import SimpleNamespace
from typing import Any

import pytest
from sqlalchemy import delete, select

from juli_backend.models.models import AnalyticsPerformanceInterval
from juli_backend.models.shopee_metrics import (
    ShopeeProductMetricsDaily,
    ShopeeShopMetricsDaily,
    ShopeeSourceMetricsDaily,
)
from tests.support.api import authenticate, build_app, client_for
from tests.support.builders import utc_now_naive
from tests.support.shopee_analytics import CUR_END, CUR_START, seed_shopee_shop
from tests.unit import test_w3_t2_routes_golden as golden

#: pytest collects the golden module's TikTok shop fixture and client under these names
tiktok = golden.tiktok
client = golden.client

DEMO = golden.DEMO
ITEM = "1001"
STORED = (ShopeeShopMetricsDaily, ShopeeProductMetricsDaily, ShopeeSourceMetricsDaily)
FIVE_BLOCKS = ("discount", "extra_revenue_per_extra_spend", "margin", "orders", "aov")
PRICE_KEYS = ("price_min", "price_max", "list_price", "price_basis")


async def _drop_rows(session, shop_id, *days: date) -> None:
    """Remove the stored daily rows of ``days``; their raw data days stay."""
    for model in STORED:
        await session.execute(delete(model).where(model.shop_id == shop_id, model.day.in_(days)))
    await session.commit()


async def _stored_product(session, shop_id, start: date, end: date) -> list[Any]:
    """The product's stored rows of the days with order data, each held to its shop's day."""
    s, t = ShopeeShopMetricsDaily, ShopeeProductMetricsDaily
    shop = {
        r.day: r
        for r in (await session.execute(select(s).where(s.shop_id == shop_id))).scalars()
        if r.orders is not None
    }
    rows = (
        await session.execute(
            select(t).where(t.shop_id == shop_id, t.item_id == ITEM, t.day >= start, t.day <= end)
        )
    ).scalars()
    return [
        SimpleNamespace(
            day=r.day,
            gmv=min(r.gmv, shop[r.day].gmv),
            orders=min(r.orders, shop[r.day].orders),
            line_gmv=r.line_gmv,
            line_orders=r.line_orders,
        )
        for r in rows
        if r.day in shop
    ]


async def _page(client, period: str) -> dict[str, Any]:
    response = await client.get(f"{DEMO}/products/{ITEM}", params={"period": period})
    assert response.status_code == 200, response.text[:400]
    return response.json()


def _numbers(node: Any) -> list[Any]:
    if isinstance(node, dict):
        return [n for v in node.values() for n in _numbers(v)]
    return [node] if isinstance(node, int | float) and not isinstance(node, bool) else []


async def test_a_tiktok_product_page_with_a_missing_day_opens_with_the_days_it_has(
    session, client, tiktok
):
    sid = tiktok.shop_id
    gone = CUR_START
    await _drop_rows(session, sid, gone)
    kept = await _stored_product(session, sid, CUR_START, CUR_END)
    assert kept and gone not in {r.day for r in kept}

    body = await _page(client, "7d")

    kpi = body["kpi_by_period"]["7d"]
    gmv, orders = float(sum(r.gmv for r in kept)), sum(r.orders for r in kept)
    assert kpi["gmv"]["value"] == pytest.approx(gmv)
    assert kpi["orders"]["value"] == orders
    assert kpi["aov"] == pytest.approx(gmv / orders)
    assert kpi["coverage"]["window_days"] == 7 and kpi["coverage"]["days_with_data"] < 7
    # nothing is compared against a period the page only partly has
    assert kpi["gmv"]["previous"] is None and kpi["gmv"]["change_pct"] is None
    assert kpi["orders"]["previous"] is None
    assert kpi["profit"] is None
    # views and clicks come from the flow tables, which may be the raw period tables
    assert (kpi["views"], kpi["clicks"], kpi["ctr"], kpi["ctor"]) == (None, None, None, None)
    five = kpi["five_numbers"]
    assert [n for block in FIVE_BLOCKS for n in _numbers(five[block])] == []
    assert five["spend_cap"] is None and five["comparison"]["available"] is False

    nguon = body["nguon"]
    assert nguon["gmv"] == pytest.approx(gmv) and nguon["orders"] == orders
    assert nguon["line_gmv"] == pytest.approx(float(sum(r.line_gmv for r in kept)))
    assert nguon["line_orders"] == sum(r.line_orders for r in kept)
    assert [nguon[k] for k in PRICE_KEYS] == [None] * len(PRICE_KEYS)
    assert nguon["profit"] is None and nguon["flows"] is None and nguon["traffic"] is None
    assert [n for lever in nguon["levers"] for n in _numbers(lever)] == []
    assert body["cost_and_floor"]["skus"] == []
    days = [d["day"] for d in body["daily"]["days"]]
    assert days == sorted(r.day.isoformat() for r in kept)


async def test_a_complete_period_beside_a_partial_one_keeps_its_own_figures(
    session, client, tiktok
):
    sid = tiktok.shop_id
    before = await _page(client, "7d")
    # a day outside the 7 days, inside 30 and 90
    await _drop_rows(session, sid, CUR_START - timedelta(days=3))

    after = await _page(client, "7d")

    week, was = after["kpi_by_period"]["7d"], before["kpi_by_period"]["7d"]
    assert (week["gmv"]["value"], week["orders"]["value"]) == (
        was["gmv"]["value"],
        was["orders"]["value"],
    )
    assert (week["aov"], week["views"], week["clicks"]) == (was["aov"], was["views"], was["clicks"])
    assert after["nguon"]["price_min"] == before["nguon"]["price_min"] is not None
    assert [s["sku"] for s in after["cost_and_floor"]["skus"]] == [
        s["sku"] for s in before["cost_and_floor"]["skus"]
    ]
    kept = await _stored_product(session, sid, CUR_END - timedelta(days=29), CUR_END)
    month = after["kpi_by_period"]["30d"]
    assert month["gmv"]["value"] == pytest.approx(float(sum(r.gmv for r in kept)))
    assert month["gmv"]["previous"] is None and month["profit"] is None
    # the selected period is complete, but its margins' 30-day rates are not
    for sku in after["cost_and_floor"]["skus"]:
        assert sku["final_margin_pct"] is None and sku["final_margin_rates"] is None


async def test_a_day_only_the_analytics_know_does_not_block_the_page(session, client, tiktok):
    """The live case: a data day (TikTok analytics) older than what the nightly rebuild reaches
    has no stored row."""
    sid = tiktok.shop_id
    day = CUR_END - timedelta(days=80)
    session.add(
        AnalyticsPerformanceInterval(
            shop_id=sid,
            grain="shop",
            snapshot_key=f"shop|{day.isoformat()}",
            start_date=day,
            end_date=day + timedelta(days=1),
            update_time=utc_now_naive(),
        )
    )
    await session.commit()

    body = await _page(client, "90d")

    kept = await _stored_product(session, sid, CUR_END - timedelta(days=89), CUR_END)
    kpi = body["kpi_by_period"]["90d"]
    assert kpi["gmv"]["value"] == pytest.approx(float(sum(r.gmv for r in kept)))
    assert kpi["gmv"]["previous"] is None


async def test_a_period_with_no_stored_row_of_the_product_shows_none_never_zero(
    session, client, tiktok
):
    sid = tiktok.shop_id
    t = ShopeeProductMetricsDaily
    await session.execute(delete(t).where(t.shop_id == sid, t.item_id == ITEM))
    await _drop_rows(session, sid, CUR_START)

    body = await _page(client, "7d")

    for period in ("7d", "30d", "90d"):
        kpi = body["kpi_by_period"][period]
        assert kpi["gmv"]["value"] is None and kpi["orders"]["value"] is None, period
        assert kpi["aov"] is None and kpi["ctor"] is None, period
    assert body["nguon"]["gmv"] is None and body["nguon"]["orders"] is None
    assert body["nguon"]["line_gmv"] is None and body["nguon"]["line_orders"] is None
    assert body["daily"]["days"] == []


async def test_a_tiktok_shop_with_data_days_and_no_stored_row_at_all_still_opens(
    session, client, tiktok
):
    sid = tiktok.shop_id
    for model in STORED:
        await session.execute(delete(model).where(model.shop_id == sid))
    await session.commit()

    response = await client.get(
        f"{DEMO}/products/{ITEM}", params={"period": "7d", "as_of": CUR_END.isoformat()}
    )

    assert response.status_code == 200, response.text[:400]
    kpi = response.json()["kpi_by_period"]["7d"]
    assert kpi["gmv"]["value"] is None and kpi["orders"]["value"] is None
    assert kpi["coverage"]["days_with_data"] == 0


async def test_the_shopee_product_page_still_refuses_the_same_partial_period(session):
    seeded = await seed_shopee_shop(session, rules=True)
    await _drop_rows(session, seeded.shop_id, CUR_START)
    app = build_app(session)
    authenticate(app, user=seeded.user, shop=seeded.shop)
    async with client_for(app) as c:
        response = await c.get(f"{DEMO}/products/{ITEM}", params={"period": "7d"})
    app.dependency_overrides.clear()
    assert response.status_code == 409, response.text[:400]
    detail = response.json()["detail"]
    assert detail["code"] == "rows_not_materialized" and detail["missing_days"] == 1
    assert detail["first_missing"] == CUR_START.isoformat()
