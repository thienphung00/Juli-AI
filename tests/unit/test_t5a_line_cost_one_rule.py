"""t5a items 3 and 4: the recommender and its price floor cost a line as the dashboard does.

Synthetic lines only. One rule, ``order_profit.line_cost``: a 0-price line of a key whose giá vốn
is only ASSUMED costs 0; an imported cost applies unchanged; a pack-unknown line takes its own
assumed cost (G3); a priced line is unchanged.
"""

from __future__ import annotations

from decimal import Decimal as D
from types import SimpleNamespace

from juli_backend.services.shopee_analytics.engine import _line_cost, resolve_costs, to_shop_lines
from juli_backend.services.shopee_analytics.rules_view import ProfitRules
from juli_backend.services.shopee_profit.order_profit import profit_lines
from juli_backend.services.shopee_recommendations.env import RecoEnv
from tests.unit.test_etl_g3_cost_pack_unknown import (
    DAY_2,
    KEYED,
    KEYED_RULES,
    _known_raw,
    _unknown_raw,
)
from tests.unit.test_ops_pack_unknown import _raw


def _gift(n: int = 3):
    return _raw(
        order_ref=f"{n:032x}",
        item_id="21",
        sku="K",
        variation_sku="K1",
        variation_id="211",
        variation_name="Hộp lẻ",
        ordered_at=DAY_2,
        paid_at=DAY_2,
        original_price=D(0),
        deal_price=D(0),
    )


def _env_costs(costs):
    return RecoEnv.costs.func(SimpleNamespace(view=SimpleNamespace(costs=costs)))


def test_a_zero_price_assumed_only_line_costs_zero_in_the_recommender_as_on_the_dashboard():
    rules = ProfitRules()  # no imported cost: the key's giá vốn is assumed (1/3 of the list price)
    lines = to_shop_lines([_known_raw(), _gift()], KEYED, rules)
    costs = resolve_costs(lines, rules)
    assert not costs.cogs_is_real("K1")
    pairs = profit_lines([sl.line for sl in lines], _env_costs(costs))
    dashboard = [_line_cost(sl, costs) for sl in lines]
    assert dashboard[1] is not None and dashboard[1].cogs == D(0)
    assert dashboard[0] is not None and dashboard[0].cogs > 0  # the priced line is unchanged
    for sl, (_, pb), cost in zip(lines, pairs, dashboard, strict=True):
        assert pb.cogs == cost.cogs * sl.line.qty


def test_an_imported_cost_applies_unchanged_to_a_zero_price_line_in_the_recommender():
    lines = to_shop_lines([_known_raw(), _gift()], KEYED, KEYED_RULES)
    costs = resolve_costs(lines, KEYED_RULES)
    assert costs.cogs_is_real("K1")
    pairs = profit_lines([sl.line for sl in lines], _env_costs(costs))
    assert [pb.cogs for _, pb in pairs] == [D(20_000), D(20_000)]
    assert [_line_cost(sl, costs).cogs for sl in lines] == [D(20_000), D(20_000)]


def _floor_cost(costs, lines):
    env = SimpleNamespace(view=SimpleNamespace(costs=costs), costs=_env_costs(costs))
    return RecoEnv.sku_cost(env, "K1", [sl.line for sl in lines])


def test_the_floor_of_a_pack_unknown_variation_uses_the_per_line_cost_not_the_key_cost():
    lines = to_shop_lines([_known_raw(), _unknown_raw()], KEYED, KEYED_RULES)
    costs = resolve_costs(lines, KEYED_RULES)
    assert costs.by_key["K1"].cogs == D(20_000)  # the key's real cost
    cost = _floor_cost(costs, lines)  # newest priced line = the pack-unknown one
    assert cost is not None and cost.cogs == D(33_000)
    assert cost.cogs == _line_cost(lines[1], costs).cogs


def test_the_floor_of_a_known_pack_variation_keeps_the_key_cost():
    lines = to_shop_lines([_known_raw()], KEYED, KEYED_RULES)
    costs = resolve_costs(lines, KEYED_RULES)
    cost = _floor_cost(costs, lines)
    assert cost is not None and cost.cogs == D(20_000)


def test_the_commission_floor_of_a_pack_unknown_variation_uses_the_per_line_cost():
    """GAP-reco-price-floor-key-cost: ``_floor_with_commission`` (KOL / affiliate cards) read the
    key's cost; it reads the same per-line cost as ``env.floors`` (``RecoEnv.sku_cost``)."""
    from juli_backend.services.shopee_recommendations.evaluate import _floor_with_commission

    lines = to_shop_lines([_known_raw(), _unknown_raw()], KEYED, KEYED_RULES)
    costs = resolve_costs(lines, KEYED_RULES)
    formula = SimpleNamespace(fixed_per_order=D(0), pct_rate_on_buyer_paid=D("0.1"))

    def floor(sls):
        pairs = [(sl.line, SimpleNamespace(excluded_reason=None, revenue=D(100_000))) for sl in sls]
        env = SimpleNamespace(
            view=SimpleNamespace(
                costs=costs,
                pairs=pairs,
                fees=SimpleNamespace(
                    schedule=lambda _item: SimpleNamespace(formula_on=lambda _d: formula)
                ),
                ads=SimpleNamespace(product_spend={}),
            ),
            as_of=None,
            product=lambda _item: None,
            margin_target_rate=D(0),
            costs=_env_costs(costs),
        )
        env.sku_cost = lambda sku, ls: RecoEnv.sku_cost(env, sku, ls)
        return _floor_with_commission(env, "21", "K1", D(0))

    assert floor(lines[:1]) is not None
    # newest priced line = the pack-unknown one: its assumed 33,000, not the key's 20,000
    assert floor(lines) > floor(lines[:1])


def test_the_floor_cost_of_a_mixed_sku_is_its_newest_priced_line_and_ties_take_the_later_line():
    """A SKU with pack-known and pack-unknown lines: the newest priced line decides (the line its
    list price comes from); on the same day the later line wins, as ``_newer_list_price``."""
    known, unknown = _known_raw(), _unknown_raw()
    lines = to_shop_lines([known, unknown], KEYED, KEYED_RULES)
    costs = resolve_costs(lines, KEYED_RULES)
    # unknown is the newer day: its assumed cost
    assert _floor_cost(costs, lines).cogs == D(33_000)
    # same day: the later line wins in both orders
    same_day = [_known_on_day_2(), _unknown_raw()]
    sl = to_shop_lines(same_day, KEYED, KEYED_RULES)
    assert _floor_cost(costs, sl).cogs == D(33_000)
    assert _floor_cost(costs, sl[::-1]).cogs == D(20_000)


def _known_on_day_2():
    return _raw(
        order_ref=f"{4:032x}",
        item_id="21",
        sku="K",
        variation_sku="K1",
        variation_id="211",
        variation_name="Hộp lẻ",
        ordered_at=DAY_2,
        paid_at=DAY_2,
    )
