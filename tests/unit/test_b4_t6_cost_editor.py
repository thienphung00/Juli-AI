"""B4 T6 part B: the picker-driven cost row (unit cost x pack, no warning, several variations or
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
    {"variation_id": "a", "name": "Combo 1 hop", "sku": "G-A", "list_price": 150_000},
    {"variation_id": "b", "name": "Combo 3 hop", "sku": "G-B", "list_price": 400_000},
]


# ----------------------------------------------------------------------- preview


def test_the_preview_is_the_unit_cost_times_the_pack_factor_per_variation():
    rules = ProfitRules(pack_count={"11:a": 10})
    previews = cost_editor.preview(rules, "11", ["a"], D(10_200), ROWS)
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


def test_the_pack_factor_is_read_from_the_variation_name_when_no_rule_sets_it():
    previews = cost_editor.preview(ProfitRules(), "11", ["b"], D(50_000), ROWS)
    assert (previews[0]["pack_count"], previews[0]["pack_source"]) == (3, "name")
    assert previews[0]["total"] == 150_000


def test_a_product_level_cost_previews_every_variation_and_a_variation_cost_still_wins():
    rules = ProfitRules(sku_cost={"11:b": D(1_000)})
    previews = cost_editor.preview(rules, "11", None, D(40_000), ROWS)
    by_id = {p["variation_id"]: p for p in previews}
    assert by_id["a"]["applies"] is True and by_id["a"]["total"] == 40_000
    assert by_id["b"]["applies"] is False  # its own sku_cost (x its pack) is what the engine reads


def test_several_selected_variations_each_preview_unit_times_their_own_pack():
    previews = cost_editor.preview(ProfitRules(), "11", ["a", "b"], D(10_000), ROWS)
    assert [(p["variation_id"], p["pack_count"], p["total"]) for p in previews] == [
        ("a", 1, 10_000),
        ("b", 3, 30_000),
    ]


def test_no_warning_is_produced_for_the_ten_times_the_glove_or_the_price_case():
    assert not hasattr(cost_editor, "warnings")
    glove = ProfitRules(pack_count={"11:a": 10}, sku_cost={"11:a": D(10_200)})
    for rules, unit, variation, total in (
        (ProfitRules(sku_cost={"11:a": D(10_000)}), 100_000, "a", 100_000),  # ratio 10
        (ProfitRules(sku_cost={"11:a": D(10_000)}), 80_000, "a", 80_000),  # ratio 8
        (glove, 10_200, "a", 102_000),  # the glove: 10.200 x 10
        (ProfitRules(pack_count={"11:a": 10}), 15_000, "a", 150_000),  # = the list price
        (ProfitRules(), 500_000, "a", 500_000),  # above the list price
    ):
        previews = cost_editor.preview(rules, "11", [variation], D(unit), ROWS)
        assert previews[0]["total"] == total
        assert set(previews[0]) == {
            "variation_id",
            "pack_count",
            "pack_source",
            "bom",
            "total",
            "applies",
            "list_price",
        }


def test_the_request_is_refused_whole_for_an_empty_list_a_stranger_or_an_empty_id():
    for bad, word in (
        (["a", "zzz"], "không thuộc"),
        ([], "Chưa chọn"),
        (["a", ""], "không hợp lệ"),
    ):
        with pytest.raises(cost_editor.CostEditorError) as refused:
            cost_editor.preview(ProfitRules(), "11", bad, D(1), ROWS)
        assert word in str(refused.value)
    with pytest.raises(cost_editor.CostEditorError) as negative:
        cost_editor.preview(ProfitRules(), "11", ["a"], D(-1), ROWS)
    assert "≥ 0" in str(negative.value)
    with pytest.raises(cost_editor.CostEditorError) as many:
        cost_editor.preview(ProfitRules(), "11", [str(i) for i in range(201)], D(1), ROWS)
    assert "Tối đa" in str(many.value)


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


async def _save(session, shop_id, user_id, variation_ids, unit, rules=None):
    return await cost_editor.save_cost(
        session,
        shop_id,
        item_id="11",
        variation_ids=variation_ids,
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
    out = await _save(session, shop.id, owner.id, ["a"], 12_000)
    [saved] = out["saved"]
    assert (saved["rule_key"], saved["scope_ref"], saved["unit_cost"]) == (
        "sku_cost",
        "11:a",
        12_000,
    )
    assert (saved["set_by"], saved["set_by_user_id"]) == ("seller", str(owner.id))
    assert "warnings" not in out
    [version] = await _versions(session, shop.id, "11:a")
    assert (version.reason, version.set_by, version.set_by_user_id) == (
        cost_editor.EDITOR_REASON,
        "seller",
        owner.id,
    )
    assert cost_editor.EDITOR_REASON == "cost editor"


@pytest.mark.asyncio
async def test_one_save_applies_one_cost_to_every_selected_variation(session, tenant):
    owner, shop = tenant
    out = await _save(session, shop.id, owner.id, ["a", "b"], 9_000)
    assert [(s["scope_ref"], s["unit_cost"]) for s in out["saved"]] == [
        ("11:a", 9_000),
        ("11:b", 9_000),
    ]
    for scope in ("11:a", "11:b"):
        [version] = await _versions(session, shop.id, scope)
        assert (version.reason, version.set_by, version.value) == ("cost editor", "seller", 9_000)
    await _save(session, shop.id, owner.id, ["a", "b"], 9_000)  # same value: no new version
    await _save(session, shop.id, owner.id, ["a"], 9_500)  # only "a" changes
    assert len(await _versions(session, shop.id, "11:a")) == 2
    assert len(await _versions(session, shop.id, "11:b")) == 1


@pytest.mark.asyncio
async def test_a_bad_variation_in_the_list_writes_nothing_at_all(session, tenant):
    owner, shop = tenant
    with pytest.raises(cost_editor.CostEditorError) as refused:
        await _save(session, shop.id, owner.id, ["a", "zzz"], 9_000)
    assert "không thuộc" in str(refused.value)
    assert await _versions(session, shop.id, "11:a") == []
    assert await session.scalar(select(ShopRule).where(ShopRule.shop_id == shop.id)) is None


@pytest.mark.asyncio
async def test_the_same_value_appends_no_new_version_and_a_new_value_appends_one(session, tenant):
    owner, shop = tenant
    await _save(session, shop.id, owner.id, ["a"], 12_000)
    await _save(session, shop.id, owner.id, ["a"], 12_000)
    assert len(await _versions(session, shop.id, "11:a")) == 1
    await _save(session, shop.id, owner.id, ["a"], 13_000)
    assert [v.version for v in await _versions(session, shop.id, "11:a")] == [1, 2]


@pytest.mark.asyncio
async def test_a_product_level_save_writes_product_cost_with_no_warning_even_at_ten_times(
    session, tenant
):
    owner, shop = tenant
    out = await _save(session, shop.id, owner.id, None, 40_000)
    assert (out["saved"][0]["rule_key"], out["saved"][0]["scope_ref"]) == ("product_cost", "11")
    rules = ProfitRules(product_cost={"11": D(40_000)})
    out = await _save(session, shop.id, owner.id, None, 400_000, rules)
    assert "warnings" not in out
    row = await session.scalar(
        select(ShopRule).where(ShopRule.shop_id == shop.id, ShopRule.rule_key == "product_cost")
    )
    assert row.value == 400_000


@pytest.mark.asyncio
async def test_clearing_deletes_each_selected_variation_and_counts_what_existed(session, tenant):
    owner, shop = tenant
    await _save(session, shop.id, owner.id, ["a", "b"], 12_000)
    assert (
        await cost_editor.clear_cost(
            session, shop.id, item_id="11", variation_ids=["a", "b"], rows=ROWS
        )
        == 2
    )
    assert (
        await cost_editor.clear_cost(session, shop.id, item_id="11", variation_ids=["a"], rows=ROWS)
        == 0
    )
    assert await session.scalar(select(ShopRule).where(ShopRule.shop_id == shop.id)) is None
    with pytest.raises(cost_editor.CostEditorError) as refused:
        await cost_editor.clear_cost(
            session, shop.id, item_id="11", variation_ids=["zzz"], rows=ROWS
        )
    assert "không thuộc" in str(refused.value)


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
            json={"variation_ids": ["a"], "unit_cost": 9_000, "set_by": "team"},
        )
        assert refused.status_code == 422, refused.text
        saved = await client.put(
            "/v1/demo/shopee/builder/products/11/cost",
            json={"variation_ids": ["a", "b"], "unit_cost": 9_000},
        )
        assert saved.status_code == 200, saved.text
        assert [x["set_by"] for x in saved.json()["saved"]] == ["seller", "seller"]
        assert saved.json()["saved"][0]["set_by_user_id"] == str(owner_id)
        assert "warnings" not in saved.json()
        previewed = await client.post(
            "/v1/demo/shopee/builder/products/11/cost/preview",
            json={"variation_ids": ["a"], "unit_cost": 9_000},
        )
        assert "warnings" not in previewed.json()
        assert previewed.json()["previews"][0]["total"] == 9_000
        unset = await client.delete(
            "/v1/demo/shopee/builder/products/11/cost",
            params=[("variation_ids", "a"), ("variation_ids", "b")],
        )
        assert unset.status_code == 204
        again = await client.delete(
            "/v1/demo/shopee/builder/products/11/cost", params={"variation_ids": "a"}
        )
        assert again.status_code == 404
        stranger = await client.delete(
            "/v1/demo/shopee/builder/products/11/cost", params={"variation_ids": "zzz"}
        )
        assert stranger.status_code == 422
        too_many = await client.put(
            "/v1/demo/shopee/builder/products/11/cost",
            json={"variation_ids": [str(i) for i in range(201)], "unit_cost": 1},
        )
        assert too_many.status_code == 422
