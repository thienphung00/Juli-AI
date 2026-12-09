"""B3 slice B: per-campaign-day ad spend reconciled to the dashboard's day total."""

from __future__ import annotations

import uuid
from datetime import date, timedelta
from decimal import Decimal as D
from types import SimpleNamespace

from juli_backend.services.shopee_analytics import campaign_ad_days as cad
from juli_backend.services.shopee_analytics import loaders
from juli_backend.services.shopee_analytics.windows import Window
from juli_backend.services.shopee_profit.ads_days import SOURCE_DAILY_REPORT, DayAds, TypeFigure
from juli_backend.services.shopee_recommendations import measure
from tests.support.shopee_analytics import CUR_END, CUR_START, _daily, seed_shopee_shop

D1, D2, D3 = date(2026, 11, 9), date(2026, 11, 10), date(2026, 11, 11)
P, S = "product", "shop_plus"


def _day(**types: str) -> DayAds:
    """A report day: type -> spend."""
    by = {k: TypeFigure(spend=D(v)) for k, v in types.items()}
    return DayAds(sum((t.spend for t in by.values()), D(0)), D(0), D(0), SOURCE_DAILY_REPORT, by)


def _totals(days):
    return cad.class_totals_of(days, loaders.ad_type_class)


def test_campaigns_scale_to_their_class_total_and_a_remainder_has_its_own_key():
    camps = {("a", D1): (P, D(60)), ("b", D1): (P, D(40)), ("a", D2): (P, D(10))}
    out = cad.reconcile(camps, _totals({D1: _day(ads_roas_custom=120)}))
    assert out[("a", D1)] == D(72) and out[("b", D1)] == D(48)
    assert out[("a", D2)] == D(10)  # no total that day: as the Connector read it
    # a class with a report figure and no campaign spend goes to the unattributed key
    out = cad.reconcile({("a", D1): (P, D(0))}, _totals({D1: _day(ads_roas_custom=30)}))
    assert out[(cad.UNATTRIBUTED, D1)] == D(30)


def test_a_total_larger_than_the_campaign_types_is_not_absorbed_by_the_campaigns():
    # the day total (130) holds 30 of shop-level ads no campaign row carries
    camps = {("a", D1): (P, D(60)), ("b", D1): (P, D(40))}
    day = _day(ads_roas_custom=100, ads_shop=30)
    out = cad.reconcile(camps, _totals({D1: day}))
    assert out[("a", D1)] == D(60) and out[("b", D1)] == D(40)  # product class 100 == 100
    assert out[(cad.UNATTRIBUTED, D1)] == D(30)
    assert sum(out.values()) == day.spend  # still the dashboard's day total


def test_a_day_without_a_usable_split_keeps_the_connector_figure_and_an_all_row_adds_a_remainder():
    camps = {("a", D1): (P, D(60)), ("a", D2): (P, D(50)), ("a", D3): (P, D(7))}
    days = {
        D1: DayAds(D(500), D(0), D(0), SOURCE_DAILY_REPORT, {"all": TypeFigure(spend=D(500))}),
        D2: DayAds(D(900), D(0), D(0), "period_spread", {}),
        D3: DayAds(D(-5), D(0), D(0), SOURCE_DAILY_REPORT, {"ads_shop": TypeFigure(spend=D(-5))}),
    }
    out = cad.reconcile(camps, _totals(days))
    # batch 8: the report's "all" row is the day total: its part the campaigns lack is the remainder
    assert out == {
        ("a", D1): D(60),
        (cad.UNATTRIBUTED, D1): D(440),
        ("a", D2): D(50),
        ("a", D3): D(7),
    }


async def test_load_campaign_days_totals_match_the_dashboard(monkeypatch):
    # the daily report differs from the Connector sum on two days; totals must match the dashboard
    days = {
        "a": {D1: measure.DayAgg(spend=60.0), D2: measure.DayAgg(spend=50.0)},
        "b": {D1: measure.DayAgg(spend=40.0)},
    }
    classes = {("a", D1): P, ("b", D1): P, ("a", D2): P}
    dash = {
        D1: _day(ads_roas_custom=120),
        D2: _day(ads_roas_custom=45),
        D3: _day(ads_roas_custom=7),
    }

    async def fake(_s, _shop, window):
        return {d: f for d, f in dash.items() if window.start <= d <= window.end}

    monkeypatch.setattr(measure.loaders, "load_ad_days", fake)
    out = await measure.reconcile_ad_spend(SimpleNamespace(), uuid.uuid4(), days, D1, D3, classes)
    got = sum(v.spend for per in out.values() for v in per.values())
    assert round(got, 6) == float(sum(f.spend for f in dash.values()))
    assert round(out["a"][D1].spend, 6) == 72.0 and round(out["a"][D2].spend, 6) == 45.0
    assert out[cad.UNATTRIBUTED][D3].spend == 7.0


async def test_doluong_ad_spend_equals_the_dashboard_on_a_real_fixture(session):
    """No mock: the seed shop's daily report (30.000 a day) wins over Connector rows that differ;
    the per-campaign days of Đo lường add up to the dashboard's ad spend of the window."""
    seeded = await seed_shopee_shop(session)
    shop_id = seeded.shop_id
    days = [CUR_START + timedelta(days=i) for i in range((CUR_END - CUR_START).days + 1)]
    for i, d in enumerate(days):
        for seg, cost in (("c1", 12_000 + i * 100), ("c2", 5_000)):
            session.add(
                _daily(
                    shop_id, d, "ads", seg, dataset="ads_campaign_daily", order_type="placed",
                    extra={"cost": cost, "ad_type": "product_mpd", "direct_order": 1},
                )
            )  # fmt: skip
    await session.flush()
    dash = await loaders.load_ad_days(session, shop_id, Window(CUR_START, CUR_END))
    dashboard = sum(f.spend for f in dash.values())
    assert dashboard > 0
    camp = await measure.load_campaign_days(session, shop_id, CUR_START, CUR_END)
    got = sum(a.spend for per in camp.values() for a in per.values())
    assert abs(D(str(got)) - dashboard) < D("0.01")
