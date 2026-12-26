"""ETL-B3 inputs, producer side: what the windows job and ``load_engine_input`` hand the engine.

- B3-1: Shopee's per-product ads (B9, ``ads_campaign_period`` 1-day rows, PLACED) reach the
  product windows' ``ads_gmv`` / ``ads_gmv_direct``; spend stays the gold ``ads_spend``; a
  window with a spend day that has no B9 row keeps the ads GMV unknown (never a partial sum);
  the shop row keeps its gold ads (shop ROAS unknown in t1); a TikTok shop reads no B9 row;
- B3-2: affiliate GMV and đơn come from the channel tables (product and shop), never order lines;
  an order day with no channel row makes the window's figures unknown;
- B3-3: the floor input is the existing floor rule (``RecoEnv.floor_price`` and
  ``current_price``), reached through ``shopee_recommendations.loader.floor_prices`` and
  ``load_floor_env``, the same function ``load_env`` builds its env with; changing the rule
  changes both.
Synthetic shops, ids and figures only.
"""

from __future__ import annotations

import uuid
from datetime import date, timedelta
from decimal import Decimal as D
from types import SimpleNamespace
from typing import Any, cast

import pytest
from sqlalchemy import select

from juli_backend.core.windows import Window
from juli_backend.jobs import metric_windows as mw
from juli_backend.models.metric_windows import MetricWindow
from juli_backend.models.shopee_metrics import (
    ProductChannelMetricsDaily,
    ShopChannelMetricsDaily,
    ShopeeProductMetricsDaily,
    ShopeeShopMetricsDaily,
)
from juli_backend.repositories.metric_windows import GOLD_ORDER_TYPE
from juli_backend.services.bottleneck_engine.inputs import SkuPrice
from juli_backend.services.shopee_analytics.engine import build_fee_context, profit_pairs
from juli_backend.services.shopee_profit.floor import FloorResult
from juli_backend.services.shopee_recommendations import env as env_module
from juli_backend.services.shopee_recommendations import loader
from juli_backend.services.shopee_recommendations.env import RecoEnv, SkuFloorPrice
from tests.support.builders import make_tenant
from tests.support.shopee_analytics import period_row
from tests.unit.test_etl_g3_cost_pack_unknown import (
    KEYED,
    KEYED_RULES,
    _known_raw,
    _unknown_raw,
    _view,
)

START = date(2026, 9, 1)
DAYS = 40
END = START + timedelta(days=DAYS - 1)


async def _shop(session, platform="shopee"):
    _, shop = await make_tenant(session, platform=platform, tiktok_shop_id=None)
    return shop


def _gold(session, shop_id, *, ads_days=range(DAYS), items=("1001",)) -> None:
    for i in range(DAYS):
        day = START + timedelta(days=i)
        session.add(
            ShopeeShopMetricsDaily(
                shop_id=shop_id,
                day=day,
                order_type=GOLD_ORDER_TYPE,
                orders=4,
                gmv=D(400_000),
                ads_spend=D(20_000),
                net_revenue_known=D(0),
                sources={},
                detail={},
            )
        )
        for item in items:
            session.add(
                ShopeeProductMetricsDaily(
                    shop_id=shop_id,
                    day=day,
                    order_type=GOLD_ORDER_TYPE,
                    item_id=item,
                    orders=2,
                    gmv=D(200_000),
                    ads_spend=D(10_000) if i in ads_days else None,
                    source="order_lines",
                )
            )


def _b9(session, shop_id, item, day, *, cost=10_000, direct=30_000, broad=50_000) -> None:
    session.add(
        period_row(
            shop_id,
            "ads_campaign_period",
            day,
            day,
            item_id=item,
            stream="ads",
            segment="cid_c1",
            platform_source="Nhóm A",
            order_type="placed",
            gmv=D(broad),
            orders=D(1),
            extra={"ads_expense": cost, "direct_sales": direct, "campaign_id": "c1"},
        )
    )


def _channel(session, shop_id, day, *, item=None, channel="affiliate", gmv=50_000, orders=1):
    common: dict[str, Any] = {
        "shop_id": shop_id,
        "day": day,
        "channel": channel,
        "discounted": "without",
        "gmv": D(gmv),
        "orders": orders,
        "derivation_version": "t",
    }
    if item is None:
        session.add(ShopChannelMetricsDaily(**common))
    else:
        session.add(ProductChannelMetricsDaily(item_id=item, **common))


async def _window(session, shop_id, n, item) -> MetricWindow:
    stmt = select(MetricWindow).where(
        MetricWindow.shop_id == shop_id,
        MetricWindow.window_days == n,
        MetricWindow.end_day == END,
        MetricWindow.item_id.is_(None) if item is None else MetricWindow.item_id == item,
    )
    return (await session.execute(stmt)).scalar_one()


# ---- B3-1 per-product ads (placed) -------------------------------------------------------
async def test_b9_placed_ads_gmv_reaches_the_product_window_and_the_engine_input(session):
    shop = await _shop(session)
    _gold(session, shop.id)
    for i in range(DAYS):
        _b9(session, shop.id, "1001", START + timedelta(days=i))
    await session.flush()
    await mw.rebuild_shop(session, shop.id, "shopee")
    win = await _window(session, shop.id, 7, "1001")
    assert win.ads_gmv_direct == D(7 * 30_000) and win.ads_gmv == D(7 * 50_000)
    assert win.ads_spend == D(7 * 10_000)  # the gold spend (decision #39), not B9's cost
    shop_win = await _window(session, shop.id, 7, None)
    assert shop_win.ads_gmv_direct is None  # shop ROAS stays unknown in t1
    inp = await mw.load_engine_input(session, shop.id, "shopee", 7, END)
    (p,) = inp.products
    assert p.window.ads_gmv_direct == D(210_000) and p.window.ads_spend == D(70_000)
    assert len(p.baseline_windows) >= 1
    assert all(b.ads_gmv_direct == D(210_000) for b in p.baseline_windows)


async def test_a_spend_day_without_a_b9_row_keeps_the_window_ads_gmv_unknown(session):
    shop = await _shop(session)
    _gold(session, shop.id)
    for i in range(DAYS):
        if i != DAYS - 3:  # one spend day of the last week has no B9 row
            _b9(session, shop.id, "1001", START + timedelta(days=i))
    await session.flush()
    await mw.rebuild_shop(session, shop.id, "shopee")
    assert (await _window(session, shop.id, 7, "1001")).ads_gmv_direct is None
    older = START + timedelta(days=DAYS - 8)
    stmt = select(MetricWindow).where(
        MetricWindow.shop_id == shop.id,
        MetricWindow.window_days == 7,
        MetricWindow.end_day == older,
        MetricWindow.item_id == "1001",
    )
    assert (await session.execute(stmt)).scalar_one().ads_gmv_direct == D(210_000)


async def test_a_b9_cost_day_without_gold_spend_keeps_the_window_ads_gmv_unknown(session):
    shop = await _shop(session)
    _gold(session, shop.id, ads_days=range(DAYS - 2))  # the last two days: no gold spend
    for i in range(DAYS):
        _b9(session, shop.id, "1001", START + timedelta(days=i))
    await session.flush()
    await mw.rebuild_shop(session, shop.id, "shopee")
    assert (await _window(session, shop.id, 7, "1001")).ads_gmv_direct is None


async def test_a_tiktok_shop_reads_no_b9_or_channel_row(session):
    shop = await _shop(session, platform="tiktok")
    _gold(session, shop.id)
    for i in range(DAYS):
        day = START + timedelta(days=i)
        _b9(session, shop.id, "1001", day)
        _channel(session, shop.id, day, item="1001")
        _channel(session, shop.id, day)
    await session.flush()
    await mw.rebuild_shop(session, shop.id, "tiktok")
    win = await _window(session, shop.id, 7, "1001")
    assert win.ads_gmv_direct is None and win.affiliate_gmv is None
    inp = await mw.load_engine_input(session, shop.id, "tiktok", 7, END)
    assert inp.products[0].sku_prices is None


# ---- B3-2 affiliate from the channel tables ---------------------------------------------
async def test_affiliate_gmv_and_orders_come_from_the_channel_tables(session):
    shop = await _shop(session)
    _gold(session, shop.id)
    for i in range(DAYS):
        day = START + timedelta(days=i)
        _channel(session, shop.id, day, item="1001", gmv=50_000, orders=1)
        _channel(session, shop.id, day, item="1001", channel="organic", gmv=150_000, orders=1)
        if i % 2:  # the shop's affiliate cell is sparse: other days have organic only
            _channel(session, shop.id, day, gmv=80_000, orders=2)
        _channel(session, shop.id, day, channel="organic", gmv=320_000, orders=2)
    await session.flush()
    await mw.rebuild_shop(session, shop.id, "shopee")
    prod = await _window(session, shop.id, 7, "1001")
    assert (prod.affiliate_gmv, prod.affiliate_orders) == (D(350_000), 7)
    shop_win = await _window(session, shop.id, 7, None)
    odd = sum(1 for i in range(DAYS - 7, DAYS) if i % 2)
    assert (shop_win.affiliate_gmv, shop_win.affiliate_orders) == (D(80_000 * odd), 2 * odd)
    inp = await mw.load_engine_input(session, shop.id, "shopee", 7, END)
    assert inp.products[0].window.affiliate_gmv == D(350_000)
    assert inp.shop.window.affiliate_orders == D(2 * odd)


async def test_an_order_day_without_a_channel_row_makes_the_affiliate_window_unknown(session):
    shop = await _shop(session)
    _gold(session, shop.id)
    for i in range(DAYS - 1):  # the newest day has no channel row at all
        _channel(session, shop.id, START + timedelta(days=i), item="1001")
    await session.flush()
    await mw.rebuild_shop(session, shop.id, "shopee")
    prod = await _window(session, shop.id, 7, "1001")
    assert prod.affiliate_gmv is None and prod.affiliate_orders is None
    shop_win = await _window(session, shop.id, 7, None)
    assert shop_win.affiliate_gmv is None  # no shop channel row anywhere: unknown, never 0


# ---- B3-3 the floor input is the existing floor rule ------------------------------------
AS_OF = date(2026, 10, 4)


def _env() -> RecoEnv:
    """A real env over real order lines (the page-floor test's shop): real floors."""
    lines, costs = _view([_known_raw(), _unknown_raw()])
    fees = build_fee_context(["21"], KEYED)
    pairs = profit_pairs(lines, costs, fees)
    view = SimpleNamespace(
        costs=costs,
        pairs=pairs,
        fees=fees,
        lines=lines,
        window=Window(date(2026, 9, 5), AS_OF),
        ads=SimpleNamespace(product_spend={}, known_spend=D(0)),
        profit=SimpleNamespace(products={}),
    )
    rules = SimpleNamespace(for_month=lambda _m: KEYED_RULES)
    return RecoEnv(ctx=cast(Any, SimpleNamespace(rules=rules)), view=cast(Any, view), as_of=AS_OF)


def test_floor_prices_are_the_env_floor_price_and_current_price_per_sku():
    env = _env()
    got = env.floor_prices(since=date(2026, 9, 28))
    (row,) = got["21"]
    assert isinstance(row, SkuFloorPrice) and row.sku == "K1"
    assert row.floor == env.floor_price("21", "K1") and row.floor is not None
    assert row.price == env.current_price("K1")
    assert row.units == D(sum(ln.qty for ln, _ in env.sales_pairs))


def test_units_are_unknown_when_the_window_starts_before_the_env_history():
    env = _env()
    (row,) = env.floor_prices(since=date(2026, 7, 1))["21"]
    assert row.units is None and row.floor is not None


def test_changing_the_floor_rule_changes_the_engine_input_and_the_recommender(monkeypatch):
    fixed = FloorResult(
        absolute_floor=D(1),
        operating_floor=D(123_456),
        max_discount_pct=None,
        max_discount_amount=None,
    )
    monkeypatch.setattr(env_module, "compute_floor", lambda _inputs: fixed)
    env = _env()
    (row,) = env.floor_prices(since=AS_OF)["21"]
    assert row.floor == env.floor_price("21", "K1") == D(123_456)


async def test_load_env_builds_its_env_through_load_floor_env(session, monkeypatch):
    seen: list[uuid.UUID] = []

    async def fake(_session, shop_id, *, as_of=None):
        seen.append(shop_id)
        return None

    monkeypatch.setattr(loader, "load_floor_env", fake)
    shop_id = uuid.uuid4()
    assert await loader.load_env(session, shop_id, as_of=AS_OF) is None
    assert seen == [shop_id]


async def test_load_engine_input_hands_the_floor_prices_to_the_products(session, monkeypatch):
    shop = await _shop(session)
    _gold(session, shop.id)
    await session.flush()
    await mw.rebuild_shop(session, shop.id, "shopee")
    calls: list[tuple[date, date]] = []

    async def floor_prices(_session, shop_id, *, as_of, since):
        assert shop_id == shop.id
        calls.append((as_of, since))
        return {"1001": (SkuFloorPrice("s1", D(90), D(100), D(3)),)}

    monkeypatch.setattr(loader, "floor_prices", floor_prices)
    inp = await mw.load_engine_input(session, shop.id, "shopee", 7, END)
    assert calls == [(END, END - timedelta(days=6))]
    assert inp.products[0].sku_prices == (SkuPrice("s1", D(90), D(100), D(3)),)


async def test_floor_prices_on_a_shop_without_data_is_empty(session):
    shop = await _shop(session)
    assert await loader.floor_prices(session, shop.id, as_of=END, since=END) == {}


@pytest.mark.parametrize("platform", ["shopee"])
async def test_the_real_floor_read_runs_inside_load_engine_input(session, platform):
    shop = await _shop(session, platform=platform)
    _gold(session, shop.id)
    await session.flush()
    await mw.rebuild_shop(session, shop.id, platform)
    inp = await mw.load_engine_input(session, shop.id, platform, 7, END)
    assert inp.products[0].sku_prices is None  # no order line: no SKU priced, unknown


async def test_the_real_floor_read_reaches_the_products_end_to_end(session):
    """D1: real order lines, real gold rows and windows, the real ``loader.floor_prices`` (no
    fake): each product's SKU price, floor and units arrive under its gold item id. Fails if the
    order lines' product id and the windows' item id formats ever differ."""
    from tests.support.shopee_analytics import CUR_END, seed_shopee_shop

    seeded = await seed_shopee_shop(session, rules=True)
    await mw.rebuild_shop(session, seeded.shop_id, "shopee")
    inp = await mw.load_engine_input(session, seeded.shop_id, "shopee", 7, CUR_END)
    env = await loader.load_floor_env(session, seeded.shop_id, as_of=CUR_END)
    assert env is not None
    priced = {p.item_id: p.sku_prices for p in inp.products if p.sku_prices}
    assert set(priced) == {"1001", "1002", "1003"}
    for item_id, rows in priced.items():
        for r in rows:
            assert r.floor == env.floor_price(item_id, r.sku) and r.floor is not None
            assert r.price == env.current_price(r.sku)
            sold = sum(
                ln.qty
                for ln, _ in env.sales_pairs
                if ln.sku == r.sku and CUR_END - timedelta(days=6) <= ln.order_date <= CUR_END
            )
            assert r.units == D(sold) and r.units > 0
