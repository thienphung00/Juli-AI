"""D488: the pack cost suggestion. One unit cost typed -> unit x pack for every sibling with a
readable pack (nothing written); a total typed on a row is divided by that row's pack; a variant
with no pack word beside siblings that state one is unknown (no suggestion, never a silent x1).
Synthetic data only."""

from __future__ import annotations

from decimal import Decimal

import pytest
from sqlalchemy import select

from juli_backend.models.run_changes import ShopRuleVersion
from juli_backend.services import shop_rules
from juli_backend.services.shop_inputs import cost_editor
from juli_backend.services.shopee_analytics.rules_view import ProfitRules
from tests.support.builders import make_tenant

D = Decimal

ROWS = [
    {"variation_id": "a", "name": "Combo 20 gói", "sku": "G-A", "list_price": 1},
    {"variation_id": "b", "name": "Combo 30 gói", "sku": "G-B", "list_price": 1},
    {"variation_id": "c", "name": "Combo 50 gói", "sku": "G-C", "list_price": 1},
    {"variation_id": "d", "name": "Mặc định", "sku": "G-D", "list_price": 1},
]
LONE = [
    {"variation_id": "x", "name": "Màu đỏ", "sku": "L-X", "list_price": 1},
    {"variation_id": "y", "name": "Màu xanh", "sku": "L-Y", "list_price": 1},
]


def _by_id(previews):
    return {p["variation_id"]: p for p in previews}


def test_one_unit_cost_suggests_unit_times_pack_for_every_readable_sibling():
    out = _by_id(cost_editor.preview(ProfitRules(), "11", ["a", "b", "c"], D(1_647), ROWS))
    assert [(k, v["total"], v["applies"]) for k, v in out.items()] == [
        ("a", 32_940, True),
        ("b", 49_410, True),
        ("c", 82_350, True),
    ]


def test_suggestion_writes_nothing_and_leaves_the_engine_rules_untouched():
    rules = ProfitRules()
    cost_editor.preview(rules, "11", ["a", "b", "c"], D(1_647), ROWS)
    assert rules.sku_cost == {} and rules.product_cost == {}
    assert cost_editor.candidate_rules(rules, "11", ["a"], D(5)).sku_cost == {"11:a": D(5)}
    assert rules.sku_cost == {}


def test_unknown_pack_gets_no_suggestion_and_no_silent_x1():
    out = _by_id(cost_editor.preview(ProfitRules(), "11", ["a", "d"], D(1_647), ROWS))
    d = out["d"]
    assert d["pack_source"] == "unknown"
    assert d["total"] is None and d["applies"] is False
    # a product-level preview skips the unknown row the same way
    assert (
        _by_id(cost_editor.preview(ProfitRules(), "11", None, D(1_647), ROWS))["d"]["applies"]
        is False
    )


def test_a_genuine_single_product_is_not_unknown():
    out = _by_id(cost_editor.preview(ProfitRules(), "22", ["x", "y"], D(1_000), LONE))
    assert [(v["pack_source"], v["total"], v["applies"]) for v in out.values()] == [
        ("single", 1_000, True),
        ("single", 1_000, True),
    ]


def test_the_editor_rows_flag_unknown_without_changing_the_stored_total():
    rows = cost_editor.editor_rows("11", ROWS, ProfitRules(), shop_rules.ShopRules())["variations"]
    by = {r["variation_id"]: r for r in rows}
    assert by["d"]["pack_source"] == "unknown" and by["d"]["pack_count"] == 1
    assert by["a"]["pack_source"] == "name" and by["a"]["pack_count"] == 20


def test_a_total_typed_on_a_known_pack_is_divided_by_that_pack():
    assert cost_editor.unit_from_total(ProfitRules(), "11", "a", 32_940, ROWS) == D(1_647)
    # a seller's pack_count rule beats the name
    rules = ProfitRules(pack_count={"11:a": 10})
    assert cost_editor.unit_from_total(rules, "11", "a", 32_940, ROWS) == D(3_294)


def test_a_total_on_an_unknown_pack_or_a_stranger_is_refused():
    with pytest.raises(cost_editor.CostEditorError):
        cost_editor.unit_from_total(ProfitRules(), "11", "d", 10_000, ROWS)
    with pytest.raises(cost_editor.CostEditorError):
        cost_editor.unit_from_total(ProfitRules(), "11", "zz", 10_000, ROWS)


def test_a_per_row_cost_beats_the_product_level_cost_in_the_suggestion():
    rules = ProfitRules(sku_cost={"11:a": D(1_000)})
    out = _by_id(cost_editor.preview(rules, "11", None, D(1_647), ROWS))
    assert out["a"]["applies"] is False  # its own cost (x its pack) is what the engine reads
    assert out["b"]["applies"] is True and out["b"]["total"] == 49_410


@pytest.mark.asyncio
async def test_save_writes_only_the_accepted_rows_and_the_pack_rule_is_the_existing_one(session):
    owner, shop = await make_tenant(session)
    shop_id, user_id = shop.id, owner.id
    rules = ProfitRules()
    await cost_editor.save_cost(
        session,
        shop_id,
        item_id="11",
        variation_ids=["a", "c"],
        unit=D(1_647),
        rows=ROWS,
        rules=rules,
        user_id=user_id,
    )
    stored = await shop_rules.get_rules(session, shop_id)
    assert set(stored.sku_cost) == {"11:a", "11:c"}  # b and d were not accepted: nothing written
    out = await cost_editor.save_pack(
        session, shop_id, item_id="11", variation_id="d", pack=12, rows=ROWS, user_id=user_id
    )
    assert out == {"scope_ref": "11:d", "pack_count": 12}
    [version] = (
        await session.scalars(
            select(ShopRuleVersion).where(
                ShopRuleVersion.shop_id == shop_id, ShopRuleVersion.rule_key == "pack_count"
            )
        )
    ).all()
    assert (version.scope_ref, version.reason, version.set_by) == (
        "11:d",
        cost_editor.PACK_REASON,
        "seller",
    )
    with pytest.raises(cost_editor.CostEditorError):
        await cost_editor.save_pack(
            session, shop_id, item_id="11", variation_id="d", pack=0, rows=ROWS, user_id=user_id
        )


@pytest.mark.asyncio
async def test_the_route_divides_a_total_by_the_pack_and_saves_a_pack_through_the_cost_route(
    session, monkeypatch
):
    from tests.support.api import authenticated_client

    owner, shop = await make_tenant(session, platform="shopee")

    async def fake_load(_session, _shop_id, _item_id, *, as_of, now):
        return cost_editor.EditorData("Gang", ROWS, ProfitRules(), shop_rules.ShopRules())

    monkeypatch.setattr(cost_editor, "load_editor_data", fake_load)
    url = "/v1/demo/shopee/builder/products/11/cost"
    async with authenticated_client(session, user=owner, shop=shop) as client:
        saved = await client.put(url, json={"total": 32_940, "total_variation_id": "a"})
        assert saved.status_code == 200, saved.text
        assert [(x["scope_ref"], x["unit_cost"]) for x in saved.json()["saved"]] == [
            ("11:a", 1_647)
        ]
        refused = await client.put(url, json={"total": 10_000, "total_variation_id": "d"})
        assert refused.status_code == 422
        pack = await client.put(url, json={"pack_variation_id": "d", "pack_count": 12})
        assert pack.status_code == 200, pack.text
        assert pack.json() == {"scope_ref": "11:d", "pack_count": 12}


def test_a_bare_xn_name_is_read_with_the_same_parser_as_order_line_costing():
    # F1: "Hộp x3" beside "Combo 20 gói" is pack 3 in the editor, as order lines cost it
    rows = [
        {"variation_id": "a", "name": "Combo 20 gói", "sku": "G-A", "list_price": 1},
        {"variation_id": "e", "name": "Hộp x3", "sku": "G-E", "list_price": 1},
    ]
    out = _by_id(cost_editor.preview(ProfitRules(), "11", ["a", "e"], D(1_647), rows))
    assert (out["e"]["pack_count"], out["e"]["pack_source"]) == (3, "name")
    assert (out["e"]["total"], out["e"]["applies"]) == (4_941, True)
    assert cost_editor.unit_from_total(ProfitRules(), "11", "e", 4_941, rows) == D(1_647)


def test_a_dimension_is_not_a_pack_so_it_stays_unknown_beside_a_pack_sibling():
    rows = [
        {"variation_id": "a", "name": "Combo 20 gói", "sku": "G-A", "list_price": 1},
        {"variation_id": "f", "name": "Khung 30 x 40", "sku": "G-F", "list_price": 1},
    ]
    out = _by_id(cost_editor.preview(ProfitRules(), "11", ["a", "f"], D(1_647), rows))
    assert out["f"]["pack_source"] == "unknown" and out["f"]["applies"] is False
