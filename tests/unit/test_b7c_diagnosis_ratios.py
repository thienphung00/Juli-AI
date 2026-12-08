"""Batch 7 C4 (B7-diagnosis-ratios, D368): add-to-cart rate, orders per add-to-cart, items per
order and refund share are registry metrics; shop_diagnosis reads them. Synthetic figures."""

from __future__ import annotations

from decimal import Decimal

from juli_backend.services.metrics.compute import evaluate
from juli_backend.services.metrics.registry import METRICS
from juli_backend.services.shop_diagnosis.channels import Counts
from juli_backend.services.shop_diagnosis.decomposition import _daily_aov
from juli_backend.services.shopee_profit import registry_ratios


def test_the_four_ratios_are_registry_metrics_with_one_formula_each():
    for metric_id in (
        "add_to_cart_rate",
        "orders_per_add_to_cart",
        "items_per_order",
        "refund_share",
    ):
        assert metric_id in METRICS and not METRICS[metric_id].summable


def test_the_registry_evaluates_each_ratio_and_a_missing_operand_is_none_not_zero():
    comps = {
        "add_to_cart": Decimal(20),
        "clicks": Decimal(100),
        "orders": Decimal(5),
        "units": Decimal(7),
        "gmv": Decimal(1000),
    }
    assert evaluate("add_to_cart_rate", comps).value == Decimal("20.0")
    assert evaluate("orders_per_add_to_cart", comps).value == Decimal("25.0")
    assert evaluate("items_per_order", comps).value == Decimal("1.4")
    assert evaluate("items_per_order", {**comps, "units": None}).value is None
    assert evaluate("add_to_cart_rate", {**comps, "clicks": Decimal(0)}).value is None


def test_counts_reads_the_registry_for_every_diagnosis_ratio():
    c = Counts(
        impressions=1000,
        clicks=100,
        add_to_cart=20,
        sku_orders=5,
        gmv=1000,
        orders=4,
        items_sold=6,
        refunds=50,
    )
    assert c.add_to_cart_rate == 0.2
    assert c.orders_per_add_to_cart == 0.25
    assert c.items_per_order == 1.5
    assert c.refund_share == 0.05
    assert c.add_to_cart_rate == float(registry_ratios.add_to_cart_rate(20, 100))
    zero = Counts(impressions=0, clicks=0, add_to_cart=0, sku_orders=0, gmv=0)
    assert zero.add_to_cart_rate is None and zero.refund_share is None
    assert Counts(add_to_cart=None).orders_per_add_to_cart is None


def test_the_daily_aov_of_the_decomposition_is_the_registry_aov():
    days = [
        Counts(sku_orders=4, gmv=400),
        Counts(sku_orders=0, gmv=0),
        Counts(sku_orders=None, gmv=10),
    ]
    assert _daily_aov(days) == [100.0]
