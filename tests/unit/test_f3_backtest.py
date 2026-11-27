"""F3 gate 4: on past changes with a known outcome, the step-down does not do worse than "nothing
changes" (mean absolute error of the middle), with its low..high coverage and sample sizes.
Synthetic fixture shops (``tests/support/f3_backtest_shops``) and the seeded reco shop."""

from __future__ import annotations

from dataclasses import replace
from types import SimpleNamespace

import pytest

from juli_backend.services.shopee_builder import service as builder
from juli_backend.services.shopee_builder.engine_families import backtest as bt
from tests.support.f3_backtest_shops import combo_shop, price_shop, voucher_shop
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


def test_no_case_scores_nothing():
    s = bt.score("x", [])
    assert s.n == 0 and s.beats_nothing and s.json()["mae"] is None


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
