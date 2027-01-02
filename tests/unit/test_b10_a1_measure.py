"""b10-a1-measure: campaign ads_spend registry id (TD-09/TD-30), card margin basis (TD-08, D422).
The closed-card freeze (TD-14, D423) is in test_b1203_reread_closed. Made-up numbers."""

from __future__ import annotations

from datetime import date
from decimal import Decimal as D

from juli_backend.services.metrics import registry
from juli_backend.services.shopee_builder.engine import wire
from juli_backend.services.shopee_profit import registry_ratios as rr
from juli_backend.services.shopee_recommendations import measure
from tests.support.campaign_rows import campaign_row

DAY = date(2026, 11, 9)


def test_the_campaign_ads_spend_has_its_own_registry_id_on_the_ads_spend_component():
    metric = registry.METRICS["cost_ads_campaign"]
    assert metric.summable is True
    assert metric.components == registry.METRICS["cost_ads"].components == ("ads_spend",)


def test_a_campaign_day_spend_is_the_stored_row_and_an_unstated_cost_is_unknown():
    rows = [
        campaign_row(
            segment="c1", day=DAY, order_type="placed", impressions=10, clicks=2,
            extra={"cost": 12000, "direct_order": 1, "direct_gmv": 90000},
        ),
        campaign_row(
            segment="c2", day=DAY, order_type="placed", impressions=10, clicks=2,
            extra={"direct_order": 1, "direct_gmv": 1},
        ),
    ]  # fmt: skip
    out = measure.campaign_days_of(rows, None)
    assert out["c1"][DAY].spend == 12000.0 and out["c1"][DAY].spend_unknown is False
    assert out["c2"][DAY].spend == 0.0 and out["c2"][DAY].spend_unknown is True
    assert out["c2"][DAY].value("roas") is None  # unknown spend: no ROAS, never a 0 spend


def test_day_agg_rates_are_the_registry_rates():
    a = measure.DayAgg(views=200, clicks=10, orders=2, gmv=500000.0)
    assert a.value("ctr") == float(rr.ctr(10, 200))
    assert a.value("ctor") == float(rr.ctor(2, 10))
    assert a.value("aov") == float(rr.aov(500000.0, 2))
    assert measure.DayAgg().value("aov") is None and measure.DayAgg().value("ctr") is None


def test_the_card_margin_is_the_dashboards_contribution_margin():
    contribution, net = D("125000"), D("1000000")
    card = wire._margin_pct(contribution, net)
    assert card == rr.margin_points(contribution, net, metric="margin_contribution") == 12.5
    assert wire._margin_pct(contribution, D(0)) is None  # zero revenue: a dash, never 0
    assert wire._margin_pct(None, net) is None


def test_combo_and_gift_margins_read_the_registry_not_a_hand_ratio():
    import inspect

    from juli_backend.services.shopee_recommendations import combo, listing_combo

    for mod in (combo, listing_combo):
        assert "safe_div(contribution, buyer_pays)" not in inspect.getsource(mod)
        assert "rr.margin_contribution(contribution, buyer_pays)" in inspect.getsource(mod)
