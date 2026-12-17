"""ETL-G3 (B10-bento-cogs-input-x): the builder's variation rows and the cost editor read the same
pack for one variation. Synthetic product only."""

from __future__ import annotations

from datetime import date
from decimal import Decimal as D

from juli_backend.services.shop_inputs import cost_editor
from juli_backend.services.shopee_analytics.catalog import ItemInfo, Variation
from juli_backend.services.shopee_analytics.rules_view import ProfitRules
from juli_backend.services.shopee_builder import variations as var
from juli_backend.services.shopee_profit.fees import FeeSchedule

INFO = ItemInfo(
    "3001",
    "Hộp cơm",
    variations=(
        Variation("v3", "Combo 3 hộp", "B3"),
        Variation("v30", "30 hộp", "B30"),
    ),
)
SNAPS = [
    {"variation_id": "v3", "list_price": D(300_000), "current_price": D(300_000), "stock": 9},
    {"variation_id": "v30", "list_price": D(900_000), "current_price": D(900_000), "stock": 9},
]


def test_the_builder_row_and_the_cost_editor_agree_on_a_pack_unknown_variation():
    rules = ProfitRules()
    built = {
        r["variation_id"]: r
        for r in var.variation_rows(
            "3001", INFO, SNAPS, rules=rules, schedule=FeeSchedule(()), on=date(2026, 10, 7)
        )
    }
    editor = cost_editor.editor_rows(
        "3001",
        [{"variation_id": v, "name": r["name"], "sku": r["sku"]} for v, r in built.items()],
        rules,
        cost_editor.shop_rules.ShopRules(),
    )
    editor_by = {r["variation_id"]: r for r in editor["variations"]}
    for vid in ("v3", "v30"):
        assert built[vid]["pack_source"] == editor_by[vid]["pack_source"], vid
