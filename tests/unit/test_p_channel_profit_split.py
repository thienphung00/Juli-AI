"""Track P (P7, owner decisions #42 / #46 / #49): Organic / Quảng cáo / TTLK of the profit at shop
AND product level. TTLK = the affiliate lines; s = min(1, GMV_QC ÷ GMV_N) splits the rest; every
column adds up, and Σ products = shop per channel with the unattributed remainder as its own row.
Synthetic lines only."""

from __future__ import annotations

from decimal import Decimal as D
from types import SimpleNamespace as NS

import pytest

from juli_backend.services.shopee_analytics.channel_split import (
    SPLIT_CHANNELS,
    SPLIT_COLUMNS,
    profit_split,
    split_scope,
)
from juli_backend.services.shopee_profit.order_profit import line_profit
from juli_backend.services.shopee_profit.shop_profit import AdsFigures, product_profits
from tests.unit.test_shopee_profit import COST, SCHEDULE, line


def _pair(oid: str, product: str = "P1", **kw):
    ln = line(oid, product_id=product, **kw)
    return ln, line_profit(ln, COST, schedule=SCHEDULE)


def _pairs():
    return [
        _pair("a1"),
        _pair("a2", deal_price=D(180000)),  # a 20.000đ programme price
        _pair("a3"),
        _pair("f1", affiliate=True, commission=D(9000)),
        _pair("b1", "P2"),
        _pair("b2", "P2", affiliate=True, commission=D(8000)),
    ]


def test_ttlk_is_the_affiliate_lines_and_the_rest_splits_by_the_ads_share():
    pairs = [p for p in _pairs() if p[0].product_id == "P1"]
    rows = split_scope(pairs, ads_gmv=D(190000), ads_spend=D(30000))
    aff = [pb for ln, pb in pairs if ln.affiliate]
    assert rows["affiliate"]["gmv"] == D(200000) and rows["affiliate"]["orders"] == 1
    assert rows["affiliate"]["cost_affiliate"] == D(9000)
    assert rows["affiliate"]["contribution"] == aff[0].organic_contribution
    rest_gmv = D(200000) + D(180000) + D(200000)
    s = D(190000) / rest_gmv
    assert rows["ads"]["gmv"] == pytest.approx(D(190000))
    assert rows["ads"]["orders"] == pytest.approx(3 * s)
    assert rows["ads"]["cost_ads"] == D(30000)
    # Ưu đãi of the rest (the 20.000 programme price) split by the same share
    assert rows["ads"]["cost_offers"] == pytest.approx(D(20000) * s)
    assert rows["organic"]["cost_offers"] == pytest.approx(D(20000) * (1 - s))
    for r in rows.values():
        assert r["profit"] == r["contribution"] - r["cost_ads"] - r["cost_affiliate"]


def test_every_column_adds_up_at_product_level_incl_the_cap_and_no_ads():
    pairs = [p for p in _pairs() if p[0].product_id == "P1"]
    whole = split_scope(pairs, ads_gmv=None, ads_spend=None)  # no ads report row: s = 0
    assert all(v == 0 for v in whole["ads"].values())
    capped = split_scope(pairs, ads_gmv=D(10**9), ads_spend=D(50000))  # s = 1
    assert capped["organic"]["gmv"] == 0 and capped["organic"]["orders"] == 0
    for rows in (whole, capped):
        total = {c: sum(rows[ch][c] for ch in SPLIT_CHANNELS) for c in SPLIT_COLUMNS}
        all_gmv = sum(ln.order_value for ln, _ in pairs)
        assert total["gmv"] == all_gmv and total["orders"] == len(pairs)
        assert total["cost_offers"] == sum(pb.offer_cost for _, pb in pairs)
        assert total["contribution"] == sum(pb.organic_contribution for _, pb in pairs)
        assert (
            total["profit"] == total["contribution"] - total["cost_ads"] - total["cost_affiliate"]
        )


def _view(pairs, *, total_ads: D, other: D):
    spend = {"P1": D(30000), "P2": D(0)}
    return NS(
        pairs=pairs,
        ads=NS(product_figures={"P1": AdsFigures(D(30000), D(400000), D(190000))}),
        profit=NS(
            products=product_profits(pairs, spend),
            total_ad_spend=total_ads,
            other_marketing_costs=other,
        ),
    )


def test_products_add_up_to_the_shop_per_channel_and_the_remainder_is_its_own_row():
    pairs = _pairs()
    view = _view(pairs, total_ads=D(50000), other=D(5000))
    shop = profit_split(view)
    p1, p2 = profit_split(view, "P1"), profit_split(view, "P2")
    for ch in SPLIT_CHANNELS:
        for col in SPLIT_COLUMNS:
            assert shop["rows"][ch][col] == pytest.approx(
                p1["rows"][ch][col] + p2["rows"][ch][col]
            ), (ch, col)
    rest = shop["unattributed"]
    assert rest["cost_ads"] == 20000  # 50.000 of campaigns − 30.000 the products own
    assert rest["profit"] == -20000 - 5000  # never dropped
    for split in (shop, p1, p2):
        rows = {**split["rows"], **({"u": split["unattributed"]} if split["unattributed"] else {})}
        for col in SPLIT_COLUMNS:
            assert sum(r[col] for r in rows.values()) == pytest.approx(split["total"][col]), col
    # the shop's lợi nhuận ròng = đóng góp − all ads − AFF − other marketing
    contribution = sum(pb.organic_contribution for _, pb in pairs)
    commission = sum(pb.commission for _, pb in pairs)
    assert shop["total"]["profit"] == pytest.approx(contribution - 50000 - commission - 5000)
    assert p2["rows"]["ads"]["gmv"] == 0  # a product with no ads report row


# -- b1201a: ad spend without an ad sales figure -- Organic and Quảng cáo are unknown ---------

# b1203: GMV and đơn are the traffic report's figures, not blanked with the profit cells
_UNKNOWN_COLS = ("net_revenue", "cost_offers", "contribution", "profit")


def _spend_view(figures: dict, spend: dict, pairs=None):
    pairs = _pairs() if pairs is None else pairs
    return NS(
        pairs=pairs,
        ads=NS(product_figures=figures),
        profit=NS(
            products=product_profits(pairs, spend),
            total_ad_spend=D(50000),
            other_marketing_costs=D(5000),
        ),
    )


def _known_view():
    """The same lines and ad cost, with P1's ad sales known to be 0."""
    return _spend_view({"P1": AdsFigures(D(30000), D(0), D(0))}, {"P1": D(30000)})


@pytest.mark.parametrize(
    "figures",
    [{}, {"P1": AdsFigures(D(30000), None, None)}],
    ids=["no report row", "a report row without sales"],
)
@pytest.mark.parametrize("product_id", [None, "P1"])
def test_ad_spend_without_ad_sales_leaves_organic_and_ads_unknown(figures, product_id):
    split = profit_split(_spend_view(figures, {"P1": D(30000)}), product_id)
    known = profit_split(_known_view(), product_id)
    for channel in ("organic", "ads"):
        assert {c: split["rows"][channel][c] for c in _UNKNOWN_COLS} == dict.fromkeys(
            _UNKNOWN_COLS
        ), channel
    assert split["rows"]["ads"]["cost_ads"] == 30000
    assert split["rows"]["organic"]["cost_ads"] == 0
    # TTLK, the unattributed remainder and the total are the figures they were
    assert split["rows"]["affiliate"] == known["rows"]["affiliate"]
    assert split["unattributed"] == known["unattributed"]
    assert split["total"] == known["total"]


def test_reconciling_to_the_kpi_totals_never_refills_the_unknown_cells():
    view = _spend_view({}, {"P1": D(30000)})
    split = profit_split(view, kpi_gmv=D(10**7), kpi_orders=D(40))
    known = profit_split(_known_view(), kpi_gmv=D(10**7), kpi_orders=D(40))
    for channel in ("organic", "ads"):
        assert split["rows"][channel]["profit"] is None
        assert split["rows"][channel]["contribution"] is None
    assert split["rows"]["affiliate"] == known["rows"]["affiliate"]
    assert split["total"] == known["total"] and split["total"]["gmv"] == 10**7


def test_one_product_with_ad_spend_and_no_ad_sales_is_enough_for_the_shop_only():
    figures = {"P1": AdsFigures(D(30000), D(400000), D(190000))}
    view = _spend_view(figures, {"P1": D(30000), "P2": D(100)})
    assert profit_split(view)["rows"]["organic"]["profit"] is None
    assert profit_split(view, "P1")["rows"]["organic"]["profit"] is not None
    assert profit_split(view, "P2")["rows"]["ads"]["profit"] is None
    # an advertised product that sold nothing is in the shop's scope too
    unsold = _spend_view(figures, {"P1": D(30000), "P9": D(100)})
    assert profit_split(unsold)["rows"]["ads"]["profit"] is None


def test_no_ad_spend_or_a_known_zero_of_ad_sales_is_known():
    for view in (_spend_view({}, {}), _known_view()):
        rows = profit_split(view)["rows"]
        assert rows["ads"]["gmv"] == 0 and rows["organic"]["gmv"] > 0
        assert all(rows["organic"][c] is not None for c in _UNKNOWN_COLS)


# -- b1203c: shop level takes the daily ads report's GMV while a product lacks ad sales -------


def _daily_view(*, missing=(), gmv=D(400000), spend=None):
    view = _spend_view({}, {"P1": D(30000)} if spend is None else spend)
    view.data = NS(ads_daily=NS(gmv=gmv, missing_days=tuple(missing)))
    return view


def test_shop_split_takes_the_daily_ads_gmv_when_a_product_lacks_ad_sales():
    view = _daily_view()
    shop = profit_split(view)
    for channel in ("organic", "ads"):
        assert all(shop["rows"][channel][c] is not None for c in _UNKNOWN_COLS), channel
    assert shop["rows"]["ads"]["gmv"] == 400000
    assert shop["rows"]["ads"]["cost_ads"] == 30000
    assert shop["rows"]["organic"]["gmv"] > 0
    # the channels still add up to the shop's total
    for col in SPLIT_COLUMNS:
        parts = [*shop["rows"].values(), shop["unattributed"]]
        assert sum(r[col] for r in parts) == pytest.approx(shop["total"][col]), col


def test_shop_split_stays_unknown_while_the_daily_report_has_missing_days():
    from datetime import date

    shop = profit_split(_daily_view(missing=[date(2026, 11, 3)]))
    for channel in ("organic", "ads"):
        assert {c: shop["rows"][channel][c] for c in _UNKNOWN_COLS} == dict.fromkeys(
            _UNKNOWN_COLS
        ), channel


def test_product_level_keeps_its_null_even_with_the_daily_ads_gmv():
    view = _daily_view(spend={"P1": D(30000), "P2": D(100)})
    assert profit_split(view, "P2")["rows"]["ads"]["profit"] is None
    assert profit_split(view, "P2")["rows"]["organic"]["profit"] is None
    # the shop itself is known now
    assert profit_split(view)["rows"]["ads"]["profit"] is not None


def test_shop_split_with_known_ad_sales_ignores_the_daily_report():
    view = _known_view()
    view.data = NS(ads_daily=NS(gmv=D(999), missing_days=()))
    assert profit_split(view) == profit_split(_known_view())
