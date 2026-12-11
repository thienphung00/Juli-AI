"""D10-combo-spec-engine-tiers-x: one reader for both combo shapes.

An engine ``bundle_deal`` card stores ``tier2_pct`` / ``tier3_pct``; a manual combo stores
``tiers`` + ``discount_type``. The plan's spec (``plan_aggregate._combo_spec``) and the fill queue
read both through ``combo_shape.combo_tiers``, so an engine combo is never ``no_spec``."""

from __future__ import annotations

from juli_backend.services.shopee_recommendations import plan_aggregate
from juli_backend.services.shopee_recommendations.combo_shape import combo_tiers
from juli_backend.services.shopee_recommendations.model import Candidate


def test_an_engine_combo_has_its_tiers_in_the_spec():
    cand = Candidate(kind="bundle_deal", items=("p1",), inputs={"tier2_pct": 7, "tier3_pct": 11})
    spec = plan_aggregate._combo_spec(cand)
    assert spec is not None
    assert spec["kind"] == "combo" and spec["item_ids"] == ["p1"]
    assert spec["discount_type"] == "pct"
    assert spec["tiers"] == [{"qty": 2, "value": 7}, {"qty": 3, "value": 11}]


def test_a_manual_combo_spec_is_unchanged():
    inputs = {
        "discount_type": "amount",
        "tiers": [{"qty": 2, "value": 20_000}, {"qty": 4, "value": 50_000}],
        "name": "Combo",
        "limit_per_buyer": 3,
    }
    spec = plan_aggregate._combo_spec(
        Candidate(kind="bundle_deal", items=("a", "b"), inputs=inputs)
    )
    assert spec == {
        "kind": "combo",
        "item_ids": ["a", "b"],
        "discount_type": "amount",
        "tiers": [{"qty": 2, "value": 20_000}, {"qty": 4, "value": 50_000}],
        "name": "Combo",
        "purchase_limit": 3,
    }


def test_an_unfillable_combo_still_has_no_spec():
    for inputs in ({}, {"tier2_pct": 0}, {"tier2_pct": 120}, {"tiers": [{"qty": 1, "value": 5}]}):
        assert plan_aggregate._combo_spec(Candidate(kind="bundle_deal", inputs=inputs)) is None


def test_the_fill_queue_reads_through_the_same_reader():
    from juli_backend.services.shopee_recommendations import fill_queue

    assert fill_queue.combo_tiers is combo_tiers
    assert combo_tiers({"tier2_pct": 7, "tier3_pct": 11}) == (
        "pct",
        [{"qty": 2, "value": 7}, {"qty": 3, "value": 11}],
    )
