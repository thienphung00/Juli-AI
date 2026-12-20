"""ETL-G3 (B10-bento-cogs-input-x): the builder's variation rows and the cost editor read the same
pack for one variation. Synthetic product only."""

from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal as D

import pytest
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine

from juli_backend.core.config.runtime import async_database_url
from juli_backend.repositories.shopee_analytics import ShopRulesReadRepo
from juli_backend.services import shop_rules as shop_rules_svc
from juli_backend.services.shop_inputs import cost_editor
from juli_backend.services.shop_inputs.versions import (
    Actor,
    RuleChange,
    write_versions,
)
from juli_backend.services.shopee_analytics.catalog import (
    ItemInfo,
    RawItem,
    Variation,
    build_catalog,
)
from juli_backend.services.shopee_analytics.engine import resolve_costs, to_shop_lines
from juli_backend.services.shopee_analytics.loaders import RULE_KEYS_READ
from juli_backend.services.shopee_analytics.rules_view import ProfitRules, RuleRow, read_rules
from juli_backend.services.shopee_builder import variations as var
from juli_backend.services.shopee_profit.fees import FeeSchedule
from juli_backend.services.shopee_recommendations.unit_cost import unit_cost
from tests.support.api import authenticated_client
from tests.support.builders import make_tenant
from tests.support.postgres import database_url, requires_postgres
from tests.unit.test_ops_pack_unknown import SHARED, _raw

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


# ------------------------------------------------- the sample shop's bento listing (owner repro)

BENTO = [
    {"variation_id": "501", "name": "Bộ 3 hộp", "sku": "B3", "list_price": 300_000},
    {"variation_id": "502", "name": "Hộp 1040ml", "sku": "B1040", "list_price": 150_000},
    {"variation_id": "503", "name": "Hộp 640ml", "sku": "B640", "list_price": 110_000},
]


@pytest.mark.asyncio
async def test_a_seller_cost_replaces_the_seeded_team_cost_on_a_sample_shop(session, monkeypatch):
    """The bento listing of the sample shop: seeded team costs exist; the seller saves a new one
    through the real PUT route and the stored current value is the seller's."""
    owner, shop = await make_tenant(session, platform="shopee", kind="sample")
    seed = [RuleChange("sku_cost", f"9100:{v['variation_id']}", D(84_500)) for v in BENTO]
    await write_versions(
        session, shop.id, seed, actor=Actor(set_by="team", user_id=None), reason="Dữ liệu mẫu"
    )
    stored = await shop_rules_svc.get_rules(session, shop.id)

    async def fake_load(_s, _shop_id, _item_id, *, as_of, now):
        return cost_editor.EditorData("Bento", BENTO, ProfitRules(), stored)

    monkeypatch.setattr(cost_editor, "load_editor_data", fake_load)
    async with authenticated_client(session, user=owner, shop=shop) as client:
        saved = await client.put(
            "/v1/demo/shopee/builder/products/9100/cost",
            json={"variation_ids": ["501"], "unit_cost": 90_000},
        )
        assert saved.status_code == 200, saved.text
    now = await shop_rules_svc.get_rules(session, shop.id)
    assert now.sku_cost["9100:501"].value == 90_000
    assert now.sku_cost["9100:501"].set_by == "seller"
    assert now.sku_cost["9100:502"].value == 84_500


@pytest.mark.asyncio
@requires_postgres
async def test_the_cost_editor_save_works_as_the_runtime_role_under_row_level_security():
    """Prod holds no 'cost editor' version row on any shop: run the real save as ``juli_app``
    with the shop context set (an owner connection is exempt from RLS and proves nothing)."""
    from sqlalchemy import text

    from juli_backend.database.tenant_context import with_shop_scope

    engine = create_async_engine(async_database_url(database_url()))
    try:
        async with engine.connect() as conn:
            outer = await conn.begin()
            session = AsyncSession(bind=conn, expire_on_commit=False)
            try:
                owner, shop = await make_tenant(session, platform="shopee", kind="sample")
                owner_id, shop_id = owner.id, shop.id
                await session.flush()
                await session.execute(text("SET LOCAL ROLE juli_app"))
                async with with_shop_scope(session, shop_id, restore_role="juli_app"):
                    out = await cost_editor.save_cost(
                        session,
                        shop_id,
                        item_id="9100",
                        variation_ids=["501"],
                        unit=90_000,
                        rows=BENTO,
                        rules=ProfitRules(),
                        user_id=owner_id,
                    )
                    assert out["saved"][0]["unit_cost"] == 90_000
                    stored = await shop_rules_svc.get_rules(session, shop_id)
                    assert stored.sku_cost["9100:501"].set_by == "seller"
            finally:
                await session.close()
                await outer.rollback()
    finally:
        await engine.dispose()


# ------------------------------------------- a cost on a still pack-unknown line is not "real"


def test_a_cost_on_a_pack_unknown_line_stays_assumed_and_a_known_pack_makes_it_real():
    """Saved at factor 1 on a line whose pack is unknown, a cost would count a 30-pack once and
    read as a known cost: the line stays ASSUMED (so the R1 gate and the known-cost share keep
    working) until the seller states the pack."""
    lines = to_shop_lines([_raw()], SHARED)
    assert lines[0].pack_source == "unknown"
    key = lines[0].cost_key
    unknown = resolve_costs(lines, ProfitRules(sku_cost={"G1-A": D(1_647)}))
    assert not unknown.cogs_is_real(key)
    assert unknown.by_key[key].cogs == D(33_000)  # the 1/3 fallback, as with no cost at all
    scope = lines[0].scope
    stated = to_shop_lines([_raw()], SHARED, ProfitRules(pack_count={scope: 30}))
    assert stated[0].pack_source == "set"
    known = resolve_costs(stated, ProfitRules(sku_cost={"G1-A": D(1_647)}, pack_count={scope: 30}))
    assert known.cogs_is_real(stated[0].cost_key)
    assert known.by_key[stated[0].cost_key].cogs == D(1_647) * 30


# ------------- GAP-cost-third-zero-price-tests (D528): an imported cost on a free line

IMPORTED = {"G1-A": D(1_647)}


def _line_cogs(price: int, sku_cost: dict[str, D]) -> D:
    """The line's cost with the pack STATED (x1), so G3 does not hold the line ASSUMED."""
    from juli_backend.services.shopee_analytics.engine import _line_cost

    raw = _raw(original_price=D(price), deal_price=D(price))
    scope = to_shop_lines([raw], SHARED)[0].scope
    rules = ProfitRules(sku_cost=sku_cost, pack_count={scope: 1})
    lines = to_shop_lines([raw], SHARED, rules)
    assert lines[0].pack_source == "set"
    cost = _line_cost(lines[0], resolve_costs(lines, rules))
    assert cost is not None
    return cost.cogs


def test_an_imported_cost_applies_unchanged_to_a_zero_price_line():
    """D528: only an ASSUMED cost (a third of a price) drops to 0 on a free line; a cost the
    seller imported is a real cost of the item and still counts."""
    assert _line_cogs(0, IMPORTED) == D(1_647)
    assert _line_cogs(0, {}) == D(0)  # assumed: a third of no price


def test_an_imported_cost_applies_unchanged_to_a_negative_price_line():
    assert _line_cogs(-5_000, IMPORTED) == D(1_647)
    assert _line_cogs(-5_000, {}) == D(0)  # assumed: never a negative cost


def test_a_negative_price_line_does_not_set_the_list_price_of_a_priced_key():
    paid = _raw(order_ref=f"{1:032x}")
    refund_like = _raw(
        order_ref=f"{2:032x}",
        ordered_at=datetime(2026, 10, 9, 10),
        paid_at=datetime(2026, 10, 9, 10),
        original_price=D(-5_000),
        deal_price=D(-5_000),
    )
    lines = to_shop_lines([paid, refund_like], SHARED)
    costs = resolve_costs(lines, ProfitRules())
    assert costs.list_price["G1-A"] == D(99_000)
    assert costs.by_key["G1-A"].cogs == D(33_000)


# ------------- G3 round 2 (owner 2026-12-20): the guard holds per LINE, not per cost key

# One listing: the seller set the pack of "Hộp lẻ" to 1 and costed that variation only; an order
# line stored with no variation (same seller SKU, pack unknown) shares the cost key "K1".
KEYED = build_catalog(
    [
        RawItem("21", "", "Hộp", None, "K1", "ok"),
        RawItem("21", "211", None, "Hộp lẻ", "K1", "ok"),
        RawItem("21", "212", None, "Combo 3 hộp", "K1", "ok"),
    ]
)
SET_SCOPE = "21:211"
KEYED_RULES = ProfitRules(sku_cost={SET_SCOPE: D(20_000)}, pack_count={SET_SCOPE: 1})
DAY_2 = datetime(2026, 10, 4, 10)


def _known_raw():
    return _raw(
        item_id="21", sku="K", variation_sku="K1", variation_id="211", variation_name="Hộp lẻ"
    )


def _unknown_raw():
    return _raw(
        order_ref=f"{2:032x}",
        item_id="21",
        sku="K",
        variation_sku="K1",
        variation_name="",
        ordered_at=DAY_2,
        paid_at=DAY_2,
    )


def _view(raws):
    lines = to_shop_lines(raws, KEYED, KEYED_RULES)
    return lines, resolve_costs(lines, KEYED_RULES)


def test_the_day_and_the_window_agree_on_the_real_cost_of_a_known_line_sharing_its_key():
    from juli_backend.services.shopee_analytics.engine import _line_cost

    day_lines, day = _view([_known_raw()])
    win_lines, win = _view([_known_raw(), _unknown_raw()])
    assert [sl.cost_key for sl in win_lines] == ["K1", "K1"]
    assert [sl.pack_source for sl in win_lines] == ["set", "unknown"]
    for costs in (day, win):
        assert costs.cogs_is_real("K1")
        assert costs.by_key["K1"].cogs == D(20_000)
    for lines, costs in ((day_lines, day), (win_lines, win)):
        cost = _line_cost(lines[0], costs)
        assert cost is not None and cost.cogs == D(20_000)
        assert costs.line_is_real(lines[0].line)


def test_the_window_is_the_same_when_the_pack_unknown_line_is_the_older_one():
    early = _raw(
        order_ref=f"{2:032x}",
        item_id="21",
        sku="K",
        variation_sku="K1",
        variation_name="",
        ordered_at=datetime(2026, 10, 2, 10),
        paid_at=datetime(2026, 10, 2, 10),
    )
    _, win = _view([early, _known_raw()])
    assert win.cogs_is_real("K1") and win.by_key["K1"].cogs == D(20_000)


def test_the_pack_unknown_line_sharing_the_key_stays_assumed_in_the_day_and_the_window():
    from juli_backend.services.shopee_analytics.engine import _line_cost

    day_lines, day = _view([_unknown_raw()])
    win_lines, win = _view([_known_raw(), _unknown_raw()])
    for line, costs in ((day_lines[0], day), (win_lines[1], win)):
        assert line.pack_source == "unknown"
        cost = _line_cost(line, costs)
        assert cost is not None and cost.cogs == D(33_000)  # 1/3 of the 99,000 list price
        assert not costs.line_is_real(line.line)
    assert win.pack_source["K1"] == "unknown"  # D488: the key keeps its unknown mark


def test_the_known_cost_share_of_the_window_is_the_sum_of_its_days():
    from juli_backend.services.shopee_analytics.engine import (
        build_fee_context,
        cost_coverage,
        profit_pairs,
    )

    def coverage(raws):
        lines, costs = _view(raws)
        fees = build_fee_context([sl.product_id for sl in lines], KEYED)
        return cost_coverage(profit_pairs(lines, costs, fees), costs)

    day1, day2 = coverage([_known_raw()]), coverage([_unknown_raw()])
    win = coverage([_known_raw(), _unknown_raw()])
    assert day1.real > 0 and day2.real == 0
    assert (win.real, win.assumed) == (day1.real + day2.real, day1.assumed + day2.assumed)


def test_the_builder_reads_a_listing_with_a_pack_unknown_line_as_not_costed():
    from juli_backend.services.shopee_builder.cost_known import lines_costed

    lines, costs = _view([_known_raw()])
    assert lines_costed(costs, [sl.line for sl in lines]) is True
    lines, costs = _view([_known_raw(), _unknown_raw()])
    assert lines_costed(costs, [sl.line for sl in lines]) is False
    assert lines_costed(costs, []) is None


def test_the_recommender_costs_every_line_as_the_dashboard_does():
    """Verifier round 5 F1: the recommendation code re-profits the view's lines through
    ``profit_lines`` with ``RecoEnv.costs``; a pack-unknown line on a key that also has a known
    line must get the same (assumed) cost there as on the dashboard, and the known line the real
    one."""
    from types import SimpleNamespace

    from juli_backend.services.shopee_analytics.engine import _line_cost
    from juli_backend.services.shopee_profit.order_profit import profit_lines
    from juli_backend.services.shopee_recommendations.env import RecoEnv

    win_lines, win = _view([_known_raw(), _unknown_raw()])
    env_costs = RecoEnv.costs.func(SimpleNamespace(view=SimpleNamespace(costs=win)))
    pairs = profit_lines([sl.line for sl in win_lines], env_costs)
    for sl, (_, breakdown) in zip(win_lines, pairs, strict=True):
        cost = _line_cost(sl, win)
        assert cost is not None
        assert breakdown.cogs == cost.cogs * sl.line.qty
    assert [pb.cogs for _, pb in pairs] == [D(20_000), D(33_000)]


def test_the_recommender_gives_a_zero_price_pack_unknown_line_no_cost_as_the_dashboard_does():
    """Verifier round 6 F1: a 0-price pack-unknown line (gift, add-on) of a key that also has a
    known line costs 0 on the dashboard (its assumed cost is a share of a price it does not
    have); the recommender must cost it the same, not at the key's assumed 33,000."""
    from types import SimpleNamespace

    from juli_backend.services.shopee_analytics.engine import _line_cost
    from juli_backend.services.shopee_profit.order_profit import profit_lines
    from juli_backend.services.shopee_recommendations.env import RecoEnv

    gift = _raw(
        order_ref=f"{3:032x}",
        item_id="21",
        sku="K",
        variation_sku="K1",
        variation_name="",
        ordered_at=DAY_2,
        paid_at=DAY_2,
        original_price=D(0),
        deal_price=D(0),
    )
    lines, costs = _view([_known_raw(), _unknown_raw(), gift])
    env_costs = RecoEnv.costs.func(SimpleNamespace(view=SimpleNamespace(costs=costs)))
    pairs = profit_lines([sl.line for sl in lines], env_costs)
    dashboard = [_line_cost(sl, costs) for sl in lines]
    assert [c.cogs if c else None for c in dashboard] == [D(20_000), D(33_000), D(0)]
    assert [pb.cogs for _, pb in pairs] == [D(20_000), D(33_000), D(0)]
