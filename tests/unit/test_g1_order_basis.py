"""ETL-G1 gap 6 (Q217, D326, D611): every funnel / ROAS metric declares the đơn basis it counts,
and a ratio of placed against confirmed đơn is withheld, never a mixed number.

The withhold runs on the operands a ratio is actually given (D611): a component's source basis, a
derived part's declared ``bases`` entry, or the parts a metric is computed from -- so the voucher
threshold card (step 4 hands in a confirmed-basis cost) keeps its figure. The basis is a qualifier
beside the value; the labels Chat's traffic table shows stay as they are (D433).
"""

from __future__ import annotations

from decimal import Decimal as D
from typing import Any

from juli_backend.services.analytics_agent import registry_reads
from juli_backend.services.analytics_agent.labels import METRICS_VI
from juli_backend.services.metrics import compute
from juli_backend.services.metrics.components import COMPONENTS
from juli_backend.services.metrics.registry import METRICS, OrderBasis, Platform
from juli_backend.services.shopee_analytics import funnel

CONFIRMED = {
    "orders",
    "aov",
    "ctor",
    "orders_per_add_to_cart",
    "items_per_order",
    "roas_break_even",
    "ctor_ads",
    "cpa",  # ads_orders: the traffic overlay's confirmed đơn (components.py)
}
PLACED = {"roas", "roas_direct", "placed_ad_gmv"}
NO_ORDERS = {"ctr", "add_to_cart_rate", "views", "clicks"}


def test_every_funnel_and_roas_metric_declares_its_order_basis() -> None:
    for m in CONFIRMED:
        assert compute.order_basis_of(m) == "confirmed", m
    for m in PLACED:
        assert compute.order_basis_of(m) == "placed", m
    for m in NO_ORDERS:
        assert compute.order_basis_of(m) is None, m
    # derived rows keep the "derived" source line: no screen source label moves
    assert METRICS["ctor"].sources[Platform.shopee].dataset == "derived"


def test_a_ratio_mixing_placed_and_confirmed_is_withheld_not_labelled() -> None:
    # known-cost doanh thu thực (a component) over a contribution a caller hands in
    def roas_break_even(basis: OrderBasis) -> object:
        return compute.raw_value(
            "roas_break_even",
            {"net_revenue_known": D(1_000_000)},
            given={"contribution": D(250_000)},
            bases={"contribution": basis},
        )

    assert roas_break_even(OrderBasis.placed) is None
    assert roas_break_even(OrderBasis.known_cost) == D(4)
    assert roas_break_even(OrderBasis.none) == D(4)  # a part with no đơn basis mixes nothing


def test_a_planted_mixed_break_even_basket_is_withheld() -> None:
    parts = {
        "voucher_cost": D(300_000),  # voucher_daily: placed đơn
        "voucher_orders": D(30),
        "profit_rate_order_value": D("0.2"),
    }
    mixed = compute.ratio_value(
        "break_even_added_basket", bases={"profit_rate_order_value": OrderBasis.known_cost}, **parts
    )
    assert mixed is None
    # the same parts with no basis on the rate: a number (the withhold is the basis, not the data)
    assert compute.ratio_value("break_even_added_basket", **parts) == D(50_000)


def test_the_voucher_threshold_cards_real_call_keeps_its_value() -> None:
    # step4.threshold_of: -(with − without) on the confirmed base, ÷ the known-cost margin rate
    got = registry_reads.break_even_added_basket(D(10_000), D("0.25"))
    assert got == 40_000.0


def _mixed_divisions(ctx: Any, expr: Any) -> int:
    if isinstance(expr, str):
        return 0
    op, *args = expr
    if op in ("const", "param", "helper"):
        return 0
    here = op == "div" and {"placed", "confirmed"} <= ctx.basis(args[0]) | ctx.basis(args[1])
    return int(here) + sum(_mixed_divisions(ctx, a) for a in args)


def test_no_shipped_ratio_mixes_bases() -> None:
    """With every component handed in, only ``break_even_added_basket`` divides placed by
    confirmed đơn; its one shipped caller declares both parts confirmed (the test above)."""
    everything = {c: D(7) for c in COMPONENTS}
    mixed = {
        metric_id
        for metric_id, metric in METRICS.items()
        if _mixed_divisions(compute._Context(everything, None, {}), metric.formula)
    }
    assert mixed == {"break_even_added_basket"}


def test_the_basis_is_a_qualifier_beside_the_value() -> None:
    assert compute.order_basis_label_vi("ctor") == "đơn đã xác nhận"
    assert compute.order_basis_label_vi("roas") == "đơn đã đặt"
    assert funnel.CTOR_NOTE == "CTOR = đơn đã xác nhận ÷ lượt nhấp"
    assert METRICS["ctor"].label_vi == "CTOR" and METRICS["roas"].label_vi == "ROAS"


def test_chat_traffic_table_labels_are_unchanged() -> None:
    got = {k: METRICS_VI[k] for k in ("views", "ctr", "orders", "ctor", "roas")}
    assert got == {
        "views": "Lượt xem",
        "ctr": "CTR",
        "orders": "Đơn hàng",
        "ctor": "CTOR",
        "roas": "ROAS",
    }
