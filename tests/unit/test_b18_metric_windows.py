"""ETL-B18: the windows step writes metric_windows and metric_baselines (design note §11c).

- B18-2: a stored window equals the sum of its gold days for 7 / 30 / 90, shop and product (the
  R3 freeze rule extended to L3: the shop days through ``stored.day_components``);
- B18-3: a stored baseline equals ``floor_of`` recomputed on the input read back from L3;
- B18-4: a full rebuild twice gives the same rows; a late change of one day rewrites at most n
  window end days per size (and the baselines over D … D+n+depth-1), with the rebuild's values;
- B18-5: the chain's windows step runs it after gold for both platforms with the changed days;
  a catch-up with no rebuilt day writes nothing; a failure is logged and never raised.
Fixtures carry the shape probes' edge cases (2026-12-25): shop days without order data (đơn
NULL), product days without traffic (views NULL), a gap inside the history, a pseudo item.
Synthetic shops and figures only.
"""

from __future__ import annotations

import logging
import time
import uuid
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal as D
from typing import Any

import pytest
from sqlalchemy import select, update

from juli_backend.jobs import metric_windows as mw
from juli_backend.jobs import shop_chain
from juli_backend.models.metric_windows import MetricBaseline, MetricWindow
from juli_backend.models.shopee_metrics import (
    RESIDUAL_ITEM,
    ShopeeProductMetricsDaily,
    ShopeeShopMetricsDaily,
)
from juli_backend.repositories.metric_windows import GOLD_ORDER_TYPE
from juli_backend.services.bottleneck_engine.floors import floor_of
from juli_backend.services.metrics.window_sum import DAY_COMPONENTS, sum_days
from juli_backend.services.shopee_analytics import materialize, stored
from tests.support.builders import make_tenant

START = date(2026, 6, 1)
DAYS = 150
GAP = range(60, 75)  # no gold row at all on these day indexes
ITEMS = ("1001", "1002", RESIDUAL_ITEM)
OLD = datetime(2026, 12, 1, tzinfo=UTC)


async def _shop(session, platform="shopee"):
    _, shop = await make_tenant(session, platform=platform, tiktok_shop_id=None)
    return shop


def _shop_row(shop_id, i: int) -> ShopeeShopMetricsDaily:
    no_orders = i % 9 == 0  # a day without order data (probe: 33 % NULL đơn)
    orders = None if no_orders else 3 + i % 5
    costed = i % 4 != 0
    return ShopeeShopMetricsDaily(
        shop_id=shop_id,
        day=START + timedelta(days=i),
        order_type=GOLD_ORDER_TYPE,
        orders=orders,
        gmv=None if no_orders else D(orders * 150_000),
        views=None if i % 6 == 0 else 2_000 + i,
        product_clicks=None if i % 6 == 0 else 300 + i,
        ads_spend=D(10_000 + i) if i % 2 else None,
        ads_gmv=D(40_000) if i % 2 else None,
        net_revenue_known=D(orders * 130_000) if costed and orders else D(0),
        buyer_paid_known=D(orders * 130_000) if costed and orders else None,
        cogs=D(orders * 60_000) if orders else D(0),
        packaging=D(0),
        fees=D(orders * 12_000) if orders else D(0),
        shipping_net=D(2_000),
        offer_promo=D(5_000),
        offer_voucher=D(0),
        offer_combo=D(0),
        affiliate_commission=D(1_000),
        profit=D(orders * 40_000) if costed and orders else None,
        detail={"known_cost_gmv": str(orders * 140_000)} if costed and orders else {},
        sources={},
        built_at=OLD,
    )


def _product_row(shop_id, i: int, item: str) -> ShopeeProductMetricsDaily:
    k = ITEMS.index(item) + 1
    orders = (i + k) % 4
    return ShopeeProductMetricsDaily(
        shop_id=shop_id,
        day=START + timedelta(days=i),
        order_type=GOLD_ORDER_TYPE,
        item_id=item,
        orders=orders,
        gmv=D(orders * 100_000 * k),
        views=None if (i + k) % 3 == 0 else 500 * k + i,  # probe: 53 % NULL views
        clicks=None if (i + k) % 3 == 0 else 60 * k + i,
        ads_spend=D(3_000) if i % 5 == 0 else None,
        profit=None,
        source="order_lines",
        built_at=OLD,
    )


async def _seed(session, shop_id, days=DAYS) -> None:
    for i in range(days):
        if i in GAP:
            continue
        session.add(_shop_row(shop_id, i))
        for item in ITEMS:
            if item != "1002" or i % 2:  # 1002 sells every other day
                session.add(_product_row(shop_id, i, item))
    await session.flush()


async def _gold(session, shop_id):
    shop = (
        (
            await session.execute(
                select(ShopeeShopMetricsDaily).where(ShopeeShopMetricsDaily.shop_id == shop_id)
            )
        )
        .scalars()
        .all()
    )
    prods = (
        (
            await session.execute(
                select(ShopeeProductMetricsDaily).where(
                    ShopeeProductMetricsDaily.shop_id == shop_id
                )
            )
        )
        .scalars()
        .all()
    )
    return {r.day: r for r in shop}, prods


def _key(row) -> tuple:
    return (row.window_days, row.end_day, row.item_id or "")


async def _windows(session, shop_id) -> dict[tuple, MetricWindow]:
    rows = (
        (await session.execute(select(MetricWindow).where(MetricWindow.shop_id == shop_id)))
        .scalars()
        .all()
    )
    return {_key(r): r for r in rows}


async def _baselines(session, shop_id) -> dict[tuple, MetricBaseline]:
    rows = (
        (await session.execute(select(MetricBaseline).where(MetricBaseline.shop_id == shop_id)))
        .scalars()
        .all()
    )
    return {(*_key(r), r.metric): r for r in rows}


def _values(row, skip=("id", "built_at")) -> tuple:
    return tuple(getattr(row, c.name) for c in row.__table__.columns if c.name not in skip)


# ---- B18-2 ----------------------------------------------------------------------------------
@pytest.mark.parametrize("n", [7, 30, 90])
async def test_a_stored_window_is_the_sum_of_its_gold_days_shop_and_product(session, n):
    shop = await _shop(session)
    await _seed(session, shop.id)
    await mw.rebuild_shop(session, shop.id, "shopee")
    windows = await _windows(session, shop.id)
    shop_days, prods = await _gold(session, shop.id)
    last = START + timedelta(days=DAYS - 1)
    for end in (START + timedelta(days=k) for k in (6, 40, 80, 100, DAYS - 1)):
        span = [end - timedelta(days=j) for j in range(n)]
        want = sum_days([stored.day_components(shop_days[d]) for d in span if d in shop_days])
        row = windows[(n, end, "")]
        for comp in DAY_COMPONENTS:
            assert getattr(row, comp) == want[comp], (n, end, comp)
        views = [shop_days[d].views for d in span if d in shop_days and shop_days[d].orders]
        views = [v for v in views if v is not None]
        assert row.views == (sum(views) if views else None)
        for item in ITEMS:
            lines = [p for p in prods if p.item_id == item and p.day in span]
            got = windows.get((n, end, item))
            if not lines:
                assert got is None
                continue
            assert got.orders == sum(p.orders for p in lines)
            assert got.gmv == sum((p.gmv for p in lines), D(0))
            stated = [p.views for p in lines if p.views is not None]
            assert got.views == (sum(stated) if stated else None)
            assert got.days_with_data == len(lines)
            assert got.profit is None and got.cogs is None  # unknown on product rows: never 0
    assert max(k[1] for k in windows) == last  # end days stop at the newest gold day


async def test_an_end_day_whose_window_holds_no_order_day_has_no_row(session):
    shop = await _shop(session)
    await _seed(session, shop.id)
    await mw.rebuild_shop(session, shop.id, "shopee")
    windows = await _windows(session, shop.id)
    inside_gap = START + timedelta(days=GAP[-1])  # the 7 days before are all in the gap
    assert (7, inside_gap, "") not in windows
    assert (30, inside_gap, "") in windows


# ---- B18-3 ----------------------------------------------------------------------------------
@pytest.mark.parametrize("n", [7, 30, 90])
async def test_a_stored_baseline_equals_floor_of_on_the_input_read_back(session, n):
    shop = await _shop(session)
    await _seed(session, shop.id)
    await mw.rebuild_shop(session, shop.id, "shopee")
    end = START + timedelta(days=DAYS - 1)
    inp = await mw.load_engine_input(session, shop.id, "shopee", n, end)
    rows = await _baselines(session, shop.id)
    for series in (inp.shop, *inp.products):
        for name, cost in (("views", False), ("ctr", False), ("ctor", False), ("ads_ratio", True)):
            fl = floor_of(series, name, inp.params, cost=cost)
            row = rows[(n, end, series.item_id or "", name)]
            if fl is None:
                assert row.baseline is None and row.bound is None
            else:
                assert (row.baseline, row.sigma, row.bound, row.windows_used) == pytest.approx(
                    (fl.baseline, fl.sigma, fl.bound, fl.windows_used)
                )
    assert RESIDUAL_ITEM not in {p.item_id for p in inp.products}
    if n == 7:  # 150 days of history: 12 rolling 7-day windows, a real floor on the shop
        assert rows[(7, end, "", "views")].windows_used >= 6
        assert rows[(7, end, "", "views")].bound is not None


# ---- partial windows at the start of history (round 2) -------------------------------------
async def test_windows_before_the_first_order_day_are_partial_and_gaps_are_not(session):
    """Partial = the window starts before the item's (or the shop row's) first gold day with
    order data. The shop row's day 0 has no order data, so its first order day is day 1; item
    1002 sells from day 1. The gap in the middle (days 60-74) never makes a window partial."""
    shop = await _shop(session)
    await _seed(session, shop.id)
    await mw.rebuild_shop(session, shop.id, "shopee")
    windows = await _windows(session, shop.id)
    first = {"": START + timedelta(days=1), "1001": START, "1002": START + timedelta(days=1)}
    first[RESIDUAL_ITEM] = START
    for (n, end, item), row in windows.items():
        assert row.partial is (end - timedelta(days=n - 1) < first[item]), (n, end, item)
    assert windows[(7, START + timedelta(days=6), "")].partial is True
    assert windows[(7, START + timedelta(days=7), "")].partial is False
    assert windows[(7, START + timedelta(days=6), "1001")].partial is False
    after_gap = START + timedelta(days=GAP[-1] + 3)
    assert windows[(7, after_gap, "")].partial is False  # holds gap days: not partial
    assert windows[(30, START + timedelta(days=GAP[-1]), "")].partial is False


async def test_a_partial_window_is_never_a_baseline_window(session):
    """At the newest day every 90-day baseline window starts before day 1: all partial, so the
    90-day shop baseline uses none of them (before round 2 it used all of them)."""
    shop = await _shop(session)
    await _seed(session, shop.id)
    await mw.rebuild_shop(session, shop.id, "shopee")
    end = START + timedelta(days=DAYS - 1)
    rows = await _baselines(session, shop.id)
    windows = await _windows(session, shop.id)
    stored_90 = [d for d in mw.adapters.baseline_end_days(end, 90) if (90, d, "") in windows]
    assert stored_90 and all(windows[(90, d, "")].partial for d in stored_90)
    views_90 = rows[(90, end, "", "views")]
    assert views_90.windows_used == 0 and views_90.bound is None
    assert views_90.partial_windows == len(stored_90)
    assert views_90.current_partial is False
    inp = await mw.load_engine_input(session, shop.id, "shopee", 90, end)
    assert inp.shop.baseline_windows == ()
    views_7 = rows[(7, end, "", "views")]  # 7-day baselines are whole: nothing left out
    assert views_7.partial_windows == 0 and views_7.windows_used >= 6
    early = rows[(30, START + timedelta(days=10), "", "views")]
    assert early.current_partial is True


async def test_a_late_backfill_before_the_first_day_clears_the_partial_flag(session):
    """Older history arriving later moves the first order day back: the windows holding the
    rebuilt days (gold rebuilds the whole imported range, here the new day and day 0) are
    rewritten and are no longer partial."""
    shop = await _shop(session)
    await _seed(session, shop.id)
    await mw.rebuild_shop(session, shop.id, "shopee")
    end = START + timedelta(days=6)
    assert (await _windows(session, shop.id))[(7, end, "")].partial is True
    row = _shop_row(shop.id, 2)
    row.day = START - timedelta(days=1)
    session.add(row)
    await session.flush()
    await mw.refresh_windows(session, shop.id, "shopee", [START - timedelta(days=1), START])
    session.expunge_all()
    assert (await _windows(session, shop.id))[(7, end, "")].partial is False


# ---- B18-4 ----------------------------------------------------------------------------------
async def test_a_full_rebuild_twice_gives_the_same_rows(session):
    shop = await _shop(session)
    await _seed(session, shop.id)
    await mw.rebuild_shop(session, shop.id, "shopee")
    first_w = {k: _values(r) for k, r in (await _windows(session, shop.id)).items()}
    first_b = {k: _values(r) for k, r in (await _baselines(session, shop.id)).items()}
    session.expunge_all()
    await mw.rebuild_shop(session, shop.id, "shopee")
    assert {k: _values(r) for k, r in (await _windows(session, shop.id)).items()} == first_w
    assert {k: _values(r) for k, r in (await _baselines(session, shop.id)).items()} == first_b
    assert first_w and first_b


async def test_a_late_change_of_one_day_rewrites_at_most_n_end_days_per_size(session):
    shop = await _shop(session)
    await _seed(session, shop.id)
    await mw.rebuild_shop(session, shop.id, "shopee")
    late = START + timedelta(days=20)
    await session.execute(
        update(ShopeeShopMetricsDaily)
        .where(ShopeeShopMetricsDaily.shop_id == shop.id, ShopeeShopMetricsDaily.day == late)
        .values(gmv=D(9_999_000), orders=40)
    )
    session.expunge_all()
    t0 = time.perf_counter()
    report = await mw.refresh_windows(session, shop.id, "shopee", [late])
    one_day = time.perf_counter() - t0
    assert report.window_end_days == {7: 7, 30: 30, 90: 90}
    assert report.baseline_end_days == {7: 91, 30: 109, 90: DAYS - 20}  # 90: capped at last
    refreshed_w = {k: _values(r) for k, r in (await _windows(session, shop.id)).items()}
    refreshed_b = {k: _values(r) for k, r in (await _baselines(session, shop.id)).items()}
    session.expunge_all()
    t0 = time.perf_counter()
    await mw.rebuild_shop(session, shop.id, "shopee")
    full = time.perf_counter() - t0
    assert {k: _values(r) for k, r in (await _windows(session, shop.id)).items()} == refreshed_w
    assert {k: _values(r) for k, r in (await _baselines(session, shop.id)).items()} == refreshed_b
    assert refreshed_w[(7, late, "")][2:] != ()  # the changed day's own window was rewritten
    logging.getLogger(__name__).info("b18 timing one_day=%.3fs full=%.3fs", one_day, full)


def test_the_ranges_match_the_design_note():
    d, first, last = date(2026, 1, 10), date(2025, 1, 1), date(2027, 12, 31)
    for n, reach in ((7, 90), (30, 108), (90, 263)):
        assert mw.window_end_days([d], n, first, last) == [d + timedelta(days=i) for i in range(n)]
        base = mw.baseline_end_days([d], n, first, last)
        assert base[0] == d and base[-1] == d + timedelta(days=reach)
    assert max(len(mw.window_end_days([d], n, first, last)) for n in (7, 30, 90)) == 90


# ---- B18-5: the chain step ------------------------------------------------------------------
class _Factory:
    def __init__(self, session: Any) -> None:
        self.session = session

    def __call__(self) -> _Factory:
        return self

    async def __aenter__(self) -> Any:
        return self.session

    async def __aexit__(self, *exc: Any) -> bool:
        return False


@pytest.mark.parametrize("platform", ["shopee", "tiktok"])
async def test_the_windows_step_writes_the_windows_of_the_days_gold_rebuilt(session, platform):
    shop = await _shop(session, platform)
    await _seed(session, shop.id, days=40)
    ctx = shop_chain.new_context(shop.id, platform)
    ctx["gold_days"] = [(START + timedelta(days=39)).isoformat()]
    await shop_chain.run_step("windows", _Factory(session), ctx, now=datetime.now(UTC))
    windows = await _windows(session, shop.id)
    assert {k[1] for k in windows} == {START + timedelta(days=39)}
    assert {k[0] for k in windows} == {7, 30, 90}
    assert ctx["windows"]["windows"] == len(windows)


async def test_a_catch_up_with_no_rebuilt_day_writes_nothing(session):
    shop = await _shop(session)
    await _seed(session, shop.id, days=40)  # every gold row built at OLD
    ctx = shop_chain.new_context(shop.id, "shopee", mode=shop_chain.MODE_CATCHUP)
    ctx["gold_started_at"] = datetime(2026, 12, 20, tzinfo=UTC).isoformat()
    await shop_chain.run_step("windows", _Factory(session), ctx, now=datetime.now(UTC))
    assert await _windows(session, shop.id) == {}
    assert await _baselines(session, shop.id) == {}


async def test_a_catch_up_takes_the_days_gold_rebuilt_after_its_start(session):
    shop = await _shop(session)
    await _seed(session, shop.id, days=40)
    rebuilt = START + timedelta(days=30)
    await session.execute(
        update(ShopeeShopMetricsDaily)
        .where(ShopeeShopMetricsDaily.shop_id == shop.id, ShopeeShopMetricsDaily.day == rebuilt)
        .values(built_at=datetime(2026, 12, 21, tzinfo=UTC))
    )
    ctx = shop_chain.new_context(shop.id, "shopee", mode=shop_chain.MODE_CATCHUP)
    ctx["gold_started_at"] = datetime(2026, 12, 20, tzinfo=UTC).isoformat()
    await shop_chain.run_step("windows", _Factory(session), ctx, now=datetime.now(UTC))
    ends = {k[1] for k in await _windows(session, shop.id)}
    assert ends == {rebuilt + timedelta(days=i) for i in range(10)}  # capped at the last day


async def test_a_windows_failure_is_logged_and_the_chain_goes_on(session, monkeypatch, caplog):
    async def boom(*a, **k):
        raise RuntimeError("synthetic failure")

    monkeypatch.setattr(mw, "refresh_windows", boom)
    shop = await _shop(session, "tiktok")
    ctx = shop_chain.new_context(shop.id, "tiktok")
    ctx["gold_days"] = [START.isoformat()]
    with caplog.at_level(logging.ERROR):
        out = await shop_chain.run_step("windows", _Factory(session), ctx, now=datetime.now(UTC))
    assert out is ctx and "windows" in out["steps"]
    assert any("shop_chain_metric_windows_failed" in r.getMessage() for r in caplog.records)
    assert "synthetic failure" not in caplog.text  # type and frames only, never the message


# ---- the changed days reach the step ---------------------------------------------------------
async def test_after_ingest_returns_the_days_it_rebuilt(session):
    shop = await _shop(session)
    end = date(2026, 12, 10)
    got = await materialize.after_ingest(
        session, shop.id, platform="shopee", dataset="traffic_overview",
        start=end - timedelta(days=1), end=end,
    )  # fmt: skip
    assert got == [end - timedelta(days=1), end]
    assert (
        await materialize.after_ingest(
            session, shop.id, platform="lazada", dataset="traffic_overview", start=end, end=end
        )
        == []
    )
    assert (
        await materialize.after_ingest(
            session,
            shop.id,
            platform="shopee",
            dataset="shop_overview_period",
            start=end,
            end=end,
        )  # fmt: skip
        == []
    )


async def test_a_failed_rebuild_returns_no_day(session, monkeypatch):
    async def boom(*a, **k):
        raise RuntimeError("derived table down")

    monkeypatch.setattr(materialize, "rebuild_days", boom)
    shop = await _shop(session)
    got = await materialize.after_ingest(
        session, shop.id, platform="shopee", dataset="traffic_overview",
        start=date(2026, 12, 10), end=date(2026, 12, 10),
    )  # fmt: skip
    assert got == []


async def test_apply_gold_collects_the_rebuilt_days_and_the_gold_step_hands_them_on(
    session, monkeypatch
):
    from juli_backend.services.ingest.events import ShopIngested

    calls: list[list[date]] = []

    async def fake_rebuild(_session, _shop_id, days):
        calls.append(sorted(days))
        return len(calls[-1])

    monkeypatch.setattr(materialize, "rebuild_days", fake_rebuild)
    shop_id = uuid.uuid4()
    a, b = date(2026, 12, 1), date(2026, 12, 3)
    evs = [
        ShopIngested(shop_id=shop_id, platform="shopee", dataset="traffic_overview",
                     start=a, end=a, changed=True),
        ShopIngested(shop_id=shop_id, platform="shopee", dataset="shop_overview",
                     start=b, end=b, changed=True),
    ]  # fmt: skip
    rebuilt: set[date] = set()
    assert await shop_chain.apply_gold(session, shop_id, evs + evs, rebuilt) == 1  # one gold run
    assert rebuilt == {a, b} and calls == [[a, b]]  # EG-6: one rebuild of the union


async def test_a_dry_run_rebuild_counts_the_rows_and_writes_nothing(session):
    shop = await _shop(session)
    await _seed(session, shop.id, days=60)
    dry = await mw.rebuild_shop(session, shop.id, "shopee", dry_run=True)
    assert await _windows(session, shop.id) == {} and await _baselines(session, shop.id) == {}
    real = await mw.rebuild_shop(session, shop.id, "shopee")
    assert dry.as_json() == real.as_json() and dry.windows > 0
    assert len(await _windows(session, shop.id)) == real.windows
    assert len(await _baselines(session, shop.id)) == real.baselines


# ---- producer side of the adapter's ads_read (capabilities, not a platform name) ------------
async def test_the_job_reads_ads_only_where_capabilities_say_the_seller_centre_is_read(session):
    shop = await _shop(session)
    await _seed(session, shop.id)
    await mw.rebuild_shop(session, shop.id, "shopee")
    end = START + timedelta(days=DAYS - 1)
    shopee = await mw.load_engine_input(session, shop.id, "shopee", 30, end)
    tiktok = await mw.load_engine_input(session, shop.id, "tiktok", 30, end)
    assert shopee.shop.window.ads_spend is not None  # the seed states ads spend
    assert tiktok.shop.window.ads_spend is None  # open-API platform: no ads read (D393)
    assert shopee.shop.window.views == tiktok.shop.window.views  # same stored window otherwise
