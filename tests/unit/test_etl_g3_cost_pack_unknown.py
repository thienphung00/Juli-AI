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


# ----------------------------------------------------------------------- Postgres (A2)

import pytest  # noqa: E402
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine  # noqa: E402

from juli_backend.core.config.runtime import async_database_url  # noqa: E402
from juli_backend.repositories.shopee_analytics import ShopRulesReadRepo  # noqa: E402
from juli_backend.services.shopee_analytics.loaders import RULE_KEYS_READ  # noqa: E402
from juli_backend.services.shopee_analytics.rules_view import RuleRow, read_rules  # noqa: E402
from juli_backend.services.shopee_recommendations.unit_cost import unit_cost  # noqa: E402
from tests.support.builders import make_tenant  # noqa: E402
from tests.support.postgres import database_url, requires_postgres  # noqa: E402

NAMES = ["1 hộp", "Combo 3 hộp", "30 hộp"]
ROWS_PG = [
    {"variation_id": "v1", "name": NAMES[0], "sku": "P1", "list_price": 100_000},
    {"variation_id": "v3", "name": NAMES[1], "sku": "P3", "list_price": 300_000},
    {"variation_id": "v30", "name": NAMES[2], "sku": "P30", "list_price": 900_000},
]


@pytest.mark.asyncio
@requires_postgres
async def test_a_pack_unknown_variation_saves_its_factor_and_cost_and_profit_reads_cost_x_factor():
    """Postgres (the SQLite `session` fixture would not prove the stored rows): save_pack then
    save_cost, read back through the profit loader's own rules reader and ``unit_cost``."""
    engine = create_async_engine(async_database_url(database_url()))
    try:
        async with engine.connect() as conn:
            outer = await conn.begin()
            session = AsyncSession(bind=conn, expire_on_commit=False)
            try:
                owner, shop = await make_tenant(session)
                before = unit_cost(
                    ProfitRules(), "3001", "v30", variation_name=NAMES[2], sibling_names=NAMES
                )
                assert before.pack_source == "unknown" and before.cogs is None
                await cost_editor.save_pack(
                    session,
                    shop.id,
                    item_id="3001",
                    variation_id="v30",
                    pack=30,
                    rows=ROWS_PG,
                    user_id=owner.id,
                )
                await cost_editor.save_cost(
                    session,
                    shop.id,
                    item_id="3001",
                    variation_ids=["v30"],
                    unit=1647,
                    rows=ROWS_PG,
                    rules=ProfitRules(),
                    user_id=owner.id,
                )
                stored = await ShopRulesReadRepo(session).current(shop.id, RULE_KEYS_READ)
                rules = read_rules(RuleRow(r.rule_key, r.scope_ref, r.value) for r in stored)
                got = unit_cost(rules, "3001", "v30", variation_name=NAMES[2], sibling_names=NAMES)
                assert (got.pack_count, got.pack_source) == (30, "set")
                assert got.cogs == D(1647) * 30 and got.known
            finally:
                await session.close()
                await outer.rollback()
    finally:
        await engine.dispose()
