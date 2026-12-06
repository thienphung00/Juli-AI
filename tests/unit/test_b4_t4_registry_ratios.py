"""B4 T4: the profit-per-GMV ratios and the gift card's margins are the registry's
``margin_contribution`` (R3: no hand-written formula in the card layer). Synthetic shop only."""

from __future__ import annotations

from datetime import datetime
from decimal import Decimal as D

import pytest

from juli_backend.services.shopee_profit import registry_ratios as rr
from juli_backend.services.shopee_profit.order_profit import profit_lines
from juli_backend.services.shopee_recommendations import generators as gen
from juli_backend.services.shopee_recommendations.cards import build_card
from juli_backend.services.shopee_recommendations.evaluate import evaluate
from juli_backend.services.shopee_recommendations.loader import load_env
from tests.support.shopee_reco import AS_OF, seed_reco_shop
from tests.unit.test_shopee_reco_generators import CRIT

NOW = datetime(2026, 10, 8, 3, 0)
SENTINEL = D("0.25")


@pytest.fixture
async def env(session):
    seeded = await seed_reco_shop(session)
    await session.commit()
    e = await load_env(session, seeded.shop_id, as_of=AS_OF)
    assert e is not None
    return e


def _spy(monkeypatch):
    calls: list[tuple] = []

    def fake(contribution, net_revenue_known):
        calls.append((contribution, net_revenue_known))
        return SENTINEL

    monkeypatch.setattr(rr, "margin_contribution", fake)
    return calls


async def test_the_gift_card_margins_are_the_registry_ratio_on_buyer_paid(env, monkeypatch):
    (cand,) = gen.gen_gift(env, CRIT, "1001")
    calls = _spy(monkeypatch)
    card = build_card(env, cand, now=NOW)
    assert card is not None
    gift = card["certain"]["gift"]
    assert gift["margin_before_pct"] == 25.0
    assert gift["margin_after_pct"] == 25.0
    lines = env.lines_for([cand.item])
    pairs = profit_lines(lines, env.costs, schedule=env.schedule(cand.item))
    paid = sum(pb.buyer_paid for _, pb in pairs if pb.contribution is not None)
    n_orders = len({ln.order_id for ln, _ in pairs})
    # the base is the buyer-paid revenue per order (registry net_revenue_known), not the GMV
    assert (calls[-1][1]) == paid / n_orders
    assert calls[-2][1] == paid / n_orders


async def test_the_gift_profit_per_gmv_is_the_registry_ratio(env, monkeypatch):
    (cand,) = gen.gen_gift(env, CRIT, "1001")
    _spy(monkeypatch)
    ev = evaluate(env, cand)
    assert ev.profit is not None
    assert ev.profit.profit_per_gmv == SENTINEL


async def _profit_per_gmv(env, cand, monkeypatch):
    calls = _spy(monkeypatch)
    ev = evaluate(env, cand)
    assert ev.profit is not None
    assert calls, "the ratio did not go through the registry"
    return ev.profit.profit_per_gmv


async def test_voucher_price_and_add_on_profit_per_gmv_are_the_registry_ratio(env, monkeypatch):
    seen = 0
    for make, item in (
        (gen.gen_min_spend_voucher, "1001"),
        (gen.gen_price, "1001"),
        (gen.gen_add_on, "1001"),
    ):
        cands = make(env, {**CRIT, "kpi": "aov"}, item)
        if not cands:
            continue
        assert await _profit_per_gmv(env, cands[0], monkeypatch) == SENTINEL
        seen += 1
    assert seen >= 1


def test_no_card_formula_divides_a_profit_by_gmv_in_evaluate():
    import inspect

    from juli_backend.services.shopee_recommendations import evaluate as mod

    src = inspect.getsource(mod)
    for needle in ("profit_per_gmv=safe_div(", '"margin_before_pct": pct(pct_points(safe_div('):
        assert needle not in src
