"""B4 T6b: the three cost resolvers answer the same on one fixture (one shared order, R3).

Engine ``_unit_cost`` (via ``resolve_costs``), ``unit_cost()`` (picker, cost-editor preview) and
``ShopEconomics.unit_cost_labelled`` all call ``rules_view.first_unit_cost``. Synthetic data only.
"""

from __future__ import annotations

from dataclasses import replace
from decimal import Decimal
from types import SimpleNamespace

from juli_backend.services.shop_rules.economics import ShopEconomics
from juli_backend.services.shopee_analytics.catalog import RawItem, build_catalog
from juli_backend.services.shopee_analytics.engine import resolve_costs, to_shop_lines
from juli_backend.services.shopee_analytics.rules_view import (
    ProfitRules,
    RuleRow,
    read_rules,
    rules_summary,
    with_sku_aliases,
)
from juli_backend.services.shopee_builder.catalogue import _item_has_cost
from juli_backend.services.shopee_recommendations.unit_cost import unit_cost
from tests.unit.test_b4_t6_cost_join import _raw

D = Decimal


def _catalog():
    return build_catalog(
        [
            RawItem("22", "", "Nuoc", None, None, None),
            RawItem("22", "v", "Nuoc", "Chai", "N-V", None),
            RawItem("11", "", "Gang tay", None, None, None),
            RawItem("11", "a", "Gang tay", "Xanh", "G-A", None),
            RawItem("11", "b", "Gang tay", "Do", "G-B", None),
            RawItem("11", "c", "Gang tay", "Den", "G-C", None),
            RawItem("33", "", "Ao", None, None, None),
            RawItem("33", "x", "Ao", "S", "COMBO", None),
            RawItem("44", "", "Quan", None, None, None),
            RawItem("44", "y", "Quan", "M", "COMBO", None),
        ]
    )


def _rules() -> ProfitRules:
    rules = read_rules(
        [
            RuleRow("sku_cost", "22:v", 7_000),  # item 22: one catalogue variation, one rule
            RuleRow("sku_cost", "11:a", 5_000),  # item 11: three variations, one rule
            RuleRow("sku_cost", "33:x", 100),  # 33 and 44 share the text COMBO, values differ
            RuleRow("sku_cost", "44:y", 200),
        ]
    )
    catalog = _catalog()
    rules = replace(
        rules,
        catalog_variations={
            i: tuple(v.variation_id for v in c.variations) for i, c in catalog.items.items()
        },
    )
    return with_sku_aliases(rules, {"33:x": "COMBO", "44:y": "COMBO"})


def _engine(raw, rules: ProfitRules) -> Decimal | None:
    lines = to_shop_lines([raw], _catalog(), rules)
    costs = resolve_costs(lines, rules)
    key = lines[0].cost_key
    return costs.by_key[key].cogs if costs.cogs_is_real(key) else None


def _picker(rules: ProfitRules, item: str, variation: str = "", sku: str | None = None):
    return unit_cost(rules, item, variation, seller_sku=sku).cogs


def test_empty_variation_and_one_catalogue_variation_is_costed_by_all():
    rules = _rules()
    assert _engine(_raw(1, item_id="22"), replace(rules)) == D(7_000)  # exact scope via catalogue
    assert _picker(rules, "22") == D(7_000)  # the empty-variation line of the same item


def test_empty_variation_and_three_variations_with_one_rule_is_not_costed_by_any():
    rules = _rules()
    # the engine line carries no variation: no sku, no variation sku
    sl = to_shop_lines([_raw(2, item_id="11")], _catalog(), rules)[0]
    assert sl.scope == "11"
    assert _engine(_raw(2, item_id="11"), rules) is None
    assert _picker(rules, "11") is None


def test_a_colliding_alias_is_applied_by_none_and_the_exact_scope_wins_in_both():
    rules = _rules()
    assert "COMBO" not in rules.sku_cost
    assert rules.sku_alias_collisions == {"COMBO": ("33:x", "44:y")}
    assert _picker(rules, "33", "x", sku="COMBO") == D(100)
    assert _picker(rules, "44", "y", sku="COMBO") == D(200)
    assert _engine(_raw(3, item_id="33", variation_sku="COMBO"), rules) == D(100)
    # the bare shared text names no scope: costed by none
    assert _picker(rules, "sku:COMBO", sku="COMBO") is None
    econ = ShopEconomics(sku_cost=dict(rules.sku_cost), product_cost=dict(rules.product_cost))
    est = econ.unit_cost_labelled(sku_id="COMBO", product_id=None, unit_price=D(90_000))
    assert est is not None and est.source == "assumed_one_third"


def test_the_exact_scope_wins_over_an_alias_in_all_three():
    rules = with_sku_aliases(
        ProfitRules(sku_cost={"33:x": D(100), "COMBO": D(5)}), {"33:x": "COMBO"}
    )
    assert rules.sku_cost["COMBO"] == D(5) and rules.sku_cost["33:x"] == D(100)
    assert _picker(rules, "33", "x", sku="COMBO") == D(100)
    assert _engine(_raw(4, item_id="33", variation_sku="COMBO"), rules) == D(100)


def test_the_economics_resolver_uses_the_shared_order_sku_then_product():
    econ = ShopEconomics(sku_cost={"S": D(10)}, product_cost={"P": D(20)})
    sku = econ.unit_cost_labelled(sku_id="S", product_id="P", unit_price=D(90))
    prod = econ.unit_cost_labelled(sku_id="Z", product_id="P", unit_price=D(90))
    none = econ.unit_cost_labelled(sku_id="Z", product_id="Q", unit_price=D(90))
    assert (sku.cost, sku.source) == (D(10), "sku")
    assert (prod.cost, prod.source) == (D(20), "product")
    assert (none.cost, none.source) == (D(30), "assumed_one_third")


def test_the_picker_chip_says_costed_exactly_where_the_engine_costs_the_line():
    rules = _rules()
    ctx = SimpleNamespace(catalog=_catalog(), rules=rules)
    assert _item_has_cost(ctx, "22")[0] is True  # engine: 22 lines are costed
    assert _item_has_cost(ctx, "11") == (False, 1, 3)  # engine: only a:  costed; b, c assumed
    for variation, engine_costed in (("a", True), ("b", False), ("c", False)):
        got = _engine(_raw(5, item_id="11", variation_sku=f"G-{variation.upper()}"), rules)
        assert (got is not None) is engine_costed
        assert unit_cost(rules, "11", variation).known is engine_costed


def test_the_summary_lists_the_colliding_texts_with_their_scopes():
    summary = rules_summary(_rules())
    assert summary["sku_alias_collision_count"] == 1
    assert summary["sku_alias_collisions"] == [{"sku": "COMBO", "scopes": ["33:x", "44:y"]}]
    assert rules_summary(ProfitRules())["sku_alias_collisions"] == []
