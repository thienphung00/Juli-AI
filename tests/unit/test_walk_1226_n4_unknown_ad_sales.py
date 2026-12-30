"""GAP-walk-n4 (owner-screen-1226): a product whose ad sales are UNKNOWN (ad spend, no ads-report
sales figure) gets no Quảng cáo revenue share under the 2026-12-03 allocation (its #49 weight is
0), so its Quảng cáo row read "DT thực 0" with its own cost. The allocation rule stands; the row
shows "—" for DT thực and everything derived from it (đóng góp, lợi nhuận ròng), keeps its cost,
and Khác and every total stay as they were. Pure: stub views, no database."""

from __future__ import annotations

from decimal import Decimal
from types import SimpleNamespace as NS
from typing import Any, cast

from juli_backend.services.shopee_analytics import channel_split as cs
from juli_backend.services.shopee_analytics.compute import PeriodView
from tests.unit.test_p_channel_profit_split import _pair


def _view(p2_ad_sales: Decimal | None) -> PeriodView:
    figures = {"P1": NS(direct_gmv=Decimal(400), gmv=Decimal(400))}
    if p2_ad_sales is not None:
        figures["P2"] = NS(direct_gmv=p2_ad_sales, gmv=p2_ad_sales)
    return cast(
        PeriodView,
        NS(
            pairs=[_pair("a1", "P1"), _pair("b1", "P2")],
            ads=NS(product_figures=figures),
            profit=NS(
                products={
                    "P1": NS(profit=Decimal(900), ad_spend=Decimal(200)),
                    "P2": NS(profit=Decimal(500), ad_spend=Decimal(300)),
                },
                total_ad_spend=Decimal(600),
                other_marketing_costs=Decimal(0),
            ),
        ),
    )


_SHOP = {
    "rows": {
        "organic": {"net_revenue": 1000, "contribution": 400, "cost_ads": 0},
        "ads": {"net_revenue": 800, "contribution": 320, "cost_ads": 600},
        "affiliate": {"net_revenue": 0, "contribution": 0, "cost_ads": 0},
    },
    "total": {"profit": 400 + 320 - 600},
}


def _split() -> dict[str, Any]:
    return {"rows": {ch: dict.fromkeys(cs.SPLIT_COLUMNS) for ch in cs.SPLIT_CHANNELS}}


def _applied(view: PeriodView, pid: str) -> tuple[dict[str, Any], dict[str, Any]]:
    alloc = cs.allocate_to_products(view, _SHOP, pid)
    split = _split()
    cs._apply_allocation(split, pid, alloc)
    return split, alloc


def test_unknown_ad_sales_show_a_dash_on_quang_cao_and_keep_its_cost() -> None:
    split, alloc = _applied(_view(None), "P2")
    ads = split["rows"]["ads"]
    assert ads["net_revenue"] is None  # was 0: "DT thực 0" with a cost
    assert ads["contribution"] is None
    assert ads["profit"] is None
    assert ads["cost_ads"] == 300  # its own spend stays
    # Khác, the allocation and its totals are unchanged: only the shown row is "—"
    assert alloc["products"]["P2"]["ads"]["net_revenue"] == 0
    assert alloc["products"]["P2"]["ads"]["profit"] == -300
    assert split[cs.KHAC]["profit"] == cs.num(alloc["khac"]["P2"])
    shared = sum((c["profit"] for p in alloc["products"].values() for c in p.values()), Decimal(0))
    assert shared + alloc["unassigned"]["profit"] == Decimal(_SHOP["total"]["profit"])


def test_a_known_zero_ad_sales_figure_keeps_its_figures() -> None:
    split, _ = _applied(_view(Decimal(0)), "P2")
    ads = split["rows"]["ads"]
    assert ads["net_revenue"] == 0  # a stated 0 is known
    assert ads["profit"] == -300
    assert ads["cost_ads"] == 300


def test_the_other_product_and_channels_are_untouched() -> None:
    known, _ = _applied(_view(None), "P1")
    assert known["rows"]["ads"]["net_revenue"] == 800  # P1 holds the whole ads weight
    unknown, _ = _applied(_view(None), "P2")
    for ch in ("organic", "affiliate"):
        assert all(unknown["rows"][ch][col] is not None for col in cs.ALLOCATED)
