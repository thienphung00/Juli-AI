"""ETL-G1 gap 2: one known-order rule (Q218, D97, D322 (1)) and the D98 band.

An order is known only when every counted line of it has its costs (``shop_profit.unknown_orders``,
``known_cost_profit``). The per-line fallback (``ShopProfit.profit_on_covered``: the covered lines
of a partly costed order counted on their own) is gone: below 100 % coverage the window's profit is
the whole-order figure, and outside a 70-100 % known-cost share every profit level, its margins and
ROI are "—" (``None``), per shop and per product, never 0 (D98). Synthetic shop, invented figures.
"""

from __future__ import annotations

from dataclasses import fields, replace
from datetime import timedelta
from decimal import Decimal as D
from typing import Any

import pytest

from juli_backend.core.windows import Window
from juli_backend.models.platform_data import PlatformItem
from juli_backend.models.run_changes import ShopRule
from juli_backend.services.shopee_analytics import channel_split, loaders, queries, service, shared
from juli_backend.services.shopee_profit import shop_profit as sp
from tests.support.builders import make_shop, make_user
from tests.support.shopee_analytics import CUR_END, CUR_START, NOW, _daily, _line, _src

pytestmark = pytest.mark.timeout(180)


async def _shop(
    session: Any, unknown_deal: int = 40_000, bundle: int = 0, *, ads: bool = True
) -> Any:
    """Lines on every day of the window (no Seller Centre totals: the lines are the GMV) and ads
    read on every day; G1 has a giá vốn. Order 50 holds a known G1 line and an affiliate line
    with no commission (unknown): the whole order is out of the profit, though one line is
    costed."""
    user = await make_user(session)
    shop = await make_shop(session, user, platform="shopee", shop_name="Known Orders Shop")
    session.add(
        PlatformItem(
            shop_id=shop.id,
            item_id="sku:G1",
            variation_id="",
            name="Găng tay",
            seller_sku="G1",
            status="Đang hoạt động",
            extra={},
            **_src(),
        )
    )
    session.add(
        ShopRule(
            shop_id=shop.id,
            rule_key="sku_cost",
            scope_ref="G1",
            value=30_000,
            set_by="seller",
            set_at=NOW,
        )
    )
    for k in range(7):
        day = CUR_START + timedelta(days=k)
        session.add(_line(shop.id, k + 1, day, "G1", deal=90_000, bundle=bundle))
        if not ads:  # no ads data at all: the gate withholds for the ads, not the giá vốn
            continue
        session.add(  # the ads are read (a known 5,000 a day): the gate looks at the share only
            _daily(
                shop.id,
                day,
                "ads",
                "ads_roas_custom",
                impressions=100,
                clicks=5,
                orders=1,
                gmv=90_000,
                order_type="placed",
                extra={"ads_expense": 5_000},
            )
        )
    known = _line(shop.id, 50, CUR_START + timedelta(days=2), "G1", deal=90_000)
    unknown = _line(
        shop.id, 50, CUR_START + timedelta(days=2), "G1", deal=unknown_deal, affiliate=True
    )
    unknown.line_no = 1
    session.add_all([known, unknown])
    await session.flush()
    return shop.id


async def _raw_view(session: Any, shop_id: Any) -> Any:
    ctx = await loaders.load_context(session, shop_id)
    return await service.load_view(session, shop_id, ctx, Window(CUR_START, CUR_END), rows="raw")


async def test_window_profit_is_the_whole_order_figure_inside_the_band(session) -> None:
    view = await _raw_view(session, await _shop(session))
    assert view.profit.profit is None  # one line has no cost: below 100 % coverage
    whole = sp.gate_profit(shared.shop_profit_raw(view))
    assert whole.gmv_share_pct is not None
    assert D(70) <= whole.gmv_share_pct <= D(100)  # inside the band: a figure is shown
    assert whole.profit is not None
    assert view.window_totals.profit == whole.profit


async def test_window_profit_outside_the_band_is_a_dash_never_the_covered_lines(session) -> None:
    """The removed fallback showed the covered lines' profit at any coverage; the one rule gives
    "—" below a 70 % known share (D98 (1))."""
    view = await _raw_view(session, await _shop(session, unknown_deal=400_000))
    raw = shared.shop_profit_raw(view)
    assert raw.profit is not None and raw.gmv_share_pct is not None
    assert raw.gmv_share_pct < D(70)
    assert view.window_totals.profit is None


async def test_overview_has_no_per_line_profit_field(session) -> None:
    shop_id = await _shop(session)
    from juli_backend.services.shopee_analytics import materialize

    await materialize.backfill_shop(session, shop_id)
    await session.flush()
    body = await queries.overview(
        session, shop_id, period="custom", start=CUR_START, end=CUR_END, platform="shopee"
    )
    assert "profit_on_covered_vnd" not in body["profit"]
    assert "profit_on_covered" not in {f.name for f in fields(sp.ShopProfit)}


def _kp(share: str | None) -> sp.KnownCostProfit:
    return sp.KnownCostProfit(
        profit=D(1_000),
        margin_pct=D("10.0"),
        orders=3,
        gmv=D(10_000),
        gmv_share_pct=None if share is None else D(share),
        shop_gmv_shown=True,
    )


@pytest.mark.parametrize(
    ("share", "shown"),
    [("69.9", False), ("70.0", True), ("85.0", True), ("100.0", True), ("100.1", False)],
)
def test_d98_band_edges_for_the_shop(share: str, shown: bool) -> None:
    got = sp.gate_profit(_kp(share))
    assert (got.profit is not None) is shown
    assert (got.margin_pct is not None) is shown
    if not shown:
        assert got.withheld and got.profit is None and got.product_profit is None


@pytest.mark.parametrize(
    ("known", "shown"), [("69.9", False), ("70", True), ("100", True), ("0", False)]
)
async def test_d98_band_edges_for_a_product(session, known: str, shown: bool) -> None:
    view = await _raw_view(session, await _shop(session))
    pp = view.profit.products["1001"] if "1001" in view.profit.products else None
    pp = pp or next(iter(view.profit.products.values()))
    pp = replace(pp, gmv_net=D(100), gmv_known_net=D(known), ads_known=True)
    for figure in (
        sp.product_profit_shown(pp),
        sp.product_margin_pct_shown(pp),
        sp.product_contribution_shown(pp),
    ):
        assert (figure is not None) is shown


def test_every_profit_level_margin_and_roi_is_withheld_together() -> None:
    assert {
        "profit",
        "gross_profit",
        "contribution",
        "margin_gross_pct",
        "margin_contribution_pct",
        "margin_pct",
        "roi",
    } <= set(channel_split.WITHHELD_KPIS)
