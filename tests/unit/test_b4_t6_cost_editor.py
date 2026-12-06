"""B4 T6 part B: the picker-driven cost row (unit cost x pack, soft warnings, per variation or
per product, audited writes, the actor taken from the signed-in caller). Synthetic shops only."""

from __future__ import annotations

import uuid
from decimal import Decimal
from types import SimpleNamespace

import pytest
from sqlalchemy import select

from juli_backend.models.run_changes import ShopRule, ShopRuleVersion
from juli_backend.services import shop_rules
from juli_backend.services.shop_inputs import cost_editor
from juli_backend.services.shopee_analytics.rules_view import ProfitRules
from tests.support.api import authenticated_client
from tests.support.builders import make_tenant

D = Decimal

ROWS = [
    {"variation_id": "a", "name": "Hop 1", "sku": "G-A", "list_price": 150_000},
    {"variation_id": "b", "name": "Combo 3 hop", "sku": "G-B", "list_price": 400_000},
]


# ----------------------------------------------------------------------- preview and warnings


def test_the_preview_is_the_unit_cost_times_the_pack_factor_per_variation():
    rules = ProfitRules(pack_count={"11:a": 10})
    previews, warned = cost_editor.preview(rules, "11", "a", D(10_200), ROWS)
    assert previews == [
        {
            "variation_id": "a",
            "pack_count": 10,
            "pack_source": "set",
            "bom": False,
            "total": 102_000,
            "applies": True,
            "list_price": 150_000,
        }
    ]
    assert warned == []  # the glove case: 10.200 x 10 = 102.000, below the list price


def test_the_pack_factor_is_read_from_the_variation_name_when_no_rule_sets_it():
    previews, _ = cost_editor.preview(ProfitRules(), "11", "b", D(50_000), ROWS)
    assert (previews[0]["pack_count"], previews[0]["pack_source"]) == (3, "name")
    assert previews[0]["total"] == 150_000


def test_a_product_level_cost_previews_every_variation_and_a_variation_cost_still_wins():
    rules = ProfitRules(sku_cost={"11:b": D(1_000)})
    previews, _ = cost_editor.preview(rules, "11", None, D(40_000), ROWS)
    by_id = {p["variation_id"]: p for p in previews}
    assert by_id["a"]["applies"] is True and by_id["a"]["total"] == 40_000
    assert by_id["b"]["applies"] is False  # its own sku_cost (x its pack) is what the engine reads


def test_a_cost_about_ten_times_the_stored_one_warns_and_other_ratios_do_not():
    rules = ProfitRules(sku_cost={"11:a": D(10_000)})
    for unit, expected in ((100_000, True), (80_000, True), (120_000, True), (70_000, False)):
        _, warned = cost_editor.preview(rules, "11", "a", D(unit), ROWS)
        assert (cost_editor.WARN_TEN_TIMES in [w["code"] for w in warned]) is expected, unit
    _, warned = cost_editor.preview(rules, "11", "a", D(121_000), ROWS)
    assert cost_editor.WARN_TEN_TIMES not in [w["code"] for w in warned]


def test_unit_times_pack_at_the_list_price_warns_with_the_variation():
    rules = ProfitRules(pack_count={"11:a": 10})
    _, warned = cost_editor.preview(rules, "11", "a", D(15_000), ROWS)  # 150.000 = list price
    assert warned == [
        {
            "code": cost_editor.WARN_AT_OR_ABOVE_PRICE,
            "variation_id": "a",
            "total": 150_000,
            "list_price": 150_000,
        }
    ]


def test_a_variation_that_is_not_the_products_is_refused_and_a_negative_cost_too():
    with pytest.raises(cost_editor.CostEditorError) as unknown:
        cost_editor.preview(ProfitRules(), "11", "zzz", D(1), ROWS)
    assert "Phân loại" in str(unknown.value)
    with pytest.raises(cost_editor.CostEditorError) as negative:
        cost_editor.preview(ProfitRules(), "11", "a", D(-1), ROWS)
    assert "≥ 0" in str(negative.value)


def test_an_empty_variation_id_is_refused_instead_of_writing_the_product_level_cost():
    with pytest.raises(cost_editor.CostEditorError) as empty:
        cost_editor.preview(ProfitRules(), "11", "", D(1), ROWS)
    assert "Phân loại" in str(empty.value)


def test_the_editor_rows_say_where_each_cost_comes_from_and_who_set_it():
    user = uuid.uuid4()
    stored = shop_rules.ShopRules()
    stored.sku_cost["11:a"] = shop_rules.RuleValue(5_000, "seller", user, None)
    stored.product_cost["11"] = shop_rules.RuleValue(7_000, "team", None, None)
    rules = ProfitRules(sku_cost={"11:a": D(5_000)}, product_cost={"11": D(7_000)})
    out = cost_editor.editor_rows("11", ROWS, rules, stored)
    a, b = out["variations"]
    assert (a["cost_source"], a["unit_cost"], a["set_by"], a["set_by_user_id"]) == (
        "variation",
        5_000,
        "seller",
        str(user),
    )
    assert (b["cost_source"], b["unit_cost"], b["pack_count"], b["total"]) == (
        "product",
        7_000,
        3,
        21_000,
    )
    assert out["product_cost"] == 7_000


def test_a_variation_with_no_stored_cost_reads_as_not_set():
    out = cost_editor.editor_rows("11", ROWS, ProfitRules(), shop_rules.ShopRules())
    assert [v["cost_source"] for v in out["variations"]] == [None, None]
    assert [v["has_cost"] for v in out["variations"]] == [False, False]


# ----------------------------------------------------------------------- writes (SQLite)


@pytest.fixture
async def tenant(session):
    owner, shop = await make_tenant(session)
    return SimpleNamespace(id=owner.id), SimpleNamespace(id=shop.id)


async def _versions(session, shop_id, scope):
    stmt = select(ShopRuleVersion).where(
        ShopRuleVersion.shop_id == shop_id, ShopRuleVersion.scope_ref == scope
    )
    return (await session.scalars(stmt.order_by(ShopRuleVersion.version))).all()


async def _save(session, shop_id, user_id, variation_id, unit, rules=None):
    return await cost_editor.save_cost(
        session,
        shop_id,
        item_id="11",
        variation_id=variation_id,
        unit=unit,
        rows=ROWS,
        rules=rules or ProfitRules(),
        user_id=user_id,
    )


@pytest.mark.asyncio
async def test_a_saved_cost_is_a_versioned_write_with_the_editor_reason_and_the_caller(
    session, tenant
):
    owner, shop = tenant
    out = await _save(session, shop.id, owner.id, "a", 12_000)
    assert (out["rule_key"], out["scope_ref"], out["unit_cost"]) == ("sku_cost", "11:a", 12_000)
    assert (out["set_by"], out["set_by_user_id"]) == ("seller", str(owner.id))
    [version] = await _versions(session, shop.id, "11:a")
    assert (version.reason, version.set_by, version.set_by_user_id) == (
        cost_editor.EDITOR_REASON,
        "seller",
        owner.id,
    )
    assert cost_editor.EDITOR_REASON == "cost editor"


@pytest.mark.asyncio
async def test_the_same_value_appends_no_new_version_and_a_new_value_appends_one(session, tenant):
    owner, shop = tenant
    await _save(session, shop.id, owner.id, "a", 12_000)
    await _save(session, shop.id, owner.id, "a", 12_000)
    assert len(await _versions(session, shop.id, "11:a")) == 1
    await _save(session, shop.id, owner.id, "a", 13_000)
    assert [v.version for v in await _versions(session, shop.id, "11:a")] == [1, 2]


@pytest.mark.asyncio
async def test_a_product_level_save_writes_product_cost_and_a_warning_never_blocks(session, tenant):
    owner, shop = tenant
    out = await _save(session, shop.id, owner.id, None, 40_000)
    assert (out["rule_key"], out["scope_ref"]) == ("product_cost", "11")
    rules = ProfitRules(product_cost={"11": D(40_000)})
    out = await _save(session, shop.id, owner.id, None, 400_000, rules)  # x10: soft, still saved
    assert [w["code"] for w in out["warnings"]][:1] == [cost_editor.WARN_TEN_TIMES]
    row = await session.scalar(
        select(ShopRule).where(ShopRule.shop_id == shop.id, ShopRule.rule_key == "product_cost")
    )
    assert row.value == 400_000


@pytest.mark.asyncio
async def test_clearing_a_cost_returns_to_the_fallback_and_says_when_nothing_was_set(
    session, tenant
):
    owner, shop = tenant
    await _save(session, shop.id, owner.id, "a", 12_000)
    assert await cost_editor.clear_cost(session, shop.id, item_id="11", variation_id="a") is True
    assert await cost_editor.clear_cost(session, shop.id, item_id="11", variation_id="a") is False
    left = await session.scalar(select(ShopRule).where(ShopRule.shop_id == shop.id))
    assert left is None


# ----------------------------------------------------------------------- the route


@pytest.mark.asyncio
async def test_the_route_takes_the_actor_from_the_caller_and_refuses_a_body_set_by(
    session, monkeypatch
):
    owner, shop = await make_tenant(session, platform="shopee")
    owner_id = owner.id

    async def fake_load(_session, _shop_id, _item_id, *, as_of, now):
        return cost_editor.EditorData("Gang", ROWS, ProfitRules(), shop_rules.ShopRules())

    monkeypatch.setattr(cost_editor, "load_editor_data", fake_load)
    async with authenticated_client(session, user=owner, shop=shop) as client:
        refused = await client.put(
            "/v1/demo/shopee/builder/products/11/cost",
            json={"variation_id": "a", "unit_cost": 9_000, "set_by": "team"},
        )
        assert refused.status_code == 422, refused.text
        saved = await client.put(
            "/v1/demo/shopee/builder/products/11/cost",
            json={"variation_id": "a", "unit_cost": 9_000},
        )
        assert saved.status_code == 200, saved.text
        assert saved.json()["set_by"] == "seller"
        assert saved.json()["set_by_user_id"] == str(owner_id)
        previewed = await client.post(
            "/v1/demo/shopee/builder/products/11/cost/preview",
            json={"variation_id": "a", "unit_cost": 9_000},
        )
        assert previewed.json()["previews"][0]["total"] == 9_000
        unset = await client.delete(
            "/v1/demo/shopee/builder/products/11/cost", params={"variation_id": "a"}
        )
        assert unset.status_code == 204
        again = await client.delete(
            "/v1/demo/shopee/builder/products/11/cost", params={"variation_id": "a"}
        )
        assert again.status_code == 404
