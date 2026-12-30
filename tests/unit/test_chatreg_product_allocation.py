"""chatreg F1 (owner 2026-12-03): the registry's channel figures are not additive over products,
so the shop's registry channel figure is ALLOCATED down to the products (never the formula run per
product): products + one explicit unassigned-ads row = the shop's channel figure = the total.
Seeded sqlite shop; no paid call."""

from __future__ import annotations

import json
from decimal import Decimal
from pathlib import Path
from typing import Any, cast

import pytest

from juli_backend.services.shopee_analytics import channel_split as cs
from juli_backend.services.shopee_analytics import loaders, service
from juli_backend.services.shopee_analytics.compute import PeriodView
from juli_backend.services.shopee_profit import shop_profit
from juli_backend.services.shopee_recommendations import loader as reco_loader
from tests.support.shopee_analytics import CUR_END, CUR_START
from tests.unit.analytics_agent.bank.world import build_sqlite, sqlite_factory

CHANNELS = cs.SPLIT_CHANNELS
CENT = Decimal("0.05")


@pytest.fixture(scope="module")
def seeded(tmp_path_factory: pytest.TempPathFactory) -> tuple[Path, Any]:
    path = tmp_path_factory.mktemp("f1-alloc") / "shop.sqlite"
    return path, build_sqlite(path)


async def _load(path: Path, shop_id: Any, mp: pytest.MonkeyPatch) -> dict[str, Any]:
    mp.setattr(shop_profit, "MIN_KNOWN_GMV_SHARE_PCT", Decimal(0))
    async with sqlite_factory(path) as factory, factory() as session:
        window = await service.resolve(
            session, shop_id, period="custom", start=CUR_START, end=CUR_END
        )
        assert window is not None
        ctx = await loaders.load_context(session, shop_id)
        view = await service.load_view(session, shop_id, ctx, window, funnel=True)
        shop = await cs.channel_split(
            session, shop_id, period="custom", start=CUR_START, end=CUR_END
        )
        pids = sorted({ln.product_id for ln, _ in view.pairs})
        prods = {
            p: await cs.channel_split(
                session, shop_id, period="custom", start=CUR_START, end=CUR_END, product_id=p
            )
            for p in pids
        }
        figs = {p: await cs.split_figures(session, shop_id, view, window, p) for p in [None, *pids]}
        cells = await cs.load_channel_window(session, shop_id, window.start, window.end)
        env = await reco_loader.load_floor_env(session, shop_id)
        assert env is not None
        env_window = env.view.window
        env_cells = await cs.load_channel_window(session, shop_id, env_window.start, env_window.end)
    return {
        "view": view,
        "shop": shop,
        "prods": prods,
        "figs": figs,
        "pids": pids,
        "cells": cells,
        "env": (env, env_cells),
    }


@pytest.fixture
async def world(seeded: tuple[Path, Any], monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    return await _load(*seeded, monkeypatch)


def _d(v: Any) -> Decimal:
    return Decimal(str(v))


def _base(w: dict[str, Any]) -> dict[str, Any]:
    """The shop's registry-basis split (the allocation's input), from the figures of the screen."""
    got = w["figs"][None]
    base = cs._shop_registry_split(w["view"], got["kpis"], got["rows"])
    assert base is not None
    return base


def _prod_profit(w: dict[str, Any], ch: str) -> Decimal:
    return sum(
        (_d(r["profit_split"]["rows"][ch]["profit"]) for r in w["prods"].values()), Decimal(0)
    )


async def test_products_plus_the_unassigned_row_are_the_shop_channel_and_the_total(
    world: dict[str, Any],
) -> None:
    shop = world["shop"]["profit_split"]
    assert _d(shop["total"]["profit"]) == Decimal("271210")
    alloc = cs.allocate_to_products(world["view"], _base(world))
    un = alloc["unassigned"]
    # the ads that no product owns (before: the product rows summed to 381,496 against 271,210)
    assert abs(_d(un["profit"]) + 110286) < 1
    for ch in CHANNELS:
        own_ads = _d(un["profit"]) if ch == "ads" else Decimal(0)
        assert abs(_prod_profit(world, ch) + own_ads - _d(shop["rows"][ch]["profit"])) < CENT
    assert abs(sum(_prod_profit(world, c) for c in CHANNELS) - Decimal("381496")) < 1
    assert abs(sum(_prod_profit(world, c) for c in CHANNELS) + _d(un["profit"]) - 271210) < CENT
    # net revenue is shared the same way: the products add up to the shop's channel
    for ch in CHANNELS:
        net = sum(
            (_d(r["profit_split"]["rows"][ch]["net_revenue"]) for r in world["prods"].values()),
            Decimal(0),
        )
        assert abs(net - _d(shop["rows"][ch]["net_revenue"])) < CENT


async def test_the_unassigned_row_is_exactly_the_ads_no_product_owns(world: dict[str, Any]) -> None:
    view = world["view"]
    un = cs.allocate_to_products(view, _base(world))["unassigned"]
    owned = sum((p.ad_spend for p in view.profit.products.values()), Decimal(0))
    assert un["cost_ads"] == view.profit.total_ad_spend - owned
    assert abs(un["cost_ads"] - Decimal("110286")) < 1
    assert un["other_marketing"] == (view.profit.other_marketing_costs or 0)
    assert abs(_d(un["profit"]) + _d(un["cost_ads"]) + _d(un["other_marketing"])) < CENT
    # a product's own cost is its own ads spend / affiliate commission, Organic has none
    for pid, r in world["prods"].items():
        rows = r["profit_split"]["rows"]
        assert rows["ads"]["cost_ads"] == pytest.approx(
            float(view.profit.products[pid].ad_spend), abs=0.01
        )
        assert rows["organic"]["cost_ads"] == 0 == rows["organic"]["cost_affiliate"]


async def test_the_shop_screen_keeps_the_whole_ads_spend_on_quang_cao(
    world: dict[str, Any],
) -> None:
    shop = world["shop"]["profit_split"]
    assert shop["rows"]["ads"]["cost_ads"] == float(world["view"].profit.total_ad_spend)
    assert shop["unattributed"]["cost_ads"] == 0


async def test_the_plan_card_today_is_the_screens_table(world: dict[str, Any]) -> None:
    """G-ONE-CALC: the card reads the stored channel days the screen reads (``RecoEnv``)."""
    cells = world["cells"]
    assert cells is not None
    got = cs.view_profit_split(world["view"], None, cells=cells)
    assert got == world["shop"]["profit_split"]
    pid = world["pids"][0]
    got_p = cs.view_profit_split(world["view"], pid, cells=cells)
    assert got_p == world["prods"][pid]["profit_split"]


async def test_the_reco_env_carries_its_windows_stored_channel_days(world: dict[str, Any]) -> None:
    """The producer of the card's ``cells``: the env loads its own window's channel days."""
    env, expected = world["env"]
    assert expected is not None and env.channel_cells == expected


async def test_the_guard_leaves_the_products_on_the_49_basis(
    world: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    view = world["view"]
    pid = world["pids"][0]
    got = world["figs"][pid]
    shop = (world["figs"][None]["rows"], world["figs"][None]["kpis"])
    plain = cs._split_of(view, pid, got["kpis"], "shopee", got["rows"], None)
    real = cs.registry_channel_rows

    def no_affiliate(*a: Any, **k: Any) -> dict[str, dict[str, Decimal | None]]:
        out = real(*a, **k)
        out["affiliate"]["net_revenue"] = None  # affiliate GMV None
        out["ads"]["profit"] = None  # ads GMV None
        return out

    monkeypatch.setattr(cs, "registry_channel_rows", no_affiliate)
    again = cs._split_of(view, pid, got["kpis"], "shopee", got["rows"], shop)
    assert again == plain
    assert plain is not None and cs.KHAC not in plain  # the guard path: no Khác row at all
    assert json.dumps(again, sort_keys=True) == json.dumps(plain, sort_keys=True)
    # unknown ad sales: the shop's ads profit is None, the registry basis is not used
    monkeypatch.setattr(cs, "registry_channel_rows", real)
    monkeypatch.setattr(cs, "_ad_sales_unknown", lambda *_a: True)
    monkeypatch.setattr(cs, "_shop_ads_gmv", lambda *_a: None)  # no daily report to lean on
    assert (
        cs._shop_registry_split(view, world["figs"][None]["kpis"], world["figs"][None]["rows"])
        is None
    )
    unknown = cs._split_of(view, pid, got["kpis"], "shopee", got["rows"], shop)
    assert unknown is not None
    assert unknown["rows"]["organic"]["profit"] is None
    assert cs.KHAC not in unknown


async def test_a_product_without_ads_affiliate_or_channel_gmv_gets_no_division_by_zero(
    world: dict[str, Any],
) -> None:
    from types import SimpleNamespace as NS

    from tests.unit.test_p_channel_profit_split import _pair

    pairs = [_pair("a1"), _pair("b1", "P2")]  # no affiliate line, no ads report
    view = cast(
        PeriodView,
        NS(
            pairs=pairs,
            ads=NS(product_figures={}),
            profit=NS(products={}, total_ad_spend=Decimal(500), other_marketing_costs=Decimal(70)),
        ),
    )
    shop = {
        "rows": {
            "organic": {"net_revenue": 100, "contribution": 40, "cost_ads": 0},
            "ads": {"net_revenue": 0, "contribution": 0, "cost_ads": 500},
            "affiliate": {"net_revenue": 30, "contribution": 12, "cost_ads": 0},
        },
        "total": {"profit": 40 + 12 - 500 - 70},
    }
    alloc = cs.allocate_to_products(view, shop, "P3")  # P3 has no line at all
    for rows in alloc["products"].values():
        for cells in rows.values():
            assert all(v >= 0 for k, v in cells.items() if k != "profit")
    assert alloc["products"]["P3"]["organic"]["net_revenue"] == 0
    # no product has TTLK GMV: its 12 stays in the row, so products + row = the shop total
    shared = sum((c["profit"] for p in alloc["products"].values() for c in p.values()), Decimal(0))
    assert shared + alloc["unassigned"]["profit"] == Decimal(40 + 12 - 500 - 70)
    assert alloc["unassigned"]["cost_ads"] == 500
    assert alloc["khac"] == {}  # no profit row for any product: no Khác row either


async def test_a_products_channel_rows_plus_khac_are_its_total_row(world: dict[str, Any]) -> None:
    view = world["view"]
    for pid, r in world["prods"].items():
        split = r["profit_split"]
        khac = split[cs.KHAC]
        chans = sum((_d(split["rows"][c]["profit"]) for c in CHANNELS), Decimal(0))
        assert abs(chans + _d(khac["profit"]) - _d(split["total"]["profit"])) < CENT
        assert abs(_d(split["total"]["profit"]) - view.profit.products[pid].profit) < CENT
        # only the profit is a figure on the row; the other cells are blank
        assert all(v is None for k, v in khac.items() if k != "profit")
    # the seeded shop's plugs (net ~0 over the products): old channel rows vs the product total
    got = {p: round(_d(r["profit_split"][cs.KHAC]["profit"])) for p, r in world["prods"].items()}
    # owner-screen-1226 (G-ONE-CALC): the allocation's Quảng cáo is the stored capped share (the
    # overlap is the named line, not Quảng cáo's), so the plugs moved from -39,356 / -25,662 /
    # +65,018; they still net to 0 over the products
    assert [abs(a - b) <= 1 for a, b in zip(sorted(got.values()), [-39028, -30301, 69329])] == [
        True
    ] * 3  # +69,329.x / -39,028.x / -30,301.x
    assert sorted(got) == sorted(world["pids"])
    assert abs(sum(got.values())) <= 1  # rounded to whole dong


async def test_khac_over_the_products_and_the_unassigned_row_are_the_shop_total(
    world: dict[str, Any],
) -> None:
    alloc = cs.allocate_to_products(world["view"], _base(world))
    chans = sum((c["profit"] for p in alloc["products"].values() for c in p.values()), Decimal(0))
    assert abs(chans + sum(alloc["khac"].values()) - Decimal("381496")) < 1  # the product totals
    assert (
        abs(
            sum(
                (_d(r["profit_split"]["total"]["profit"]) for r in world["prods"].values()),
                Decimal(0),
            )
            + _d(alloc["unassigned"]["profit"])
            - Decimal("271210")
        )
        < CENT
    )


async def test_the_plan_card_today_has_the_same_khac_row_as_the_screen(
    world: dict[str, Any],
) -> None:
    for pid, r in world["prods"].items():
        today = cs.view_profit_split(world["view"], pid, cells=world["cells"])
        assert today is not None
        assert today[cs.KHAC] == r["profit_split"][cs.KHAC]
    assert cs.KHAC not in world["shop"]["profit_split"]  # the shop has no Khác row


async def test_a_product_with_no_ads_or_affiliate_has_khac_equal_to_its_whole_total() -> None:
    from types import SimpleNamespace as NS

    from tests.unit.test_p_channel_profit_split import _pair

    view = cast(
        PeriodView,
        NS(
            pairs=[_pair("a1", "P2")],
            ads=NS(product_figures={}),
            profit=NS(
                products={"P2": NS(profit=Decimal(1234), ad_spend=Decimal(0))},
                total_ad_spend=Decimal(0),
                other_marketing_costs=Decimal(0),
            ),
        ),
    )
    zero = {"net_revenue": 0, "contribution": 0, "cost_ads": 0}
    shop = {
        "rows": {"organic": zero, "ads": zero, "affiliate": zero},
        "total": {"profit": 0},
    }
    alloc = cs.allocate_to_products(view, shop, "P2")
    assert all(c["profit"] == 0 for c in alloc["products"]["P2"].values())
    assert alloc["khac"]["P2"] == Decimal(1234)
