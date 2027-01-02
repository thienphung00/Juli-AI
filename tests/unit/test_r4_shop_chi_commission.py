"""R4 (GAP-r4-shop-chi-commission, GAP-r4-line-commission-readers): the shop's chi per day takes
its commission from the gold days (``channel_split.gold_commission``, ONE-CALC); a window with no
gold commission is unknown ("—") end to end; ``RecoEnv.lines_for`` keeps its lines while the
commission read lives in the analytics engine. SQLite; synthetic figures
(``tests/support/shopee_reco``: gold commission 8,000 over a 30-day window)."""

from __future__ import annotations

from dataclasses import replace
from decimal import Decimal as D
from types import SimpleNamespace

import pytest
from sqlalchemy import update

from juli_backend.models.shopee_metrics import ShopeeShopMetricsDaily
from juli_backend.services.shopee_analytics.fmt import num
from juli_backend.services.shopee_recommendations import generators as gen
from juli_backend.services.shopee_recommendations import manual, plan_aggregate, plan_base
from juli_backend.services.shopee_recommendations.cards import build_card
from juli_backend.services.shopee_recommendations.env import RecoEnv
from juli_backend.services.shopee_recommendations.evaluate import _spend_check
from juli_backend.services.shopee_recommendations.loader import load_env
from tests.support.shopee_reco import AS_OF, NOW, seed_reco_shop

#: by hand from the fixture: ads 420,000 + khuyen mai 157,000 + voucher 5,000 + combo 5,000
#: + the gold commission 8,000 = 595,000 over 30 days
GOLD_CHI = D(595_000) / D(30)
CRIT = {
    "id": "product:1001:ctor",
    "kind": "below_shop_median",
    "kpi": "views",
    "level": "product",
    "flow": None,
    "deviation_pct": -25.0,
    "at_stake_per_day": 1000,
    "at_stake_per_month": 30000,
    "money_basis": "confirmed",
    "cause": {"stage": "ctor", "text": ""},
}


@pytest.fixture
async def gold_env(session):
    seeded = await seed_reco_shop(session)
    await session.commit()
    env = await load_env(session, seeded.shop_id, as_of=AS_OF)
    assert env is not None
    return env


@pytest.fixture
async def no_gold_env(session):
    """The same shop, its stored days stating no commission (a stored 0 states nothing)."""
    seeded = await seed_reco_shop(session)
    await session.execute(
        update(ShopeeShopMetricsDaily)
        .where(ShopeeShopMetricsDaily.shop_id == seeded.shop_id)
        .values(affiliate_commission=D(0))
    )
    await session.commit()
    env = await load_env(session, seeded.shop_id, as_of=AS_OF)
    assert env is not None
    return env


async def test_gold_window_chi_and_spend_check_are_the_line_sum_figure(gold_env, monkeypatch):
    assert gold_env.shop_chi_per_day() == GOLD_CHI
    check = _spend_check(gold_env, D(3_000))
    assert check["shop_chi_per_day_now"] == num(GOLD_CHI)
    assert check["shop_chi_per_day_after"] == num(GOLD_CHI + 3_000)
    assert check["cap"] == 500_000
    assert check["over_cap"] is False
    monkeypatch.setattr(RecoEnv, "daily_cap", property(lambda _self: D(20_000)))
    assert _spend_check(gold_env, D(3_000))["over_cap"] is True


async def test_no_gold_window_chi_is_unknown_not_a_line_sum_not_zero(no_gold_env):
    assert no_gold_env.shop_chi_per_day() is None
    check = _spend_check(no_gold_env, D(3_000))
    assert check["shop_chi_per_day_now"] is None
    assert check["shop_chi_per_day_after"] is None
    assert check["card_dchi_per_day"] == num(D(3_000))
    assert check["cap"] == 500_000  # a cap is set, the chi is not known: still no verdict
    assert check["over_cap"] is None


async def test_no_gold_card_carries_none_end_to_end(no_gold_env):
    cands = gen.gen_ads_budget(no_gold_env, CRIT, "1001")
    assert cands
    card = build_card(no_gold_env, cands[0], now=NOW)
    assert card is not None
    assert card["spend"]["shop_chi_per_day_now"] is None
    assert card["spend"]["shop_chi_per_day_after"] is None
    assert card["spend"]["over_cap"] is None
    assert card["rank_inputs"]["spend_after"] is None


async def test_no_gold_profile_base_and_plan_cost_say_unknown(no_gold_env, gold_env):
    assert manual.today_of(no_gold_env)["spend_per_day"] is None
    assert plan_base.base_json(no_gold_env)["chi_per_day"] is None
    assert manual.today_of(gold_env)["spend_per_day"] == float(GOLD_CHI)
    assert plan_base.base_json(gold_env)["chi_per_day"] == float(GOLD_CHI)
    side = {
        "cost": {
            "per_day_before": None,
            "cap_per_day": 500_000.0,
            "horizon": {"days": 30},
            "horizon_spend_delta": 3_000.0,
            "delta_per_month": 3_000.0,
            "cost_unknown_cards": [],
        }
    }
    merged = plan_aggregate._merge_cost(side, [])
    assert merged is not None
    assert merged["per_day_after"] is None
    assert merged["per_month_after"] is None
    assert merged["horizon_spend_after"] is None
    assert merged["over_cap"] is None


async def test_lines_for_keeps_the_reported_and_the_income_commission(gold_env):
    from juli_backend.services.shopee_analytics.engine import formula_line

    line = next(ln for ln, _ in gold_env.view.pairs if ln.affiliate)
    assert line.commission == D(8_000)
    kept = formula_line(line)
    assert (kept.commission, kept.actual_fees, kept.income) == (D(8_000), None, None)
    assert kept.order_value == line.order_value
    # no reported commission on an affiliate line: the income row's one stays
    via_income = replace(line, commission=None, income=SimpleNamespace(commission=D(7_000)))
    kept = formula_line(via_income)
    assert (kept.commission, kept.actual_fees, kept.income) == (D(7_000), None, None)
    # not an affiliate line: the income commission is not borrowed
    plain = replace(via_income, affiliate=False)
    assert formula_line(plain).commission is None


async def test_lines_for_returns_the_same_lines_as_before_the_move(gold_env):
    """The pre-move body, inline, against the new one on every line of the fixture."""
    env = gold_env
    orders: dict[str, list] = {}
    for ln, _ in env.view.pairs:
        orders.setdefault(ln.order_id, []).append(ln)
    expected = []
    for lines in orders.values():
        for ln in lines:
            if (ln.actual_fees is not None or ln.income is not None) and env.schedule(
                ln.product_id
            ).formula_on(ln.order_date):
                commission = ln.commission
                if commission is None and ln.income is not None and ln.affiliate:
                    commission = ln.income.commission
                ln = replace(ln, actual_fees=None, income=None, commission=commission)
            expected.append(ln)
    got = env.lines_for(None)
    assert len(got) == len(expected) > 0
    assert [(g.order_id, g.order_value, g.commission, g.actual_fees) for g in got] == [
        (e.order_id, e.order_value, e.commission, e.actual_fees) for e in expected
    ]
    assert sum(g.order_value for g in got) == sum(e.order_value for e in expected)
