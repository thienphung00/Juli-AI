"""F3 gate 4: on past changes with a known outcome, the step-down does not do worse than "nothing
changes" (mean absolute error of the middle), with its low..high coverage and sample sizes.
Synthetic fixture shops (``tests/support/f3_backtest_shops``) and the seeded reco shop."""

from __future__ import annotations

from dataclasses import replace
from decimal import Decimal as D
from types import SimpleNamespace

import pytest

from juli_backend.services.shopee_builder import service as builder
from juli_backend.services.shopee_builder.engine.contract import Band
from juli_backend.services.shopee_builder.engine_families import backtest as bt
from tests.support.f3_backtest_shops import (
    combo_shop,
    price_shop,
    small_voucher_shop,
    voucher_shop,
)
from tests.support.shopee_reco import AS_OF, seed_reco_shop
from tests.unit.test_f1_f2_one_forecast import KINDS
from tests.unit.test_shopee_builder import S
from tests.unit.test_shopee_reco_plan import NOW

SEEDS = (1, 2, 3)
SHOPS = {
    "voucher_rho": (voucher_shop, bt.voucher_rho_cases),
    "combo_reach": (combo_shop, bt.combo_reach_cases),
    "price_response": (price_shop, bt.price_cases),
}


def _pooled(driver):
    make, cases_of = SHOPS[driver]
    return bt.score(driver, [c for seed in SEEDS for c in cases_of(make(seed))])


@pytest.mark.parametrize("driver", sorted(SHOPS))
def test_the_step_down_beats_nothing_changes(driver):
    s = _pooled(driver)
    print(s.json())  # the numbers reported with their sample size
    assert s.n >= 30, s.json()
    assert s.beats_nothing and s.mae is not None and s.mae_nothing is not None
    assert s.mae < s.mae_nothing / 2, s.json()
    assert s.coverage is not None and s.coverage >= 0.5, s.json()
    assert s.levels == {"similar": s.n}  # the own data is held out: similar products answer


@pytest.mark.parametrize("driver", sorted(SHOPS))
def test_similar_products_beat_the_whole_shop(driver):
    """Without a category every forecast stands on the shop: no closer than similar products."""
    make, cases_of = SHOPS[driver]
    flat = []
    for seed in SEEDS:
        shop = make(seed)
        catalog = {
            k: SimpleNamespace(category_path=(), current_price=v.current_price, list_price=None)
            for k, v in shop.catalog.items()
        }
        flat += cases_of(replace(shop, catalog=catalog))
    whole = bt.score(driver, flat)
    print(whole.json())
    assert whole.levels == {"shop": whole.n}
    assert whole.beats_nothing and whole.coverage >= 0.5, whole.json()
    assert _pooled(driver).mae <= whole.mae


def test_no_case_is_not_measurable_never_a_pass():
    s = bt.score("voucher_rho", [], reason="no product with >= 30 orders each side")
    assert s.n == 0 and s.status == "not_measurable" and s.beats_nothing is None
    got = s.json()
    assert got["beats_nothing"] is None and got["mae"] is None
    assert got["status"] == "not_measurable" and got["reason"].startswith("no product")
    measured = bt.score("x", bt.voucher_rho_cases(voucher_shop(1)))
    assert measured.status == "measured" and measured.json()["beats_nothing"] is True


def _case(mid, actual):
    m = D(str(mid))
    return bt.Case("combo_reach", Band(m - 1, m, m + 1), D(str(actual)), "shop")


def test_a_tie_with_nothing_changes_is_not_beating_it():
    tie = bt.score("combo_reach", [_case(0, a) for a in (0.1, -0.1, 0.2, -0.2, 0.05)])
    assert tie.status == "measured" and tie.mae == tie.mae_nothing
    assert tie.beats_nothing is False and tie.json()["beats_nothing"] is False
    better = bt.score("combo_reach", [_case(a, a) for a in (0.1, 0.2, 0.3, 0.1, 0.2)])
    assert better.beats_nothing is True


def test_fewer_than_five_cases_are_too_few_but_keep_their_numbers():
    few = bt.score("combo_reach", [_case(0.05, 0.1), _case(0.05, 0.2)], mode="shop")
    got = few.json()
    assert few.n == 2 and got["status"] == "too_few_cases" and got["beats_nothing"] is None
    assert got["mae"] is not None and got["mae_nothing"] is not None and got["coverage"] == 1.0
    assert bt.MIN_VERDICT_CASES == 5


def test_a_small_shop_is_measurable_at_shop_level_only():
    """~2 orders a day, 3 past vouchers: no product has 30 orders each side, the shop's own
    voucher runs (each held out in turn) still give cases."""
    shop = small_voucher_shop(1)
    per_product = bt.score("voucher_rho", bt.voucher_rho_cases(shop), reason="r")
    assert per_product.status == "not_measurable" and per_product.beats_nothing is None
    whole = bt.shop_voucher_score(shop)
    assert whole.status == "too_few_cases" and whole.n >= 1, whole.json()
    assert whole.mae is not None and whole.beats_nothing is None  # numbers shown, no verdict
    assert sum(whole.levels.values()) == whole.n
    print(whole.json())


def test_shop_mode_scores_every_driver_with_a_status():
    scores = {s.driver: s for s in bt.run_all(combo_shop(1), mode="shop")}
    assert set(scores) == {"voucher_rho", "combo_reach", "price_response"}
    assert scores["combo_reach"].status == "too_few_cases" and scores["combo_reach"].n >= 1
    for s in scores.values():
        if s.status == "not_measurable":
            assert s.reason and s.json()["beats_nothing"] is None
    empty = {s.driver: s for s in bt.run_all(small_voucher_shop(1), mode="product")}
    assert empty["voucher_rho"].status == "not_measurable"
    assert "30" in empty["voucher_rho"].reason


async def test_the_seeded_shop_shows_the_level_of_every_driver(session):
    """The seeded reco shop (7 days, 3 products, no category, no past combo / voucher run):
    every estimated driver says where it stands, with its sample size."""
    seeded = await seed_reco_shop(session, traffic_days=True)
    await session.commit()
    levels = {}
    for kind, raw in sorted(KINDS.items()):
        if kind.startswith("ads"):
            continue  # F6's
        spec = S(**raw) if isinstance(raw, dict) else raw
        out = await builder.evaluate_versions(session, seeded.shop_id, [spec], as_of=AS_OF, now=NOW)
        version = out["versions"][0]
        if not version["ok"]:
            continue
        got = version["result"]["forecast"]["evidence_levels"]
        levels[kind] = [(e["driver"], e["level"], e["n"]) for e in got]
    print(levels)
    assert levels["voucher"][0][0] == "voucher_takeup"
    assert levels["voucher"][1][:2] == ("voucher_rho", "prior")  # no past voucher run
    assert levels["combo"][0][0] == "combo_reach"
    for kind in ("price", "product_discount", "flash_sale"):
        assert levels[kind][0][0] == "price_response"
    for kind in ("add_on", "gift", "description", "variation_set", "price_display"):
        assert levels[kind] and levels[kind][0][0] == "lift"
    assert levels["title"] == [] and levels["cover"] == []  # F5: not estimated until measured
