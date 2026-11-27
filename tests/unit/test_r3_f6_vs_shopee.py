"""Owner #124 Q8: where an ads card shows our own-product figure and it differs from Shopee's
all-credited one, both are shown -- "ROAS 3,99 (Shopee: 5,81)"; equal -> one figure. Backend
half: the ads block's Shopee figures and texts, and the card's reason text. Invented figures."""

from __future__ import annotations

from dataclasses import replace
from decimal import Decimal as D

import pytest

from juli_backend.services.shopee_builder.engine.engine import run
from juli_backend.services.shopee_builder.engine.vn import vs_shopee
from juli_backend.services.shopee_builder.engine_families import ads_edit
from juli_backend.services.shopee_recommendations import generators
from tests.unit.test_p100_ads_edit import base, camp, evaluate, facts, spec


def test_vs_shopee_shows_both_only_when_they_differ():
    assert vs_shopee("ROAS", D("3.99"), D("5.81"), "ratio") == "ROAS 3,99 (Shopee: 5,81)"
    assert vs_shopee("ROAS", D("3.991"), D("3.989"), "ratio") == "ROAS 3,99"
    assert vs_shopee("GMV", D(2_220_980), D(3_227_860), "money") == (
        "GMV 2.220.980 (Shopee: 3.227.860)"
    )
    assert vs_shopee("Đơn", D(40), D(55), "count") == "Đơn 40 (Shopee: 55)"
    assert vs_shopee("ROAS", D(4), None, "ratio") == "ROAS 4,00"
    assert vs_shopee("ROAS", None, D(4), "ratio") is None


def test_the_ads_block_carries_shopee_figures_and_texts():
    """Own: 15.000.000 GMV, 100 direct orders × 0,9; Shopee: 18.000.000 and (100 × 18 ÷ 15) ×
    0,9 = 108 orders credited; ROAS 5,00 vs 6,00."""
    c = replace(camp(), orders_all=D(120))
    _o, r = evaluate(spec(lever="budget", daily_budget=80_000), facts(c))
    j = r.json()["ads"]
    sh = j["shopee"]
    assert sh["gmv"]["now"] == pytest.approx(18_000_000)
    assert sh["orders"]["now"] == pytest.approx(108)
    assert sh["roas"]["now"] == pytest.approx(6.0)
    # after: Shopee's figure moves with ours (today's Shopee ÷ own ratio)
    assert sh["gmv"]["after"] == pytest.approx(j["gmv"]["after"] * 1.2)
    t = j["vs_shopee"]
    assert t["roas"]["now"] == "ROAS 5,00 (Shopee: 6,00)"
    assert t["gmv"]["now"] == "GMV 15.000.000 (Shopee: 18.000.000)"
    assert t["orders"]["now"] == "Đơn 90 (Shopee: 108)"


def test_one_figure_when_shopee_credits_nothing_else():
    c = replace(camp(), gmv=None)
    o = ads_edit.ads_edit_option(spec(lever="budget", daily_budget=80_000), facts(c))
    j = run(base(), o, seed=1).json()["ads"]
    assert j["shopee"]["gmv"]["now"] is None
    assert j["vs_shopee"]["roas"]["now"] == "ROAS 5,00"


def test_the_card_reason_text_shows_both_roas():
    assert generators.roas_text(D("3.99"), D("5.81")) == "ROAS trực tiếp 3.99 (Shopee: 5.81)"
    assert generators.roas_text(D("3.99"), D("3.99")) == "ROAS trực tiếp 3.99"
    assert generators.roas_text(D("3.99"), None) == "ROAS trực tiếp 3.99"
