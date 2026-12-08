"""B7-cost-tab-no-sales: the product page's Chi phí & giá sàn tab shows the entered giá vốn of a
product with no order line in the window (one row per catalogue variation, one order at today's
price), never the 1/3 assumption, and nothing that only orders give."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from types import SimpleNamespace

from juli_backend.services.shopee_analytics.catalog import Catalog, ItemInfo, Variation
from juli_backend.services.shopee_analytics.engine import FeeContext
from juli_backend.services.shopee_analytics.loaders import ItemHeader
from juli_backend.services.shopee_analytics.product import catalogue_cost_rows
from juli_backend.services.shopee_analytics.rules_view import ProfitRules

ITEM = "1001"
VAR = "2002"
END = date(2026, 12, 7)


@dataclass
class _Window:
    end: date


def _ctx(variations: tuple[Variation, ...], **rules: object) -> SimpleNamespace:
    catalog = Catalog()
    catalog.items[ITEM] = ItemInfo(
        item_id=ITEM, name="Túi", seller_sku="P1", status="normal", variations=variations
    )
    profit_rules = ProfitRules(
        catalog_variations={ITEM: tuple(v.variation_id for v in variations)}, **rules
    )
    return SimpleNamespace(catalog=catalog, rules=profit_rules)


def _view() -> SimpleNamespace:
    return SimpleNamespace(fees=FeeContext(), window=_Window(END))


def _snap(price: str = "100000") -> ItemHeader:
    return ItemHeader(item_id=ITEM, list_price=Decimal(price), current_price=Decimal(price))


def test_a_cost_saved_on_the_only_variation_shows_with_no_sale() -> None:
    ctx = _ctx((Variation(VAR, None, None),), sku_cost={f"{ITEM}:{VAR}": Decimal("30000")})
    [row] = catalogue_cost_rows(_view(), ctx, ITEM, _snap())  # type: ignore[arg-type]
    assert row["sku"] == "P1"
    assert row["variation_id"] == VAR
    assert row["cost"]["cogs_per_unit"] == 30000
    assert row["cost"]["label"] is None
    assert row["units"] == 0
    assert row["selling_price"] == 100000
    assert row["waterfall_per_unit"]["cogs"] == 30000
    assert row["waterfall_per_unit"]["net_revenue"] == 100000
    assert row["price_margin_pct"] is not None
    assert row["floor"] is not None
    assert row["floor"]["absolute"] is not None
    # only orders give these
    assert row["waterfall_per_unit"]["ads"] is None
    assert row["waterfall_per_unit"]["commission"] is None
    assert row["final_margin_pct"] is None


def test_an_item_without_variations_takes_its_product_cost() -> None:
    ctx = _ctx((), product_cost={ITEM: Decimal("20000")})
    [row] = catalogue_cost_rows(_view(), ctx, ITEM, _snap())  # type: ignore[arg-type]
    assert row["variation_id"] is None
    assert row["cost"]["cogs_per_unit"] == 20000


def test_no_entered_cost_is_never_the_one_third_assumption() -> None:
    ctx = _ctx((Variation(VAR, "Đỏ", "S1"), Variation("2003", "Xanh", "S2")))
    rows = catalogue_cost_rows(_view(), ctx, ITEM, _snap())  # type: ignore[arg-type]
    assert [r["sku"] for r in rows] == ["S1", "S2"]
    assert all(r["cost"]["cogs_per_unit"] is None for r in rows)
    assert all(r["cost"]["label"] == "chưa tính" for r in rows)
    assert all(r["price_margin_pct"] is None for r in rows)
    assert all(r["price_margin_reason"] == "cost_missing" for r in rows)


def test_an_item_not_in_the_catalogue_has_no_rows() -> None:
    ctx = _ctx(())
    assert catalogue_cost_rows(_view(), ctx, "9999", None) == []  # type: ignore[arg-type]
