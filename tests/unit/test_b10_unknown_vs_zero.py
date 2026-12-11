"""TD-20 (G3): a missing cost / ads GMV is unknown, never 0."""

from __future__ import annotations

from datetime import date
from decimal import Decimal as D
from types import SimpleNamespace

from juli_backend.services.optimize_product import kpi_channel
from juli_backend.services.optimize_product.daily_funnel import ChannelTraffic, ProductDay
from juli_backend.services.shopee_analytics.rules_view import ProfitRules
from juli_backend.services.shopee_recommendations import generators
from juli_backend.services.shopee_recommendations.unit_cost import unit_cost


def test_a_channel_day_without_gmv_is_left_out_not_zero() -> None:
    key = kpi_channel.CONTENT_TYPE[kpi_channel.CHANNEL_PRODUCT_CARD]
    known = ProductDay(
        date(2026, 1, 1),
        channels={key: ChannelTraffic(impressions=D(10), clicks=D(1), gmv=D(500))},
    )
    unknown = ProductDay(
        date(2026, 1, 2),
        channels={key: ChannelTraffic(impressions=D(10), clicks=D(1), gmv=None)},
    )
    out = kpi_channel.channel_days([known, unknown], kpi_channel.CHANNEL_PRODUCT_CARD)
    assert [r.day for r in out] == [date(2026, 1, 1)]
    assert out[0].gmv == D(500)


def test_a_placeholder_item_is_never_priced_by_a_rule() -> None:
    rules = ProfitRules(sku_cost={"sku:unmapped": D(1000)}, product_cost={"sku:unmapped": D(1000)})
    assert unit_cost(rules, "sku:unmapped").cogs is None
    rules = ProfitRules(product_cost={"123": D(1000)})
    assert unit_cost(rules, "123").cogs == D(1000)


def test_shop_aov_unknown_stays_none() -> None:
    env = SimpleNamespace(metrics=SimpleNamespace(aov=None))
    assert generators._shop_aov(env) is None  # type: ignore[arg-type]
    assert generators.gen_review_voucher(env, None, "1") == []  # type: ignore[arg-type]


def test_top_price_unknown_is_none_not_zero() -> None:
    env = SimpleNamespace(
        skus_of=lambda item: ["a", "b"], current_price=lambda sku: None if sku == "a" else D(7)
    )
    assert generators._top_price(env, "1") == D(7)  # type: ignore[arg-type]
    env2 = SimpleNamespace(skus_of=lambda item: ["a"], current_price=lambda sku: None)
    assert generators._top_price(env2, "1") is None  # type: ignore[arg-type]
