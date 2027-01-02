"""F6 Đo lường (owner #121): an applied ads card is measured on the same basis as its forecast --
the campaign's OWN products (direct orders × (1 − cancel rate), direct GMV), spend, CPA and
profit = own orders × the card's stored profit per order − spend. Synthetic days, invented
figures."""

from __future__ import annotations

from datetime import date, timedelta
from decimal import Decimal as D

import pytest

from juli_backend.services.shopee_recommendations import measure, running
from tests.support.campaign_rows import campaign_row

START = date(2026, 11, 10)


def _row(day, segment, *, direct_order, direct_gmv, orders, gmv, cost, order_type="placed"):
    return campaign_row(
        day=day,
        segment=segment,
        order_type=order_type,
        impressions=D(1000),
        clicks=D(50),
        orders=D(orders),
        gmv=D(gmv),
        extra={"direct_order": direct_order, "direct_gmv": direct_gmv, "cost": cost},
    )


def test_campaign_days_count_own_orders_and_gmv_not_all_credited():
    rows = [
        _row(START, "c1", direct_order=4, direct_gmv=400_000, orders=9, gmv=950_000, cost=100_000),
        # the paid-orders row of the same day is not added a second time
        _row(
            START,
            "c1",
            direct_order=3,
            direct_gmv=300_000,
            orders=7,
            gmv=700_000,
            cost=100_000,
            order_type="paid",
        ),  # fmt: skip
        _row(START, "all", direct_order=99, direct_gmv=9, orders=99, gmv=9, cost=9),
    ]
    got = measure.campaign_days_of(rows, D("0.25"))
    day = got["c1"][START]
    assert day.orders == pytest.approx(3.0)  # 4 own orders × (1 − 25 %), not Shopee's 9
    assert day.gmv == pytest.approx(400_000)  # own GMV, not Shopee's 950.000
    assert day.spend == pytest.approx(100_000)
    assert "all" not in got
    assert measure.campaign_days_of(rows[:1], None)["c1"][START].orders == pytest.approx(4.0)


def _ads_card(*, stored_ppo: float | None):
    ads = {
        "days": 30,
        "spend": {"now": 3_000_000, "after": 4_500_000},
        "orders": {"now": 90, "after": 135},
        "gmv": {"now": 13_500_000, "after": 20_250_000},
        "break_even_cpa": 50_000,
    }
    if stored_ppo is not None:
        ads["profit_per_order"] = stored_ppo
    return {"id": "card-1", "change_kind": "ads_budget", "scope": {"campaign_key": "c1"},
            "result": {"option": {"ads": ads}}}  # fmt: skip


def _days(n: int, spend: float, orders: float, gmv: float):
    return {START + timedelta(days=i): running.AdDayFig(spend, orders, gmv) for i in range(n)}


def test_applied_budget_card_real_vs_expected_on_the_same_days():
    """Budget raise: expected 150.000/day, 4,5 own orders/day; real 150.000/day, 4 orders/day
    over 10 of 30 days. Profit = orders × 50.000 (stored) − spend on both sides."""
    card = _ads_card(stored_ppo=50_000)
    got = running.build_ads_actual(
        _days(10, 150_000, 4, 600_000), card, start=START, n=30, current_profit_per_order=None
    )
    assert got is not None and got["days_measured"] == 10 and not got["final"]
    m = got["metrics"]
    assert m["spend"]["thuc_te"] == pytest.approx(1_500_000)
    assert m["spend"]["du_kien"] == pytest.approx(1_500_000)
    assert m["orders"]["thuc_te"] == pytest.approx(40) and m["orders"]["du_kien"] == pytest.approx(
        45
    )
    assert m["gmv"]["thuc_te"] == pytest.approx(6_000_000)
    assert m["gmv"]["du_kien"] == pytest.approx(6_750_000)
    assert m["cpa"]["thuc_te"] == pytest.approx(37_500)
    assert m["cpa"]["du_kien"] == pytest.approx(1_500_000 / 45)
    assert m["profit"]["thuc_te"] == pytest.approx(40 * 50_000 - 1_500_000)
    assert m["profit"]["du_kien"] == pytest.approx(45 * 50_000 - 1_500_000)
    assert m["profit"]["delta"] == pytest.approx(-250_000)
    assert got["profit_per_order"] == 50_000 and got["profit_per_order_basis"] == "stored"


def test_a_card_applied_before_the_change_uses_the_current_profit_per_order():
    card = _ads_card(stored_ppo=None)
    got = running.build_ads_actual(
        _days(5, 150_000, 4, 600_000), card, start=START, n=30, current_profit_per_order=40_000
    )
    assert got is not None and got["profit_per_order_basis"] == "current"
    m = got["metrics"]
    # both sides on the current 40.000đ, never the old stored profit after ads
    assert m["profit"]["thuc_te"] == pytest.approx(20 * 40_000 - 750_000)
    assert m["profit"]["du_kien"] == pytest.approx(22.5 * 40_000 - 750_000)
    unknown = running.build_ads_actual(
        _days(5, 150_000, 4, 600_000), card, start=START, n=30, current_profit_per_order=None
    )
    assert unknown is not None and unknown["metrics"]["profit"]["thuc_te"] is None


def test_non_ads_cards_have_no_ads_branch():
    assert running.build_ads_actual({}, {"change_kind": "voucher"}, start=START, n=7,
                                    current_profit_per_order=None) is None  # fmt: skip
    assert running.is_ads_card({"change_kind": "ads_roas_target"})
    assert not running.is_ads_card({"change_kind": "price"})


def test_the_stored_ads_block_carries_its_profit_per_order():
    from tests.unit.test_p100_ads_edit import evaluate, facts, spec

    _o, r = evaluate(spec(lever="budget", daily_budget=80_000), facts())
    assert r.json()["ads"]["profit_per_order"] == 50_000
