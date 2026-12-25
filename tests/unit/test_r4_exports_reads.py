"""ETL-R4 (w4-r4 t3): the Tổng quan export holds no order-line read and no line maths of its own.

- SKU actuals take ``returned_qty`` from the engine's loaded lines (``RawLine``), never from a
  second ``order_lines`` read through a repository.
- The "Lợi nhuận" sheet's revenue block (cancelled / in transit / refunds / delivered / unknown
  status / offers / payout) is one engine function, ``shopee_analytics.revenue_lines`` (D673);
  the export copies its figures, unchanged.
"""

from __future__ import annotations

import ast
from dataclasses import fields
from decimal import Decimal
from pathlib import Path

from juli_backend.services.shopee_analytics.windows import Window
from tests.support.shopee_analytics import CUR_START, _line, _ref
from tests.support.shopee_reco import seed_reco_shop

REPO = Path(__file__).resolve().parents[2]
EXPORTS = REPO / "backend/src/juli_backend/domains/exports/services"


def _tree(name: str) -> ast.Module:
    return ast.parse((EXPORTS / name).read_text(encoding="utf-8"))


async def _returned_line(session):
    seeded = await seed_reco_shop(session)
    line = _line(seeded.shop_id, 911, CUR_START, "G1", qty=3)
    line.returned_qty = 1
    session.add(line)
    await session.flush()
    return seeded


async def test_the_loaded_line_carries_its_returned_qty(session):
    """Producer side: the loader puts the stored ``returned_qty`` on the detached line."""
    from juli_backend.services.shopee_analytics import loaders

    seeded = await _returned_line(session)
    load = await loaders.load_order_lines(session, seeded.shop_id, Window(CUR_START, CUR_START))
    got = {r.order_ref: r.returned_qty for r in load.lines}
    assert got[_ref(911)] == 1
    assert all(q == 0 for ref, q in got.items() if ref != _ref(911))


async def test_sku_actuals_net_the_returned_qty_from_the_loaded_lines(session):
    from juli_backend.domains.exports.services.sku import sku_figures
    from juli_backend.services.shopee_analytics import loaders, service

    seeded = await seed_reco_shop(session)
    window = Window(CUR_START, CUR_START)
    ctx = await loaders.load_context(session, seeded.shop_id)

    async def g1() -> tuple[int, Decimal]:
        view = await service.load_view(session, seeded.shop_id, ctx, window)
        figs = sku_figures(view)
        rows = [f for (item, _, _), f in figs.items() if item == "1001"]
        return sum(f.units for f in rows), sum((f.revenue for f in rows), Decimal(0))

    units, revenue = await g1()
    line = _line(seeded.shop_id, 911, CUR_START, "G1", qty=3)
    line.returned_qty = 1
    session.add(line)
    await session.flush()
    assert await g1() == (units + 2, revenue + 2 * line.deal_price)


def test_the_sku_module_reads_no_order_lines_itself() -> None:
    imported = {
        n.module for n in ast.walk(_tree("sku.py")) if isinstance(n, ast.ImportFrom) and n.module
    }
    assert not any(m.startswith("juli_backend.repositories") for m in imported), imported


#: the revenue block's line maths: order statuses, line values, payouts, the allocation
LINE_MATHS = {"payout", "order_value", "buyer_paid", "promo_discount", "income"}
STATUS_SETS = {"LOST_STATUSES", "PENDING_STATUSES", "REFUND_STATUSES", "allocate"}


def test_the_profit_bridge_keeps_no_revenue_line_maths() -> None:
    tree = _tree("profit_bridge.py")
    attrs = {n.attr for n in ast.walk(tree) if isinstance(n, ast.Attribute)}
    names = {n.id for n in ast.walk(tree) if isinstance(n, ast.Name)}
    imported = {a.name for n in ast.walk(tree) if isinstance(n, ast.ImportFrom) for a in n.names}
    assert not (attrs & LINE_MATHS), sorted(attrs & LINE_MATHS)
    assert not ((names | imported) & STATUS_SETS), sorted((names | imported) & STATUS_SETS)


async def test_the_bridge_revenue_block_is_the_engine_function(session):
    from juli_backend.domains.exports.services.profit_bridge import profit_bridge
    from juli_backend.services.shopee_analytics import loaders, service
    from juli_backend.services.shopee_analytics.revenue_lines import RevenueLines, revenue_lines

    seeded = await _returned_line(session)
    for status, n in (("cancelled", 921), ("in_transit", 922), ("returned", 923)):
        session.add(_line(seeded.shop_id, n, CUR_START, "G1", status=status))
    await session.flush()
    window = Window(CUR_START, CUR_START)
    ctx = await loaders.load_context(session, seeded.shop_id)
    view = await service.load_view(session, seeded.shop_id, ctx, window)
    lines = revenue_lines(view)
    bridge = profit_bridge(view)
    names = [f.name for f in fields(RevenueLines)]
    assert names
    assert {k: getattr(bridge, k) for k in names} == {k: getattr(lines, k) for k in names}
    assert (lines.lost_orders, lines.pending_orders, lines.refund_orders) != (0, 0, 0)


def test_the_profit_bridge_reads_no_order_lines() -> None:
    """The ladder lines too are the engine's (``revenue_lines.ladder_lines``): no ``view.pairs``."""
    attrs = {n.attr for n in ast.walk(_tree("profit_bridge.py")) if isinstance(n, ast.Attribute)}
    assert "pairs" not in attrs


async def test_the_bridge_ladder_is_the_windows_gold_components(session):
    """A stored day that differs from today's lines (built before a cost changed): the bridge's
    ladder lines are the summed gold days, as the dashboard's (G-LINKED), not a line pass."""
    from sqlalchemy import select

    from juli_backend.domains.exports.services import collect
    from juli_backend.domains.exports.services.profit_bridge import profit_bridge
    from juli_backend.models.shopee_metrics import ShopeeShopMetricsDaily

    seeded = await seed_reco_shop(session)
    window = Window(CUR_START, CUR_START)
    before = profit_bridge((await collect._view(session, seeded.shop_id, window))[0])
    day = (
        await session.scalars(
            select(ShopeeShopMetricsDaily).where(
                ShopeeShopMetricsDaily.shop_id == seeded.shop_id,
                ShopeeShopMetricsDaily.day == CUR_START,
            )
        )
    ).one()
    day.cogs = (day.cogs or Decimal(0)) + 1_000
    day.fees = (day.fees or Decimal(0)) + 500
    await session.flush()
    after = profit_bridge((await collect._view(session, seeded.shop_id, window))[0])
    assert (after.cogs, after.fees) == (before.cogs + 1_000, before.fees + 500)
    assert (after.revenue, after.packaging) == (before.revenue, before.packaging)


async def test_a_component_no_gold_day_states_falls_back_to_its_line_figure(session):
    """Per component: gold exists for the window, but no stored day states ``packaging``. That
    line is today's line figure; the other ladder lines stay the gold days' (F2, verify w4-r4)."""
    from sqlalchemy import select

    from juli_backend.domains.exports.services import collect
    from juli_backend.domains.exports.services.profit_bridge import profit_bridge
    from juli_backend.models.shopee_metrics import ShopeeShopMetricsDaily
    from juli_backend.services.shopee_analytics.gold_window import gold_window
    from juli_backend.services.shopee_analytics.revenue_lines import ladder_lines

    seeded = await seed_reco_shop(session)
    window = Window(CUR_START, CUR_START)
    day = (
        await session.scalars(
            select(ShopeeShopMetricsDaily).where(
                ShopeeShopMetricsDaily.shop_id == seeded.shop_id,
                ShopeeShopMetricsDaily.day == CUR_START,
            )
        )
    ).one()
    day.packaging = None
    day.cogs = (day.cogs or Decimal(0)) + 1_000
    await session.flush()
    view = (await collect._view(session, seeded.shop_id, window))[0]
    gold = gold_window(view)
    assert gold is not None
    assert gold.get("packaging") is None
    assert gold.get("cogs") is not None
    line_figures = ladder_lines(_without_gold(view))
    bridge = profit_bridge(view)
    assert bridge.packaging == line_figures.packaging
    assert bridge.packaging != 0
    assert bridge.cogs == float(gold["cogs"])
    assert bridge.cogs != line_figures.cogs


def _without_gold(view):
    """The same view under the raw policy: ``gold_window`` answers ``None``, every line is the
    line figure."""
    from dataclasses import replace

    return replace(view, data=replace(view.data, rows_policy="raw"))
