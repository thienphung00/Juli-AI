"""GAP-sku-page-floor-key-cost (owner Q212 A): the SKU page and the recommender pick a SKU's giá
vốn by ONE rule, ``order_profit.sku_cost``: the per-line cost of its newest priced sold line,
else the key cost. Before, the page read the key cost, so a pack-unknown variation (its own
assumed cost, G3) had a page floor and a "real" cost the recommender did not have.

The fixture is the G3 one (``test_etl_g3_cost_pack_unknown``): key K1 of product 21 has a real
cost on its known single-pack line (20,000) and a newer pack-unknown line held at its own
assumed cost (1/3 of the 99,000 list price = 33,000).
"""

from __future__ import annotations

from dataclasses import replace
from datetime import date
from decimal import Decimal as D
from types import SimpleNamespace
from typing import Any, cast

from juli_backend.services.shopee_analytics import product
from juli_backend.services.shopee_analytics.engine import build_fee_context, profit_pairs
from juli_backend.services.shopee_profit.floor import FloorInputs, compute_floor
from juli_backend.services.shopee_recommendations.env import RecoEnv
from tests.unit.test_etl_g3_cost_pack_unknown import KEYED, _known_raw, _unknown_raw, _view

AS_OF = date(2026, 10, 4)


def _shop(raws):
    lines, costs = _view(raws)
    fees = build_fee_context(["21"], KEYED)
    pairs = profit_pairs(lines, costs, fees)
    view = SimpleNamespace(costs=costs, pairs=pairs, fees=fees)
    return view, [ln for ln, _ in pairs]


def _floor(cogs: D | None, packaging: D | None) -> object:
    return compute_floor(
        FloorInputs(
            list_price=D(99_000),
            cogs=cogs,
            packaging=packaging,
            fixed_fee_per_order=D(3_000),
            platform_fee_rate=D("0.21"),
            ads_rate=D(0),
            affiliate_rate=D(0),
            target_margin_rate=D("0.10"),
        )
    )


def test_the_page_floor_of_a_pack_unknown_variation_equals_the_recommender_floor() -> None:
    view, lines = _shop([_known_raw(), _unknown_raw()])
    page_cost, page_real = product.page_sku_cost(view, "K1", lines)
    env = RecoEnv(ctx=None, view=view, as_of=AS_OF)
    reco_cost = env.sku_cost("K1", lines)
    assert page_cost is not None and reco_cost is not None
    assert page_cost.cogs == reco_cost.cogs == D(33_000)  # the pack-unknown line's own cost
    assert page_real is False  # "chưa tính" on the page: an assumed giá vốn
    assert _floor(page_cost.cogs, page_cost.packaging) == _floor(
        reco_cost.cogs, reco_cost.packaging
    )
    # what the page read before: the key's real cost, a different floor
    key = view.costs.by_key["K1"]
    assert key.cogs == D(20_000)
    assert _floor(key.cogs, key.packaging) != _floor(page_cost.cogs, page_cost.packaging)


def test_the_page_price_margin_of_a_pack_unknown_variation_is_not_counted_as_real() -> None:
    view, _ = _shop([_known_raw(), _unknown_raw()])
    margin, reason = product.price_margin(view, "21", "K1", D(99_000), D(90_000), AS_OF)
    assert (margin, reason) == (None, "cost_missing")


def test_a_known_pack_variation_keeps_its_real_key_cost_on_the_page() -> None:
    view, lines = _shop([_known_raw()])
    cost, real = product.page_sku_cost(view, "K1", lines)
    assert cost is not None and cost.cogs == D(20_000) and real is True
    margin, reason = product.price_margin(view, "21", "K1", D(99_000), D(90_000), AS_OF)
    assert reason is None and margin is not None


def test_the_shared_pick_takes_the_newest_priced_line_else_the_key_cost() -> None:
    from juli_backend.services.shopee_profit.order_profit import (
        LineCosts,
        newest_priced_line,
        sku_cost,
    )

    view, lines = _shop([_known_raw(), _unknown_raw()])
    known, unknown = lines
    assert newest_priced_line([known, unknown]) is unknown
    assert newest_priced_line([unknown, known]) is unknown  # newer day wins whatever the order
    same_day = [unknown, replace(unknown, order_id="later")]
    assert newest_priced_line(same_day) is same_day[1]  # a tie goes to the later line
    costs = LineCosts(view.costs.by_key, view.costs.unknown_cost, view.costs.real_cogs)
    no_sale = sku_cost("K1", [], costs)
    assert no_sale is not None and no_sale.cogs == D(20_000)  # no sold line: the key cost


def test_the_sku_waterfall_of_a_pack_unknown_variation_reads_the_recommenders_cost_and_floor():
    """The product page's per-SKU block (``product.sku_waterfall``, the floor and cost the seller
    sees) and the recommender's floor (``RecoEnv.floors``) stand on the same cost, the per-line
    cost of the newest priced sold line (``order_profit.sku_cost``), not the key's real cost."""
    from juli_backend.services.shopee_analytics.windows import Window
    from tests.unit.test_etl_g3_cost_pack_unknown import KEYED_RULES

    lines, costs = _view([_known_raw(), _unknown_raw()])
    fees = build_fee_context(["21"], KEYED)
    pairs = profit_pairs(lines, costs, fees)
    view = SimpleNamespace(
        costs=costs,
        pairs=pairs,
        fees=fees,
        lines=lines,
        window=Window(date(2026, 10, 3), AS_OF),
        ads=SimpleNamespace(product_spend={}, known_spend=D(0)),
        profit=SimpleNamespace(products={}),
    )
    ctx = SimpleNamespace(rules=KEYED_RULES)
    (row,) = product.sku_waterfall(cast(Any, view), cast(Any, ctx), "21")
    env = RecoEnv(ctx=cast(Any, ctx), view=cast(Any, view), as_of=AS_OF)
    reco_cost = env.sku_cost("K1", [ln for ln, _ in pairs])
    reco_floor = env.floors("21")["K1"]
    assert reco_cost is not None and reco_cost.cogs == D(33_000)  # the pack-unknown line's own
    assert row["sku"] == "K1"
    assert row["cost"]["cogs_per_unit"] == 33_000  # not the key's real 20,000
    assert row["floor"] is not None
    assert row["floor"]["absolute"] == product.num(reco_floor.absolute_floor)
    assert row["floor"]["operating"] == product.num(reco_floor.operating_floor)
