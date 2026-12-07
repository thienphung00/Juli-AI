"""B4 T6 part A: a cost the seller enters reaches the line (the one resolver: ``_unit_cost``).

Synthetic fixtures only. Join misses: a line with an empty ``variation_id``, a ``sku:``
placeholder item, a shared combo SKU text. A line with no real cost stays ASSUMED per line.
"""

from __future__ import annotations

from dataclasses import replace
from datetime import datetime
from decimal import Decimal

from juli_backend.services.ingest.item_ids import UNMAPPED_ITEM
from juli_backend.services.shopee_analytics.catalog import RawItem, build_catalog
from juli_backend.services.shopee_analytics.engine import (
    RawLine,
    build_fee_context,
    cost_coverage,
    profit_pairs,
    resolve_costs,
    to_shop_lines,
)
from juli_backend.services.shopee_analytics.rules_view import (
    ProfitRules,
    RuleRow,
    read_rules,
    rules_summary,
    with_sku_aliases,
)

D = Decimal


def _raw(n: int, **over) -> RawLine:
    base = dict(
        order_ref=f"{n:032x}",
        line_no=0,
        ordered_at=datetime(2026, 10, 3, 10),
        paid_at=datetime(2026, 10, 3, 10),
        status="delivered",
        item_id="11",
        sku=None,
        variation_sku=None,
        qty=1,
        original_price=D(99_000),
        deal_price=D(90_000),
        shop_voucher_share=D(0),
        bundle_discount=D(0),
        promo_kind="discount",
        voucher_code=None,
        affiliate=False,
        commission=None,
        fee_fixed=None,
        fee_service=None,
        fee_payment=None,
        fee_other=None,
        buyer_shipping_fee=None,
        bank_promo=None,
        ad_attributed=None,
    )
    return RawLine(**{**base, **over})


def _catalog():
    # item 11 has two variations the line cannot be matched to (no SKU on the line)
    return build_catalog(
        [
            RawItem("11", "", "Gang tay", None, None, None),
            RawItem("11", "a", "Gang tay", "Xanh", "G-A", None),
            RawItem("11", "b", "Gang tay", "Do", "G-B", None),
            RawItem("22", "", "Nuoc", None, None, None),
            RawItem("22", "v", "Nuoc", "Chai", "N-V", None),
        ]
    )


def _cost(raw: RawLine, rules: ProfitRules):
    lines = to_shop_lines([raw], _catalog(), rules)
    assert len(lines) == 1
    costs = resolve_costs(lines, rules)
    return lines[0], costs


# ----------------------------------------------------------------------- T6-J1: empty variation


def test_a_line_with_no_variation_takes_the_product_cost():
    rules = read_rules([RuleRow("product_cost", "11", 12_000)])
    sl, costs = _cost(_raw(1), rules)
    assert sl.variation_id == ""
    assert costs.by_key[sl.cost_key].cogs == D(12_000)
    assert costs.cogs_is_real(sl.cost_key) is True


def _with_catalogue(rules: ProfitRules, catalog) -> ProfitRules:
    """What the loader adds: the variation ids the catalogue lists per item."""
    return replace(
        rules,
        catalog_variations={
            i: tuple(v.variation_id for v in c.variations) for i, c in catalog.items.items()
        },
    )


class _Line:
    """The few ShopLine fields ``resolve_costs`` reads, for a line with no variation."""

    def __init__(self, item: str) -> None:
        from juli_backend.services.shopee_profit.order_profit import OrderLine

        self.line = OrderLine(
            order_id="o1",
            sku=item,
            product_id=item,
            order_date=datetime(2026, 10, 3).date(),
            qty=1,
            original_price=D(99_000),
            deal_price=D(90_000),
        )
        self.cost_key = item
        self.ordered_on = self.line.order_date
        self.components = ()
        self.scope = item
        self.base_key = item
        self.pack_count = 1
        self.pack_source = "single"
        self.vat = None


def _lone(rules: ProfitRules, item: str = "22"):
    costs = resolve_costs([_Line(item)], rules)
    return costs.by_key[item].cogs, costs.cogs_source[item]


def test_a_line_with_no_variation_takes_the_rule_of_an_item_with_exactly_one_variation():
    rules = ProfitRules(sku_cost={"22:v": D(7_000)}, catalog_variations={"22": ("v",)})
    assert _lone(rules) == (D(7_000), "real")


def test_a_lone_rule_among_three_catalogue_variations_stays_assumed():
    rules = ProfitRules(sku_cost={"22:v": D(7_000)}, catalog_variations={"22": ("v", "w", "x")})
    assert _lone(rules) == (D(33_000), "assumed")


def test_an_item_the_catalogue_does_not_list_stays_assumed_even_with_one_rule():
    assert _lone(ProfitRules(sku_cost={"22:v": D(7_000)})) == (D(33_000), "assumed")


def test_one_catalogue_variation_without_a_rule_stays_assumed():
    rules = ProfitRules(sku_cost={"22:other": D(7_000)}, catalog_variations={"22": ("v",)})
    assert _lone(rules) == (D(33_000), "assumed")


def test_the_loader_view_of_the_catalogue_lists_each_items_variation_ids():
    catalog = _catalog()
    rules = _with_catalogue(ProfitRules(), catalog)
    assert rules.catalog_variations["11"] == ("a", "b")
    assert rules.catalog_variations["22"] == ("v",)


def test_a_variation_line_of_a_lone_variation_item_resolves_by_its_exact_scope():
    rules = _with_catalogue(read_rules([RuleRow("sku_cost", "22:v", 7_000)]), _catalog())
    sl, costs = _cost(_raw(2, item_id="22"), rules)
    assert sl.variation_id == "v"
    assert costs.by_key[sl.cost_key].cogs == D(7_000)


def test_several_variation_rules_and_no_product_cost_stay_assumed():
    rules = _with_catalogue(
        read_rules([RuleRow("sku_cost", "11:a", 7_000), RuleRow("sku_cost", "11:b", 9_000)]),
        _catalog(),
    )
    sl, costs = _cost(_raw(1), rules)
    assert costs.by_key[sl.cost_key].cogs == D(33_000)
    assert costs.cogs_source[sl.cost_key] == "assumed"


def test_the_product_cost_wins_over_the_only_variation_rule():
    rules = _with_catalogue(
        read_rules([RuleRow("sku_cost", "11:a", 7_000), RuleRow("product_cost", "11", 5_000)]),
        _catalog(),
    )
    sl, costs = _cost(_raw(1), rules)
    assert costs.by_key[sl.cost_key].cogs == D(5_000)


def test_a_variation_rule_of_another_item_never_reaches_the_line():
    rules = _with_catalogue(
        read_rules([RuleRow("sku_cost", "22:v", 7_000), RuleRow("sku_cost", "111:x", 3_000)]),
        _catalog(),
    )
    sl, costs = _cost(_raw(1), rules)  # item 11: "111:x" shares only a text prefix
    assert costs.cogs_source[sl.cost_key] == "assumed"


# ----------------------------------------------------------------------- T6-J2: placeholders


def test_a_placeholder_item_line_is_assumed_and_never_matches_a_variation_rule():
    rules = _with_catalogue(
        read_rules(
            [RuleRow("sku_cost", f"{UNMAPPED_ITEM}:x", 7_000), RuleRow("sku_cost", "11:a", 7_000)]
        ),
        _catalog(),
    )
    rules = replace(rules, catalog_variations={**rules.catalog_variations, UNMAPPED_ITEM: ("x",)})
    sl, costs = _cost(_raw(1, item_id=UNMAPPED_ITEM, sku="UNKNOWN-SKU"), rules)
    assert sl.product_id == UNMAPPED_ITEM
    assert costs.by_key[sl.cost_key].cogs == D(33_000)
    assert costs.cogs_source[sl.cost_key] == "assumed"
    assert costs.cogs_is_real(sl.cost_key) is False


def test_the_unmapped_placeholder_with_no_sku_does_not_crash_the_resolver():
    sl, costs = _cost(_raw(1, item_id=UNMAPPED_ITEM), read_rules([]))
    assert costs.cogs_source[sl.cost_key] == "assumed"


# ----------------------------------------------------------------------- T6-J3: shared combo SKU


def _two_variations_one_combo_sku():
    rules = ProfitRules(sku_cost={"11:a": D(100), "22:v": D(200)})
    return with_sku_aliases(rules, {"11:a": "COMBO", "22:v": "COMBO"})


def test_a_shared_sku_text_is_a_collision_and_is_listed():
    rules = _two_variations_one_combo_sku()
    assert rules.sku_alias_collisions == {"COMBO": ("11:a", "22:v")}
    assert rules_summary(rules)["sku_alias_collision_count"] == 1
    assert "COMBO" not in rules.sku_cost  # the first one winning would be a guess


def test_the_same_value_under_a_shared_sku_text_is_not_a_collision():
    rules = with_sku_aliases(
        ProfitRules(sku_cost={"11:a": D(100), "22:v": D(100)}), {"11:a": "COMBO", "22:v": "COMBO"}
    )
    assert rules.sku_cost["COMBO"] == D(100)
    assert rules.sku_alias_collisions == {}


def test_the_exact_variation_rule_wins_over_a_colliding_sku_text():
    rules = _two_variations_one_combo_sku()
    line = _raw(1, item_id="22", variation_id="v", sku="COMBO")
    sl, costs = _cost(line, rules)
    assert sl.scope == "22:v" and costs.by_key[sl.cost_key].cogs == D(200)
    # a line that names only the shared text matches neither rule: assumed, not the first's
    sl, costs = _cost(_raw(2, item_id="sku:COMBO", sku="COMBO"), rules)
    assert costs.cogs_source[sl.cost_key] == "assumed"


def test_an_explicit_seller_sku_rule_still_wins_over_an_alias():
    rules = with_sku_aliases(
        ProfitRules(sku_cost={"11:a": D(100), "COMBO": D(5)}), {"11:a": "COMBO"}
    )
    assert rules.sku_cost["COMBO"] == D(5)


# ------------------------------------------------------------ T6-J4: per line, not per shop


def test_the_cost_flag_flips_per_line_never_per_shop():
    rules = read_rules([RuleRow("sku_cost", "11:a", 30_000)])
    catalog = _catalog()
    lines = to_shop_lines(
        [
            _raw(1, variation_id="a", sku="G-A"),
            _raw(2, item_id="22", variation_id="v", sku="N-V"),
        ],
        catalog,
        rules,
    )
    costs = resolve_costs(lines, rules)
    real_key, assumed_key = lines[0].cost_key, lines[1].cost_key
    assert costs.cogs_is_real(real_key) is True
    assert costs.cogs_is_real(assumed_key) is False
    cov = cost_coverage(profit_pairs(lines, costs, build_fee_context(["11", "22"], catalog)), costs)
    assert cov.real > 0 and cov.assumed > 0 and cov.real == cov.assumed
