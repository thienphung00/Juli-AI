"""Batch 4 T8: one policy for missing or unfinished data (owner #318, #322, #323).

A missing real cost falls back to ASSUMED (1/3 of the list price); any OTHER missing operand makes
the order unknown: dropped whole from the profit numerator and denominator, still in GMV and
orders, counted. An unfinished (in transit) or unknown-status order has no fee and no profit, but
is in GMV and orders. Synthetic, made-up figures only.
"""

from __future__ import annotations

from datetime import date
from decimal import Decimal

import pytest

from juli_backend.services.exports.profit_bridge import profit_bridge
from juli_backend.services.shopee_analytics.engine import resolve_costs
from juli_backend.services.shopee_profit.ladder import unknown_orders
from juli_backend.services.shopee_profit.order_profit import (
    OrderLine,
    OrderStatus,
    SkuCost,
    line_profit,
    status_from_stored,
)
from juli_backend.services.shopee_profit.shop_profit import (
    AdCampaign,
    known_cost_profit,
    shop_profit,
    unknown_order_count,
)
from tests.unit.test_b1202_export_bridge_days import _bridge_view

D = Decimal
DAY = date(2026, 11, 3)
COST = SkuCost(sku="S", cogs=D(30_000), packaging=D(1_000))


def _line(order: str, **over) -> OrderLine:
    base = dict(
        order_id=order,
        sku="S",
        product_id="P",
        order_date=DAY,
        qty=1,
        original_price=D(100_000),
        deal_price=D(100_000),
        actual_fees=D(10_000),
    )
    base.update(over)
    return OrderLine(**base)


def _pair(order: str, cost: SkuCost | None = COST, **over):
    ln = _line(order, **over)
    return ln, line_profit(ln, cost)


def _figure(pairs):
    sp = shop_profit(pairs, campaigns=[AdCampaign("c", D(0))], product_ad_spend={})
    return known_cost_profit(sp, pairs, D(sum(ln.order_value for ln, _ in pairs)), None)


# --------------------------------------------------------------------- T8-5: the read side


def test_a_stored_status_outside_the_vocabulary_or_null_is_unknown_not_in_transit():
    assert status_from_stored(None) is OrderStatus.UNKNOWN
    assert status_from_stored("awaiting_magic") is OrderStatus.UNKNOWN
    assert status_from_stored("pending") is OrderStatus.IN_TRANSIT  # a real not-yet-delivered one
    assert status_from_stored("delivered") is OrderStatus.DELIVERED


def test_an_unknown_status_line_has_no_profit_and_is_counted_as_unknown():
    ln, pb = _pair("u1", status=OrderStatus.UNKNOWN)
    assert pb.excluded_reason == "status_unknown"
    assert pb.contribution is None
    assert unknown_order_count([(ln, pb)]) == 1


# --------------------------------------------------------------------- T8-2: missing operands


def test_a_known_order_is_the_baseline_with_zero_unknown():
    kp = _figure([_pair("k1")])
    assert (kp.orders, kp.unknown_orders) == (1, 0)
    assert kp.profit is not None


MISSING = {
    "fee": dict(actual_fees=None),
    "discount": dict(voucher_unknown=True),
    "affiliate_commission": dict(affiliate=True, commission=None),
}


@pytest.mark.parametrize("operand", sorted(MISSING))
def test_an_order_with_one_missing_operand_is_dropped_whole_but_kept_in_gmv(operand):
    known, unknown = _pair("k1"), _pair("x1", **MISSING[operand])
    only_known = _figure([known])
    both = _figure([known, unknown])
    assert unknown[1].contribution is None
    assert unknown_orders([known, unknown]) == {"x1"}
    # dropped whole from the numerator AND the denominator: the figure is the known order's
    assert (both.profit, both.margin_pct, both.buyer_paid) == (
        only_known.profit,
        only_known.margin_pct,
        only_known.buyer_paid,
    )
    # still counted: GMV of both, one unknown order shown beside the coverage
    assert both.unknown_orders == 1
    assert both.orders == 1
    assert sum(ln.order_value for ln, _ in [known, unknown]) == D(200_000)


def test_a_missing_real_cost_is_assumed_one_third_not_unknown():
    ln = _line("a1")
    costs = resolve_costs([_ShopLine(ln)], _rules())
    assert costs.by_key["S"].cogs == D(33_333)  # 1/3 of the 100.000 list price, whole dong
    assert costs.cogs_is_real("S") is False
    assert costs.cogs_source["S"] == "assumed"


def test_a_real_cost_wins_over_the_assumed_third():
    from juli_backend.services.shopee_analytics.rules_view import ProfitRules

    costs = resolve_costs([_ShopLine(_line("a1"))], ProfitRules(sku_cost={"S": D(20_000)}))
    assert costs.by_key["S"].cogs == D(20_000)
    assert costs.cogs_is_real("S") is True


def test_the_two_cost_resolvers_agree_on_the_third_and_differ_only_by_the_margin_rule():
    from juli_backend.services.shop_rules.economics import ShopEconomics

    engine = resolve_costs([_ShopLine(_line("a1"))], _rules()).by_key["S"].cogs
    plain = ShopEconomics().unit_cost_labelled(sku_id=None, product_id=None, unit_price=D(100_000))
    assert plain is not None and plain.source == "assumed_one_third"
    assert round(plain.cost) == engine  # same guess without a default margin
    # the difference (T8-1, listed): economics.py honours default_gross_margin_pct, the engine
    # has no such input and keeps the 1/3 ratio
    margin = ShopEconomics(default_gross_margin_pct=D(50)).unit_cost_labelled(
        sku_id=None, product_id=None, unit_price=D(100_000)
    )
    assert margin is not None and margin.cost == D(50_000)
    assert margin.source == "default_margin_rule"


def _rules():
    from juli_backend.services.shopee_analytics.rules_view import ProfitRules

    return ProfitRules()


class _ShopLine:
    """The few ShopLine fields ``resolve_costs`` reads."""

    def __init__(self, line: OrderLine) -> None:
        self.line = line
        self.cost_key = line.sku
        self.ordered_on = line.order_date
        self.components = ()
        self.scope = None
        self.base_key = None
        self.pack_count = 1
        self.pack_source = "single"
        self.vat = None


# --------------------------------------------------------------------- T8-3: bridge = ladder


def test_the_bridge_ladder_and_shop_figure_drop_the_same_unknown_order():
    pairs = [_pair("k1"), _pair("x1", actual_fees=None)]
    kp = _figure(pairs)
    view = _bridge_view(pairs, 200_000)
    b = profit_bridge(view)
    assert unknown_orders(pairs) == {"x1"}
    assert b.known_orders == kp.orders == 1
    assert b.unknown_orders == kp.unknown_orders == 1
    assert b.revenue == float(sum(pb.revenue for ln, pb in pairs if ln.order_id == "k1"))


# --------------------------------------------------------------------- T8-4: unfinished orders


def test_an_in_transit_order_is_in_gmv_with_no_fee_and_no_profit():
    done, moving = _pair("k1"), _pair("t1", status=OrderStatus.IN_TRANSIT)
    assert moving[1].fees_total is None
    assert moving[1].profit is None
    assert moving[1].excluded_reason == "no_fee_no_profit"
    kp = _figure([done, moving])
    assert kp.profit == _figure([done]).profit
    assert kp.unknown_orders == 0  # in transit has its own ids, it is not an unknown order
    assert sum(ln.order_value for ln, _ in [done, moving]) == D(200_000)


# --------------------------------------------------------------------- T8-7: the delivered row


def test_delivered_revenue_is_blank_when_the_refund_total_is_unknown():
    pairs = [_pair("k1")]
    b = profit_bridge(_bridge_view(pairs, 100_000, cancelled=(D(0), 0)))
    assert b.refund_gmv is None
    assert b.paid_success is None


# --------------------------------------------------------------------- T8-9: unmapped item ids


def test_a_line_whose_sku_the_catalogue_does_not_know_gets_the_one_unmapped_item_id():
    from types import SimpleNamespace

    from juli_backend.services.ingest.item_ids import UNMAPPED_ITEM, is_placeholder_item
    from juli_backend.services.ingest.writers import _line_item

    def row(**kw: str) -> SimpleNamespace:
        return SimpleNamespace(
            sku=kw.get("sku"), variation_sku=kw.get("variation_sku"), variation_name=None
        )

    for sku in ("ABC-1", "XYZ-9"):
        assert _line_item(row(sku=sku), {}) == (UNMAPPED_ITEM, "")  # never the raw SKU label
    assert _line_item(row(), {})[0] == "sku:unknown"  # no SKU at all: the read-days hole
    assert _line_item(row(sku="unresolved_item"), {})[0] == "sku:unresolved_item"
    assert is_placeholder_item(UNMAPPED_ITEM)


def test_a_placeholder_item_has_no_category_and_no_learned_fee_rate():
    from juli_backend.services.ingest.item_ids import UNMAPPED_ITEM
    from juli_backend.services.shopee_analytics.engine import build_fee_context

    class _Cat:
        items = {UNMAPPED_ITEM: type("I", (), {"category_path": ["1", "2"]})()}

        def name(self, item_id):
            return "n"

    seen = build_fee_context(
        [UNMAPPED_ITEM], _Cat(), item_rates={UNMAPPED_ITEM: D("9")}
    ).rate_by_item[UNMAPPED_ITEM]
    plain = build_fee_context(
        [UNMAPPED_ITEM], type("C", (), {"items": {}, "name": lambda s, i: "n"})()
    )
    assert seen.rate == plain.rate_by_item[UNMAPPED_ITEM].rate  # the learned 9 % is ignored


# --------------------------------------------------------------------- T8-7: the other surfaces


def test_chat_coverage_words_carry_the_unknown_count_only_when_there_is_one():
    from juli_backend.services.analytics_agent.entities import coverage_vi

    base = {"known_orders": 4, "known_gmv_share_pct": 80.0}
    assert "chưa rõ" not in coverage_vi(base)
    assert coverage_vi({**base, "unknown_orders": 2}).endswith(", 2 đơn chưa rõ")
    assert coverage_vi({"known_orders": 4, "unknown_orders": 1}) == (
        "trên 4 đơn có chi phí, 1 đơn chưa rõ"
    )


def test_the_export_profit_title_names_the_unknown_orders():
    from tests.unit.test_b1202_export_bridge_days import _sheet_rows

    pairs = [_pair("k1"), _pair("x1", actual_fees=None)]
    ws, rows = _sheet_rows(profit_bridge(_bridge_view(pairs, 200_000)))
    titles = [label for label in rows if str(label).startswith("LỢI NHUẬN (")]
    assert len(titles) == 1
    assert "1 đơn đủ chi phí" in titles[0]
    assert titles[0].endswith(", 1 đơn chưa rõ)")


# --------------------------------------------------------------------- T8-2 round 2: ads, refund


def test_a_missing_ad_allocation_keeps_the_order_in_profit_by_owner_decision():
    # owner #327 (5): the shop profit charges ALL ad spend at shop level, so a line whose ad
    # share cannot be split is not an unknown order; only that line's own profit is None
    ads = _pair("a1", ad_attributed=True)
    assert ads[1].missing == ("ads_allocation",)
    assert ads[1].contribution is not None and ads[1].profit is None
    both = _figure([_pair("k1"), ads])
    assert (both.orders, both.unknown_orders) == (2, 0)


def test_a_refund_with_no_settlement_row_is_outside_profit_and_not_a_guess():
    # the refund cost is max(0, -payout) of the settlement row; no row = no cost yet, so the
    # order is outside the profit base (like in transit), never charged 0 as if it were known
    done = _pair("k1")
    refund = _pair("r1", status=OrderStatus.REFUNDED_ACCEPTED)
    assert refund[1].excluded_reason == "no_fee_no_profit"
    assert refund[1].contribution is None and refund[1].profit is None
    both = _figure([done, refund])
    assert (both.profit, both.margin_pct, both.buyer_paid) == (
        _figure([done]).profit,
        _figure([done]).margin_pct,
        _figure([done]).buyer_paid,
    )
    assert both.orders == 1  # the refund order is not a sale (glossary: refund statuses)


# --------------------------------------------------------------------- round 3: unknown-status GMV


def _unknown_status_view():
    pairs = [
        _pair("d1"),
        _pair("t1", status=OrderStatus.IN_TRANSIT),
        _pair("r1", status=OrderStatus.REFUNDED_ACCEPTED),
        _pair("u1", status=OrderStatus.UNKNOWN),
    ]
    return pairs, _bridge_view(pairs, 400_000, cancelled=(D(0), 0))


def test_unknown_status_gmv_is_its_own_component_and_not_delivered_revenue():
    pairs, view = _unknown_status_view()
    b = profit_bridge(view)
    assert b.unknown_status_gmv == 100_000 and b.unknown_status_orders == 1
    assert b.paid_success == 100_000  # only the delivered order; the unknown one is not guessed
    assert b.gmv - b.lost_gmv - b.pending_gmv - b.refund_gmv - b.unknown_status_gmv == (
        b.paid_success
    )


def test_unknown_status_gmv_is_out_of_delivered_on_the_sale_line_headline_too():
    pairs = [_pair("d1"), _pair("u1", status=OrderStatus.UNKNOWN)]
    view = _bridge_view(pairs, 200_000)
    view.gmv_from_totals = False
    b = profit_bridge(view)
    assert (b.unknown_status_gmv, b.paid_success) == (100_000, 100_000)


def test_no_unknown_status_leaves_the_delivered_figure_as_it_was():
    pairs = [_pair("d1"), _pair("t1", status=OrderStatus.IN_TRANSIT)]
    view = _bridge_view(pairs, 200_000)
    view.gmv_from_totals = False
    b = profit_bridge(view)
    assert (b.unknown_status_gmv, b.unknown_status_orders, b.paid_success) == (0, 0, 100_000)


def test_the_registry_delivered_revenue_subtracts_the_unknown_status_gmv():
    from juli_backend.services.metrics import METRICS
    from juli_backend.services.metrics.compute import raw_value

    comps = {
        "gmv": D(400_000),
        "cancelled_gmv": D(0),
        "in_transit_gmv": D(100_000),
        "returned_gmv": D(100_000),
        "unknown_status_gmv": D(100_000),
    }
    assert "unknown_status_gmv" in METRICS["delivered_revenue"].components
    assert raw_value("delivered_revenue", comps) == D(100_000)
    # an unknown component stays unknown (a dash), never 0
    assert raw_value("delivered_revenue", {**comps, "unknown_status_gmv": None}) is None


def test_the_export_shows_the_unknown_status_row_only_when_there_is_one():
    from tests.unit.test_b1202_export_bridge_days import _sheet_rows

    pairs, view = _unknown_status_view()
    ws, rows = _sheet_rows(profit_bridge(view))
    label = next(k for k in rows if str(k).startswith("− Đơn chưa rõ trạng thái"))
    assert ws.cell(rows[label], 2).value == -100_000
    assert ws.cell(rows[label], 4).value == 1
    clean = _bridge_view([_pair("d1")], 100_000)
    _, rows2 = _sheet_rows(profit_bridge(clean))
    assert not any(str(k).startswith("− Đơn chưa rõ trạng thái") for k in rows2)


# --------------------------------------------------------------------- round 3: the count shown


def test_the_chat_voucher_count_includes_unknown_status_orders_like_the_export():
    from types import SimpleNamespace

    from juli_backend.services.analytics_agent.data_service import voucher_figures_of

    pairs = [
        _pair("k1", shop_voucher_share=D(5_000)),
        _pair("u1", status=OrderStatus.UNKNOWN, shop_voucher_share=D(5_000)),
    ]
    figures = voucher_figures_of(SimpleNamespace(pairs=pairs))
    assert (figures["orders"], figures["known_orders"], figures["unknown_orders"]) == (2, 1, 1)


def test_the_known_cost_profit_json_and_overview_carry_the_unknown_count_as_a_number():
    kp = _figure([_pair("k1"), _pair("u1", status=OrderStatus.UNKNOWN)])
    assert kp.json()["unknown_orders"] == 1
    assert _figure([_pair("k1")]).json()["unknown_orders"] == 0


async def test_materialize_writes_the_unknown_order_count_only_for_a_day_with_one(session):
    from sqlalchemy import select, update

    from juli_backend.models.shopee_metrics import ShopeeShopMetricsDaily
    from juli_backend.models.shopee_profit import ShopeeOrderLine
    from juli_backend.services.shopee_analytics import materialize
    from tests.support.shopee_analytics import CUR_END, seed_shopee_shop

    seeded = await seed_shopee_shop(session, materialized=False)
    await materialize.rebuild_days(session, seeded.shop_id, [CUR_END])

    async def detail():
        row = (
            await session.execute(
                select(ShopeeShopMetricsDaily).where(
                    ShopeeShopMetricsDaily.shop_id == seeded.shop_id,
                    ShopeeShopMetricsDaily.day == CUR_END,
                )
            )
        ).scalar_one()
        return row.detail or {}

    assert "unknown_order_count" not in await detail()
    done = await session.execute(
        update(ShopeeOrderLine)
        .where(ShopeeOrderLine.shop_id == seeded.shop_id, ShopeeOrderLine.day == CUR_END)
        .values(status=None)
    )
    assert done.rowcount > 0
    await session.flush()
    await materialize.rebuild_days(session, seeded.shop_id, [CUR_END])
    assert (await detail()).get("unknown_order_count", 0) > 0


def test_the_orders_screen_filter_accepts_the_unknown_status():
    import re

    from juli_backend.api.routes.ops_shopee_orders import ops_orders
    from juli_backend.services.shopee_analytics.orders import STATUSES

    assert OrderStatus.UNKNOWN.value in STATUSES
    pattern = f"^({'|'.join(STATUSES)})$"
    assert re.match(pattern, "unknown") and not re.match(pattern, "awaiting_magic")
    assert ops_orders is not None  # the route builds its Query pattern from the same STATUSES
