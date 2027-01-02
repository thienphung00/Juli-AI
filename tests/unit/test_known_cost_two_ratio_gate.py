"""GAP-known-cost-gmv-above-gmv (D747): the R1 profit gate is two ratios on the order lines, not
known-cost GMV over Seller Centre's headline.

- cost coverage = known-cost GMV / shop GMV (the shipped known share, #112 3a), rule >= 70 %;
  no shop GMV withholds (S1 under D684, 2027-01-02);
- line completeness = kept lines / (headline GMV - cancelled GMV) over the days whose headline is
  an independent total (``shop_totals``), floor 95 %, no ceiling on the coverage;
- a window with no such day keeps today's shipped rule, the 70-100 % band on the coverage.
A window whose days lack the line figures (rows before ROWS_VERSION 24) keeps today's rule.
Synthetic amounts only."""

from __future__ import annotations

from datetime import date, timedelta
from decimal import Decimal

import pytest

from juli_backend.services.metrics.window_sum import GATE_DAY_COMPONENTS, sum_days
from juli_backend.services.shopee_analytics import shared
from juli_backend.services.shopee_analytics.default_period import pick_window
from juli_backend.services.shopee_analytics.gold_window import gold_reliability, on_gold_days
from juli_backend.services.shopee_analytics.materialize import ROWS_VERSION
from juli_backend.services.shopee_profit.order_profit import OrderStatus
from juli_backend.services.shopee_profit.shop_profit import (
    MIN_LINE_COMPLETENESS_PCT,
    AdCampaign,
    day_completeness,
    gate_profit,
    known_cost_profit,
    profit_reliability,
    shop_profit,
)
from tests.unit.test_c1_in_transit_ads import ZERO, _pair
from tests.unit.test_dash_reliability import _view

D = Decimal
IN_TRANSIT = OrderStatus.IN_TRANSIT


def _kp(pairs, headline, **kw):
    sp = shop_profit(pairs, campaigns=[AdCampaign("c", ZERO)], product_ad_spend={})
    return known_cost_profit(sp, pairs, None if headline is None else D(headline), **kw)


def _shown(pairs, headline, **kw) -> bool:
    return gate_profit(_kp(pairs, headline, **kw)).profit is not None


def _known(order, value, day=4):
    return _pair(order, value, day, value // 4)


# -- red on the base: the three shapes the old ratio got wrong ---------------------------------


def test_a_lines_above_the_headline_show_profit():
    """(a) 25/11 shape: known = delivered = kept = 863,400, headline 763,400 (today: 113 %,
    withheld)."""
    pairs = [_known("o1", 863_400)]
    kp = _kp(pairs, 763_400)
    assert kp.gmv_share_pct == D("113.1")  # the figure keeps known / headline
    assert gate_profit(kp).profit is not None and not gate_profit(kp).withheld


def test_b_headline_below_kept_lines_never_withholds_on_a_ratio_above_100():
    """(b) every cost known, the headline anywhere below the lines: shown."""
    pairs = [_known("o1", 400_000), _known("o2", 400_000)]
    for headline in (800_000, 700_000, 400_000, 300_000):
        assert _shown(pairs, headline) is True, headline


def test_c_completeness_between_90_and_95_is_withheld_at_the_one_constant():
    assert MIN_LINE_COMPLETENESS_PCT == D("95")
    for kept, shown in ((93_000, False), (94_900, False), (95_000, True), (100_000, True)):
        assert _shown([_known("o1", kept)], 100_000) is shown, kept


# -- green guards -------------------------------------------------------------------------------


def test_missing_lines_withhold():
    assert _shown([_known("o1", 500_000)], 1_000_000) is False  # kept = 50 % of the headline


def test_low_cost_coverage_withholds():
    pairs = [_known("o1", 60_000), _pair("o2", 40_000, 4)]  # o2 delivered, cost unknown
    kp = _kp(pairs, 100_000)
    assert kp.reliability.cost_coverage_pct == D("60.0")
    assert kp.reliability.line_completeness_pct == D("100.0")
    assert not gate_profit(kp).profit and gate_profit(kp).withheld


def test_the_coverage_is_the_known_share_of_the_shop_gmv_not_of_the_delivered_lines():
    """S1 under D684 (2027-01-02): no decision made the denominator delivered-only; undelivered
    orders in the shop GMV lower the coverage."""
    base = [_known("o1", 80_000), _pair("o2", 20_000, 4)]  # 80 % of 100,000 known
    moving = [*base, _pair("o3", 500_000, 5, status=IN_TRANSIT)]
    assert _kp(base, 100_000).reliability.cost_coverage_pct == D("80.0")
    shown = _kp(moving, 600_000)
    assert shown.reliability.cost_coverage_pct == D("13.3")  # in transit: not known yet
    assert gate_profit(shown).profit is None


def test_the_x_percent_gmv_figure_is_known_over_headline():
    pairs = [_known("o1", 600_000), _pair("o2", 100_000, 4)]
    kp = _kp(pairs, 800_000)
    assert kp.gmv_share_pct == D("75.0") and kp.label.endswith("75,0 % GMV")
    # the gold path keeps the same figure: known_cost_gmv / headline
    gold = {"known_cost_gmv": D(600_000), "profit": D(1)}
    assert on_gold_days(kp, gold, D(800_000)).gmv_share_pct == D("75.0")


# -- the fallback: rows before ROWS_VERSION 24 ---------------------------------------------------


@pytest.mark.parametrize(("known", "shown"), [(850_000, True), (1_130_000, False)])
def test_fallback_without_the_new_keys_is_todays_rule(known, shown):
    kp = _kp([_known("o1", 1_000_000)], 1_000_000)
    gold = {"known_cost_gmv": D(known), "profit": D(5_000)}  # no delivered / completeness keys
    on_gold = on_gold_days(kp, gold, D(1_000_000))
    assert on_gold.reliability is None
    assert (gate_profit(on_gold).profit is not None) is shown


def test_a_window_holding_one_old_day_has_no_line_figures():
    new = {"orders": D(1), "delivered_line_net": D(10), "completeness_kept_net": D(10),
           "completeness_base": D(10), "completeness_days": D(1)}  # fmt: skip
    old = {"orders": D(1)}
    assert sum_days([new, new])["delivered_line_net"] == D(20)
    assert all(sum_days([new, old])[c] is None for c in GATE_DAY_COMPONENTS)
    assert gold_reliability(sum_days([new, old]), D(20)) is None


def test_the_rows_version_is_24():
    assert ROWS_VERSION == 24


# -- one fixture, three readers (+ Chat) -----------------------------------------------------------


@pytest.mark.parametrize(
    ("known", "headline", "shown"), [(863_400, 763_400, True), (500_000, 1_000_000, False)]
)
def test_screen_export_and_chat_agree(known, headline, shown):
    from juli_backend.domains.exports.services import profit_bridge

    view = _view(known, headline)
    screen = shared.shop_profit_of(view)  # Tổng quan kpis; Chat's reads (analytics_agent
    # data_service ads_period_figures / cards_service) call this same function
    assert (screen.profit is not None) is shown and screen.withheld is (not shown)
    assert (shared.shop_profit_fields(view)["profit"] is not None) is shown
    assert (profit_bridge.profit_bridge(view).profit is not None) is shown  # export Tổng quan


# -- D747 amendment: completeness only on checkable days -----------------------------------------


def test_line_headline_window_with_cancelled_orders_passes():
    """A headline built from the order lines keeps 9 % cancelled orders the kept lines leave
    out: lines vs themselves is not missing data."""
    pairs = [_known("o1", 91_000), _pair("o2", 9_000, 4, status=OrderStatus.CANCELLED)]
    kp = _kp(pairs, 100_000, headline_checkable=False)
    assert kp.reliability.checkable_days == 0 and kp.reliability.passes
    assert gate_profit(kp).profit is not None
    # the same lines against an independent total of 100,000 would be 91 % complete
    assert not _shown(pairs, 100_000, headline_checkable=True)


def test_shop_totals_window_with_lines_at_half_the_headline_fails():
    kp = _kp([_known("o1", 50_000)], 100_000, headline_checkable=True)
    assert kp.reliability.checkable_days == 1
    assert kp.reliability.line_completeness_pct == D("50.0") and not kp.reliability.passes


def test_mixed_window_is_judged_on_its_shop_totals_days_only():
    def day(kept, base, checkable):
        return {"orders": D(1), "known_cost_gmv": D(100), "delivered_line_net": D(100),
                "completeness_kept_net": D(kept), "completeness_base": D(base),
                "completeness_days": D(checkable)}  # fmt: skip

    line_day = day(0, 0, 0)  # order-lines headline: out of both terms
    ok = gold_reliability(sum_days([day(100, 100, 1), line_day, line_day]), D(300))
    assert ok is not None and ok.passes and ok.checkable_days == 1
    assert ok.line_completeness_pct == D("100.0")  # not diluted by the line-headline days
    bad = gold_reliability(sum_days([day(50, 100, 1), line_day, line_day]), D(300))
    assert bad is not None and not bad.passes and bad.line_completeness_pct == D("50.0")


@pytest.mark.parametrize(
    ("known", "passes"),
    [(D(51), False), (D(69), False), (D(72), True), (D(100), True), (D(113), False)],
)
def test_zero_checkable_days_keeps_the_shipped_band(known, passes):
    """Nothing independent to judge completeness on (D747: only days with an independent
    headline): today's shipped rule, the 70-100 % band on the known share, decides."""
    r = profit_reliability(known, D(100), kept_net=ZERO, base=ZERO, checkable_days=0)
    assert (r.passes, r.line_completeness_pct, r.checkable_days) == (passes, None, 0)


def test_an_order_lines_window_below_70_percent_is_withheld_and_above_is_shown():
    """Client shop A's shape (synthetic): an order-lines headline, no checkable day; 51 % known
    withholds, 72 % shows, as today."""
    low = [_known("o1", 51_000), _pair("o2", 49_000, 4, status=IN_TRANSIT)]
    assert _shown(low, 100_000, headline_checkable=False) is False
    high = [_known("o1", 72_000), _pair("o2", 28_000, 4, status=IN_TRANSIT)]
    assert _shown(high, 100_000, headline_checkable=False) is True


def test_a_known_share_below_70_on_a_checkable_window_is_withheld():
    pairs = [_known("o1", 65_000), _pair("o2", 35_000, 4, status=IN_TRANSIT)]
    kp = _kp(pairs, 100_000, headline_checkable=True, cancelled_gmv=ZERO)
    assert kp.reliability.checkable_days == 1
    assert kp.reliability.line_completeness_pct == D("100.0")  # every line is there
    assert kp.reliability.cost_coverage_pct == D("65.0") and gate_profit(kp).profit is None


def test_no_shop_gmv_is_withheld():
    kp = _kp([_known("o1", 100_000)], None)
    assert kp.reliability.cost_coverage_pct is None and not kp.reliability.passes
    assert gate_profit(kp).profit is None
    r = profit_reliability(D(100), None, kept_net=D(100), base=D(100), checkable_days=1)
    assert not r.passes


def test_day_completeness_terms():
    pairs = [_known("o1", 80_000), _pair("o2", 20_000, 4, status=IN_TRANSIT)]
    got = day_completeness(pairs, checkable=True, headline_gmv=D(130_000), cancelled_gmv=D(10_000))
    assert got == (D(100_000), D(120_000), 1)
    for kw in (
        {"checkable": False, "headline_gmv": D(1)},
        {"checkable": True, "headline_gmv": None},
    ):
        assert day_completeness(pairs, cancelled_gmv=None, **kw) == (ZERO, ZERO, 0)


# -- the default period reads the same gate ---------------------------------------------------


def test_default_period_uses_the_two_ratio_gate_with_fallback():
    anchor = date(2026, 10, 31)
    days = {anchor - timedelta(days=i): (D(100), D(113)) for i in range(30)}  # known / GMV 113 %
    gates = {d: (D(113), D(113), D(100), D(1)) for d in days}  # lines complete, coverage 100 %
    assert pick_window(anchor, days, gates=gates).passed  # today's rule would say no
    assert not pick_window(anchor, days).passed  # no line figures: today's rule
    old = {**gates, anchor: None}  # one day built before ROWS_VERSION 24: fallback for the window
    assert pick_window(anchor, days, gates=old, max_back=0).passed is False


# -- verifier findings F1 / F3: the cancelled total must be stated; the real day writer -----------


def test_a_day_with_no_stated_cancelled_total_is_not_checkable():
    """F1: kept lines already leave cancelled orders out, so an unstated cancelled total would
    read the cancelled share (here 8 %) as missing lines: the day is out of both terms."""
    pairs = [_known("o1", 92_000), _pair("o2", 8_000, 4, status=OrderStatus.CANCELLED)]
    assert day_completeness(pairs, checkable=True, headline_gmv=D(100_000), cancelled_gmv=None) == (
        ZERO,
        ZERO,
        0,
    )
    stated = day_completeness(
        pairs, checkable=True, headline_gmv=D(100_000), cancelled_gmv=D(8_000)
    )
    assert stated == (D(92_000), D(92_000), 1)  # a stated cancelled total: 100 % complete
    # and a stated 0 stays checkable (nothing cancelled)
    zero = day_completeness(pairs, checkable=True, headline_gmv=D(100_000), cancelled_gmv=ZERO)
    assert zero == (D(92_000), D(100_000), 1)


def test_live_window_with_unstated_cancelled_total_passes_instead_of_a_false_withhold():
    pairs = [_known("o1", 92_000), _pair("o2", 8_000, 4, status=OrderStatus.CANCELLED)]
    kp = _kp(pairs, 100_000, cancelled_gmv=None)
    assert kp.reliability.checkable_days == 0 and kp.reliability.passes
    assert _kp(pairs, 100_000, cancelled_gmv=ZERO).reliability.line_completeness_pct == D("92.0")


async def test_the_real_day_writer_zeroes_an_order_lines_headline_day(session):
    from juli_backend.services.shopee_analytics import materialize
    from tests.unit.test_b6_x1_tiktok_parity import DAY, _day, _tiktok_shop

    shop = await _tiktok_shop(session, settled=2)
    await materialize.rebuild_days(session, shop.id, [DAY])
    row = await _day(session, shop.id, DAY)
    assert row.sources["gmv"] == "order_lines"
    detail = row.detail
    assert detail["completeness_kept_net"] == detail["completeness_base"] == "0.00"
    assert detail["completeness_days"] == "0"
    assert D(detail["delivered_line_net"]) > 0  # the coverage term is still written


async def test_the_real_day_writer_writes_the_terms_of_a_shop_totals_day(session):
    from sqlalchemy import select, update

    from juli_backend.models.ingest import PlatformDailyMetric
    from juli_backend.models.shopee_metrics import ShopeeShopMetricsDaily as Day
    from juli_backend.services.shopee_analytics import materialize
    from juli_backend.services.shopee_analytics.stored import ORDER_TYPE
    from tests.support.shopee_analytics import seed_shopee_shop

    seeded = await seed_shopee_shop(session, materialized=False)
    overview = select(PlatformDailyMetric).where(
        PlatformDailyMetric.shop_id == seeded.shop_id,
        PlatformDailyMetric.dataset == "shop_overview",
        PlatformDailyMetric.stream == "total",
    )
    days = sorted({r.day for r in (await session.execute(overview)).scalars()})
    stated = set(days[::2])  # Seller Centre states a cancelled total on every other day
    for day in stated:
        await session.execute(
            update(PlatformDailyMetric)
            .where(
                PlatformDailyMetric.shop_id == seeded.shop_id,
                PlatformDailyMetric.dataset == "shop_overview",
                PlatformDailyMetric.day == day,
            )
            .values(extra={"cancelled_sales": 50_000, "cancelled_orders": 1})
        )
    await session.flush()
    session.expunge_all()
    await materialize.backfill_shop(session, seeded.shop_id)
    rows = (
        await session.execute(
            select(Day).where(Day.shop_id == seeded.shop_id, Day.order_type == ORDER_TYPE)
        )
    ).scalars()
    totals = [r for r in rows if r.orders is not None and r.sources["gmv"] == "shop_totals"]
    assert {r.day for r in totals} >= stated and len(stated) > 1
    for r in totals:
        d = r.detail
        if r.day in stated:
            assert d["completeness_days"] == "1"
            assert D(d["completeness_base"]) == r.gmv - D(50_000)
            assert D(d["completeness_kept_net"]) > 0
        else:  # F1: no stated cancelled total: out of both terms
            assert (d["completeness_days"], d["completeness_base"]) == ("0", "0.00")
            assert d["completeness_kept_net"] == "0.00"


# -- ONE-CALC (A10): the per-day readers take the window's rule ----------------------------------


def _stored_view(days):
    """A view holding stored gold days: ``days`` maps a day to (components, order line pair)."""
    from types import SimpleNamespace

    comps = {d: c for d, (c, _) in days.items()}
    stored = SimpleNamespace(
        day_components=comps, components=sum_days(comps.values()), profit_withheld=False
    )
    return SimpleNamespace(
        pairs=[p for _, p in days.values()],
        rows_missing=False,
        stored_days_only=False,
        ads=SimpleNamespace(known_spend=ZERO),
        data=SimpleNamespace(stored=stored, rows_policy="stored"),
    )


def _gold_day(known, headline, profit, *, with_keys=True):
    day = {
        "gmv": D(headline),
        "orders": D(1),
        "profit": D(profit),
        "net_revenue_known": D(known),
        "known_cost_gmv": D(known),
    }
    if with_keys:  # one shop_totals day, cancelled total stated as 0, every line known and kept
        day |= {
            "delivered_line_net": D(known),
            "completeness_kept_net": D(known),
            "completeness_base": D(headline),
            "completeness_days": D(1),
        }
    return day


def test_a_day_above_100_percent_agrees_in_the_day_the_export_and_the_window():
    """The 25/11 shape inside a window: known / headline 113 % on one day. The window shows its
    profit, so the day's own profit (channel and daily rows) and the export's day column show the
    day's stored profit too, and the days add up to the window."""
    from types import SimpleNamespace

    from juli_backend.domains.exports.services import collect
    from juli_backend.services.shopee_analytics.gold_window import day_profit_shown

    hot, calm = date(2026, 11, 4), date(2026, 11, 5)
    day_hot = _gold_day(863_400, 763_400, 70_000)
    day_calm = _gold_day(600_000, 600_000, 50_000)
    view = _stored_view(
        {
            hot: (day_hot, _pair("o1", 863_400, 4, 215_850)),
            calm: (day_calm, _pair("o2", 600_000, 5, 150_000)),
        }
    )
    gold = view.data.stored.components
    headline = D(763_400 + 600_000)
    window = gate_profit(on_gold_days(_kp([], None), gold, headline))
    assert window.profit == D(120_000)
    assert day_profit_shown(view, hot) == D(70_000)
    assert day_profit_shown(view, calm) == D(50_000)
    assert day_profit_shown(view, hot) + day_profit_shown(view, calm) == window.profit
    row = SimpleNamespace(profit=D(70_000), gmv=D(763_400))
    assert collect._stored_day_profit(view, row, hot) == 70_000.0  # the export's day column


def test_a_day_without_the_line_figures_keeps_todays_rule_per_day():
    from juli_backend.services.shopee_analytics.gold_window import day_profit_shown

    old = date(2026, 11, 4)
    view = _stored_view(
        {old: (_gold_day(863_400, 763_400, 70_000, with_keys=False), _pair("o1", 863_400, 4, 1))}
    )
    assert day_profit_shown(view, old) is None  # 113 %: a row before version 24 stays withheld
