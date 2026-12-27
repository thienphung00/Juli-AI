"""Batch 6 t6-x1: TikTok follows the same backend rules as Shopee (D356, D358).

B6-1 one ads gate (``ads_gate`` on the registry), B6-2 unsettled fee estimate from the shop's own
settled orders, B6-3 registry sources and AOV, B6-4 capability, B6-8 headline fallback, B6-10
Shopee rows unchanged. Fixtures hold no client data (synthetic ids and amounts).
"""

from __future__ import annotations

import hashlib
import json
import uuid
from datetime import date, datetime, timedelta
from decimal import Decimal
from types import SimpleNamespace

from sqlalchemy import select

from juli_backend.models.shopee_metrics import ShopeeShopMetricsDaily
from juli_backend.models.shopee_profit import ShopeeOrderIncome, ShopeeOrderLine
from juli_backend.services.capabilities.registry import Route, can
from juli_backend.services.metrics.registry import (
    TIKTOK_SOURCES,
    Platform,
    source_for,
)
from juli_backend.services.metrics.window_sum import GATE_DAY_COMPONENTS
from juli_backend.services.shopee_analytics import (
    ads_gate,
    channel_split,
    loaders,
    materialize,
    service,
    tiktok_days,
)
from juli_backend.services.shopee_analytics.windows import Window
from juli_backend.services.shopee_profit import settled_fee_rates as sfr
from tests.support.builders import make_shop, make_user

DAY = date(2026, 11, 10)
FIRST = date(2026, 10, 20)

# ---------------------------------------------------------------- pure: the learner (B6-2)


def _orders(n, *, fixed="0.10", payment="0.05", base=100_000, start=FIRST):
    return [
        (
            start + timedelta(days=i),
            {
                sfr.FEE_FIXED: Decimal(base) * Decimal(fixed),
                sfr.FEE_PAYMENT: Decimal(base) * Decimal(payment),
            },
            Decimal(base),
        )
        for i in range(n)
    ]


def test_rates_are_the_fee_over_the_base_of_the_shops_settled_orders():
    got = sfr.learn(_orders(6))
    assert got.rates == {sfr.FEE_FIXED: Decimal("0.1000"), sfr.FEE_PAYMENT: Decimal("0.0500")}
    assert got.stamp == f"{sfr.FEE_FIXED}=0.1000;{sfr.FEE_PAYMENT}=0.0500"
    assert [c["rate"] for c in got.components()] == ["0.1000", "0.0500"]


def test_too_few_settled_orders_learn_nothing_and_the_stamp_is_none():
    got = sfr.learn(_orders(4))
    assert got.empty and got.stamp == "none" and got.components() == ()


def test_a_negative_or_unstated_fee_is_never_a_rate():
    rows = _orders(6, fixed="-0.1")
    rows = [(d, {**f, sfr.FEE_PAYMENT: None}, b) for d, f, b in rows]
    got = sfr.learn(rows)
    assert got.rates == {}
    assert got.stamp == "none"
    assert got.components() == ()


def test_the_newest_settlements_weigh_most():
    old = _orders(6, fixed="0.20", start=FIRST)
    new = _orders(6, fixed="0.10", start=FIRST + timedelta(days=60))
    assert sfr.learn(old + new).rates[sfr.FEE_FIXED] < Decimal("0.11")


# ---------------------------------------------------------------- pure: registry, gate, capability


def test_tiktok_has_a_registry_source_for_every_metric_it_supplies_and_none_for_ads():
    for metric_id, spec in TIKTOK_SOURCES.items():
        assert source_for(metric_id, Platform.tiktok) == spec
    assert source_for("gmv", Platform.tiktok).dataset == "analytics_performance_intervals"
    assert source_for("roas", Platform.tiktok) is None, "TikTok supplies no ads report"
    assert source_for("gmv", Platform.shopee).dataset == "shop_overview", "Shopee's is unchanged"


def test_unsettled_orders_is_read_from_the_tiktok_api():
    assert can("tiktok", "unsettled_orders").route is Route.api
    assert can("shopee", "unsettled_orders").route is Route.connector


def _rows():
    return SimpleNamespace(
        shop={"detail": {}, "profit": Decimal(5), "margin_profit": Decimal(1), "ads_spend": None},
        products=[{"profit": Decimal(3)}],
        sources=[{"profit": Decimal(2)}],
    )


def test_the_stored_profit_gate_is_the_one_in_ads_gate(monkeypatch):
    seen: list[str] = []
    real = ads_gate.ads_unknown
    monkeypatch.setattr(
        ads_gate, "ads_unknown", lambda platform: (seen.append(platform), real(platform))[1]
    )
    gated = tiktok_days.without_ads_profit(_rows(), "tiktok")
    assert seen == ["tiktok"]
    assert gated.shop["profit"] is None and gated.products[0]["profit"] is None
    assert gated.shop["detail"][tiktok_days.PROFIT_REASON_KEY] == "ads_scope_missing"
    assert gated.shop["detail"]["profit_before_ads"] == "5"


def test_a_platform_with_ads_keeps_its_profit_whatever_the_day_row_says():
    kept = tiktok_days.without_ads_profit(_rows(), "shopee")
    assert kept.shop["profit"] == Decimal(5) and kept.products[0]["profit"] == Decimal(3)


def test_the_stored_aov_is_the_registrys_at_two_places():
    assert tiktok_days._stored_aov(Decimal(950_000), 7) == Decimal("135714.29")
    assert tiktok_days._stored_aov(Decimal(0), 0) is None


# ---------------------------------------------------------------- database: unsettled TikTok order


def _line(shop_id, n, day, *, platform="tiktok", item="p1", status="delivered", deal=100_000):
    when = datetime.combine(day, datetime.min.time()).replace(hour=10, minute=n % 60)
    return ShopeeOrderLine(
        id=uuid.uuid4(),
        shop_id=shop_id,
        platform=platform,
        order_ref=f"{n:032x}",
        line_no=0,
        ordered_at=when,
        paid_at=when,
        status=status,
        item_id=item,
        variation_id="",
        qty=1,
        original_price=Decimal(deal),
        deal_price=Decimal(deal),
        source="api",
        source_version="test",
    )


def _settlement(shop_id, n, day, *, platform="tiktok", price=100_000, fixed=10_000, payment=5_000):
    return ShopeeOrderIncome(
        id=uuid.uuid4(),
        shop_id=shop_id,
        platform=platform,
        order_ref=f"{n:032x}",
        ordered_on=day,
        paid_on=day,
        payout=Decimal(price - fixed - payment),
        product_price=Decimal(price),
        fee_fixed=Decimal(fixed),
        fee_payment=Decimal(payment),
        source="api",
        source_rank=1,
        source_version="test",
    )


async def _tiktok_shop(session, *, settled: int):
    shop = await make_shop(session, await make_user(session), platform="tiktok")
    for i in range(settled):
        day = FIRST + timedelta(days=i)
        session.add_all([_line(shop.id, i + 1, day), _settlement(shop.id, i + 1, day)])
    session.add(_line(shop.id, 900, DAY))  # delivered, no settlement yet
    await session.flush()
    return shop


async def _day(session, shop_id, day):
    found = await session.execute(
        select(ShopeeShopMetricsDaily).where(
            ShopeeShopMetricsDaily.shop_id == shop_id, ShopeeShopMetricsDaily.day == day
        ),
        execution_options={"populate_existing": True},
    )
    return found.scalar_one()


def _before_ads(row):
    value = row.detail.get("profit_before_ads")
    return None if value is None else Decimal(value)


async def test_an_unsettled_order_gets_a_fee_estimate_from_the_shops_learned_rates(session):
    shop = await _tiktok_shop(session, settled=6)
    await materialize.rebuild_days(session, shop.id, [DAY])
    row = await _day(session, shop.id, DAY)
    learned = sfr.learn(_orders(6))
    assert row.detail[materialize.FEE_RATE_KEY] == learned.stamp
    assert _before_ads(row) is not None, "the unsettled order no longer blanks the day"
    # the same order, settled at the learned rates, gives the same before-ads profit
    session.add(_settlement(shop.id, 900, DAY))
    await session.flush()
    await materialize.rebuild_days(session, shop.id, [DAY])
    settled = await _day(session, shop.id, DAY)
    assert _before_ads(settled) == _before_ads(row)
    assert materialize.FEE_RATE_KEY not in settled.detail, "no unsettled order, no stamp"


async def test_with_no_learned_rate_the_unsettled_day_is_unknown_never_guessed(session):
    shop = await _tiktok_shop(session, settled=2)
    await materialize.rebuild_days(session, shop.id, [DAY])
    row = await _day(session, shop.id, DAY)
    assert _before_ads(row) is None and row.profit is None
    assert row.detail[materialize.FEE_RATE_KEY] == "none"


async def test_a_new_settlement_moving_the_rate_makes_the_stamped_day_stale(session):
    shop = await _tiktok_shop(session, settled=2)
    await materialize.rebuild_days(session, shop.id, [DAY])
    assert await materialize.rate_stale_days(session, shop.id) == []
    for i in range(2, 7):  # five more settled orders: the rates are learned now
        day = FIRST + timedelta(days=i)
        session.add_all([_line(shop.id, i + 1, day), _settlement(shop.id, i + 1, day)])
    await session.flush()
    assert await materialize.rate_stale_days(session, shop.id) == [DAY]
    assert DAY in await materialize.outdated_days(session, shop.id)


async def test_the_profit_stays_a_dash_without_the_ads_scope(session):
    shop = await _tiktok_shop(session, settled=6)
    await materialize.rebuild_days(session, shop.id, [DAY, FIRST])
    for day in (DAY, FIRST):
        row = await _day(session, shop.id, day)
        assert row.profit is None and row.margin_profit is None
        assert row.detail[tiktok_days.PROFIT_REASON_KEY] == "ads_scope_missing"


async def test_a_day_without_an_analytics_row_reads_like_a_shopee_day_without_a_shop_total(
    session,
):
    shop = await _tiktok_shop(session, settled=2)
    await materialize.rebuild_days(session, shop.id, [DAY])
    row = await _day(session, shop.id, DAY)
    assert row.gmv == Decimal(100_000) and row.orders == 1 and not row.complete
    assert row.sources["gmv"] == "order_lines" and row.sources["orders"] == "order_lines"


async def test_the_live_context_carries_the_same_learned_rates_as_the_rebuild(session):
    shop = await _tiktok_shop(session, settled=6)
    ctx = await loaders.load_context(session, shop.id)
    learned = sfr.learn(_orders(6))
    assert ctx.settled_stamp == learned.stamp == ctx.fee_stamp
    assert [r.components for r in ctx.formula_rows] == [learned.components()]
    none = await loaders.load_context(session, (await _tiktok_shop(session, settled=2)).id)
    assert none.settled_stamp == "none" and none.formula_rows == []


async def test_the_stored_and_the_live_tiktok_profit_of_a_day_are_equal(session):
    shop = await _tiktok_shop(session, settled=6)
    await materialize.rebuild_days(session, shop.id, [DAY])
    stored = _before_ads(await _day(session, shop.id, DAY))
    ctx = await loaders.load_context(session, shop.id)
    live = await service.load_view(session, shop.id, ctx, Window(DAY, DAY))
    assert stored is not None and live.profit.profit == stored


# ---------------------------------------------------------------- B6-10: Shopee rows unchanged

#: sha256 of the Shopee fixture's stored day rows (below), taken on the deploy tip 007facfa
#: re-pinned on batch-1208-b7 (7-C C1): the shop day now writes the nine ladder columns
#: re-pinned on owner-screen-1226 (ROWS_VERSION 23, D696 rule 9): `affiliate_gmv` is the flagged
#: lines' GMV, so a day whose lines carry no flag stores 0.00 (was NULL: the traffic report the
#: fixture lacks); no other column moved
#: re-pinned on batch-1227 (ROWS_VERSION 24, D747): a day stores the gate's four line figures
#: (``detail.delivered_line_net``, ``completeness_*``); with them left out the digest is the
#: previous pin below, so nothing else moved
SHOPEE_ROWS_DIGEST = "8f4701e5fd5a3c519755e2c5df24cd3cdbd725a9770d100718ed757918483f1c"
PREVIOUS_ROWS_DIGEST = "1e7da306b65f0ba170706844965c254ce8fcc2725634a456f7a941746e652bcf"


def _digest(rows, drop_detail: frozenset[str] = frozenset()) -> str:
    skip = {"id", "built_at", "shop_id"}
    out = []
    for r in sorted(rows, key=lambda r: r.day):
        cols = {c.name: getattr(r, c.name) for c in r.__table__.columns if c.name not in skip}
        cols["detail"] = {
            k: v
            for k, v in (cols["detail"] or {}).items()
            if k != "rows_v" and k not in drop_detail
        }
        out.append(cols)
    return hashlib.sha256(json.dumps(out, sort_keys=True, default=str).encode()).hexdigest()


async def test_shopee_stored_rows_are_byte_identical_to_the_deploy_tip(session):
    shop = await make_shop(session, await make_user(session), platform="shopee")
    for i in range(6):
        day = FIRST + timedelta(days=i)
        session.add_all(
            [
                _line(shop.id, i + 1, day, platform="shopee"),
                _settlement(shop.id, i + 1, day, platform="shopee"),
            ]
        )
    session.add(_line(shop.id, 900, DAY, platform="shopee"))  # an unsettled Shopee order
    await session.flush()
    days = [FIRST + timedelta(days=i) for i in range(6)] + [DAY]
    await materialize.rebuild_days(session, shop.id, days)
    rows = [await _day(session, shop.id, d) for d in days]
    assert len(rows) == len(days)
    assert _digest(rows) == SHOPEE_ROWS_DIGEST
    gate_keys = frozenset(GATE_DAY_COMPONENTS)  # the only keys version 24 added
    assert _digest(rows, gate_keys) == PREVIOUS_ROWS_DIGEST


def test_the_old_rows_version_is_outdated_so_the_re_pin_is_proven():
    assert materialize.ROWS_VERSION == 24  # D490 (20), G3 (21), ETL-B8 (22), §6.7 (23), D747
    old = {materialize.ROWS_VERSION_KEY: 20}
    assert materialize._is_outdated(old, "none")
    assert materialize._is_outdated({materialize.ROWS_VERSION_KEY: 21}, "none")  # ETL-B8, D663
    assert materialize._is_outdated({materialize.ROWS_VERSION_KEY: 22}, "none")  # §6.7 channels
    assert materialize._is_outdated({materialize.ROWS_VERSION_KEY: 23}, "none")  # D747 gate keys
    assert not materialize._is_outdated({materialize.ROWS_VERSION_KEY: 24}, "none")


async def test_the_stored_and_the_live_profit_of_a_no_rate_day_are_both_unknown(session):
    shop = await _tiktok_shop(session, settled=2)
    await materialize.rebuild_days(session, shop.id, [DAY])
    assert _before_ads(await _day(session, shop.id, DAY)) is None
    ctx = await loaders.load_context(session, shop.id)
    live = await service.load_view(session, shop.id, ctx, Window(DAY, DAY))
    assert live.profit.profit is None and live.profit.covered_margin_profit is None
    assert live.profit.products and all(
        pp.profit is None and pp.margin_pct is None for pp in live.profit.products.values()
    )
    # F6: the contribution side is unknown too, and so is the break-even ROAS read from it
    assert live.profit.contribution is None
    assert live.profit.break_even_roas is None
    assert all(
        pp.contribution is None and pp.break_even_roas is None
        for pp in live.profit.products.values()
    )


# ---------------------------------------------------------------- round 5: F1, F4, F5


def test_a_platform_without_the_ads_scope_has_no_profit_split():
    assert channel_split.has_profit("shopee") is True
    assert channel_split.has_profit("tiktok") is False


async def test_the_channel_split_shows_a_dash_for_tiktok_profit(session):
    shop = await _tiktok_shop(session, settled=6)
    days = [FIRST + timedelta(days=i) for i in range(6)] + [DAY]
    await materialize.rebuild_days(session, shop.id, days)
    body = await channel_split.channel_split(
        session, shop.id, period="custom", start=FIRST, end=DAY, platform="tiktok"
    )
    assert body.get("profit_split") is None


def test_a_rate_is_rounded_to_the_shopee_item_rate_step():
    # 10.2 % and 10.1 % round to the same half point: the stamp does not move
    a = sfr.learn(_orders(6, fixed="0.102"))
    b = sfr.learn(_orders(6, fixed="0.101"))
    assert a.rates[sfr.FEE_FIXED] == b.rates[sfr.FEE_FIXED] == Decimal("0.1000")
    assert a.stamp == b.stamp
    moved = sfr.learn(_orders(6, fixed="0.108"))
    assert moved.rates[sfr.FEE_FIXED] == Decimal("0.1100") and moved.stamp != a.stamp


async def test_a_cancelled_line_is_not_in_the_rate_base(session):
    shop = await _tiktok_shop(session, settled=6)
    for i in range(6):  # a cancelled second line on each settled order
        extra = _line(shop.id, i + 1, FIRST + timedelta(days=i), status="cancelled")
        extra.line_no = 1
        session.add(extra)
    await session.flush()
    learned = await sfr.load(session, shop.id, "tiktok")
    assert learned.rates[sfr.FEE_FIXED] == Decimal("0.1000")


def test_the_diagnosis_channel_ratios_are_read_from_the_registry():
    from juli_backend.services.shop_diagnosis.channels import Counts

    c = Counts(
        impressions=1000.0,
        clicks=50.0,
        add_to_cart=10.0,
        sku_orders=5.0,
        gmv=500_000.0,
        orders=4.0,
        items_sold=8.0,
        refunds=0.0,
    )
    assert c.ctr == 0.05 and c.ctor == 0.1 and c.aov == 100_000.0
    src = (
        __import__("pathlib")
        .Path(__file__)
        .parents[2]
        .joinpath("backend/src/juli_backend/services/shop_diagnosis/channels.py")
        .read_text()
    )
    for hand in ("_ratio(self.clicks", "_ratio(self.sku_orders, self.clicks", "_ratio(self.gmv"):
        assert hand not in src
