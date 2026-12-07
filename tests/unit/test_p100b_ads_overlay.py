"""P100 B.4a/b: the day's "trong đó Quảng cáo" overlay of Thẻ sản phẩm (materialize).

Client shop B 11/10-09/11 showed Thẻ sản phẩm (organic) at −24 đơn: the overlay's placed orders were
subtracted from the sources' confirmed orders. Pure; synthetic rows.
"""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from types import SimpleNamespace

from juli_backend.services.shopee_analytics.loaders import unique_ad_rows
from juli_backend.services.shopee_analytics.materialize import ads_overlay

D = Decimal
DAY = date(2026, 11, 10)


def _r(order_type, segment="all", *, impressions=None, clicks=None, orders=None, gmv=None, cost=0):
    return SimpleNamespace(
        day=DAY,
        order_type=order_type,
        segment=segment,
        impressions=None if impressions is None else D(impressions),
        clicks=None if clicks is None else D(clicks),
        orders=None if orders is None else D(orders),
        gmv=None if gmv is None else D(gmv),
        extra={} if cost is None else {"ads_expense": cost},
    )


def _empty(order_type):
    """Shopee's ``all`` row of the ads stream with every metric on it empty."""
    return _r(order_type, cost=None)


def test_the_confirmed_ads_row_is_used_so_it_matches_the_sources_basis():
    rows = [
        _r("placed", impressions=4000, clicks=120, orders=30, gmv=3_000_000, cost=500_000),
        _r("confirmed", impressions=4000, clicks=120, orders=24, gmv=2_400_000),
    ]
    a = ads_overlay(rows, [])
    assert a is not None
    assert (a.views, a.clicks, a.orders, a.gmv) == (4000, 120, 24, D(2_400_000))
    assert a.spend == D(500_000)


def test_placed_only_is_put_on_the_confirmed_basis_by_the_card_ratio():
    rows = [_r("placed", impressions=4000, orders=30, gmv=3_000_000)]
    card = [_r("placed", orders=50, gmv=5_000_000), _r("confirmed", orders=40, gmv=4_500_000)]
    a = ads_overlay(rows, card)
    assert a is not None and a.orders == 24 and a.gmv == D(2_700_000)


def test_placed_only_without_a_card_ratio_stays_as_read():
    a = ads_overlay([_r("placed", impressions=10, orders=3, gmv=300)], [])
    assert a is not None and a.orders == 3 and a.gmv == D(300)


def test_the_overlay_never_borrows_clicks_from_another_report():
    """P100 B.4a (owner, 2026-11-14): one basis per CTR. The stored overlay keeps its own views
    and clicks; the Quảng cáo row takes BOTH from the ads report at read time (channel_split)."""
    a = ads_overlay([_r("placed", impressions=4000, orders=3, gmv=300)], [])
    assert a is not None and a.views == 4000 and a.clicks is None


def test_the_types_are_not_added_to_their_own_total():
    rows = [
        _r("placed", impressions=4000, clicks=100, orders=30, gmv=3_000, cost=50),
        _r("placed", "ads_roas_custom", impressions=3000, clicks=80, orders=20, gmv=2_000, cost=30),
        _r("placed", "ads_shop", impressions=1000, clicks=20, orders=10, gmv=1_000, cost=20),
    ]
    a = ads_overlay(rows, [])
    assert a is not None and (a.views, a.orders, a.spend) == (4000, 30, D(50))
    only_types = ads_overlay(rows[1:], [])
    assert only_types is not None and (only_types.views, only_types.orders) == (4000, 30)


def test_no_rows_no_overlay():
    assert ads_overlay([], []) is None


# -- b1201a: an empty total row never hides the types ----------------------------------------


def _typed(order_type, *, orders, gmv):
    return [
        _r(order_type, "ads_roas_custom", impressions=900, orders=orders, gmv=gmv, cost=100),
        _r(order_type, "ads_shop", impressions=200, orders=1, gmv=100, cost=20),
    ]


def test_empty_total_rows_beside_typed_rows_give_the_typed_sums():
    rows = [_empty("confirmed"), _empty("placed")]
    rows += _typed("confirmed", orders=4, gmv=400) + _typed("placed", orders=6, gmv=700)
    a = ads_overlay(rows, [])
    assert a is not None
    assert (a.views, a.clicks, a.orders, a.gmv, a.spend) == (1100, None, 5, D(500), D(120))


def test_a_confirmed_total_with_no_values_falls_back_to_placed_on_the_card_ratio():
    rows = [_empty("confirmed"), _empty("placed")] + _typed("placed", orders=29, gmv=2_900)
    card = [_r("placed", orders=50, gmv=5_000), _r("confirmed", orders=40, gmv=4_500)]
    a = ads_overlay(rows, card)
    assert a is not None
    assert (a.views, a.orders, a.gmv, a.spend) == (1100, 24, D(2_700), D(120))


def test_each_metric_takes_the_total_row_only_where_it_states_it():
    rows = [
        _r("placed", gmv=5_000, cost=None),
        _r("placed", "ads_roas_custom", clicks=80, orders=20, gmv=2_000, cost=30),
        _r("placed", "ads_shop", clicks=20, orders=10, gmv=1_000, cost=20),
    ]
    a = ads_overlay(rows, [])
    assert a is not None
    # the total states GMV: the types are never added to it; the rest are the types' sums
    assert (a.views, a.clicks, a.orders, a.gmv, a.spend) == (None, 100, 30, D(5_000), D(50))


def test_what_no_row_states_is_unknown_never_zero():
    a = ads_overlay([_empty("confirmed"), _empty("placed")], [])
    assert a is not None
    assert (a.views, a.clicks, a.orders, a.gmv, a.spend) == (None, None, None, None, None)
    no_cost = ads_overlay([_r("placed", "ads_shop", orders=1, gmv=100, cost=None)], [])
    assert no_cost is not None and no_cost.spend is None
    zero = ads_overlay([_r("placed", "ads_shop", orders=0, gmv=0, cost=0)], [])
    assert zero is not None and (zero.orders, zero.gmv, zero.spend) == (0, D(0), D(0))


def _auto_pair(order_type, *, drift_gmv=500, drift_cost="1000.35"):
    """One type stored twice: under its code and under the raw code kept before it was listed."""
    known = _r(order_type, "ads_auto_bid", impressions=400, orders=1, gmv=500, cost=1000)
    drift = _r(order_type, "o:productgmvmax_", impressions=400, orders=1, gmv=drift_gmv, cost=None)
    drift.extra = {"ads_expense": float(drift_cost)}
    return [known, drift]


def test_a_type_stored_twice_under_its_raw_code_is_counted_once():
    rows = [_empty("confirmed"), _empty("placed")]
    rows += _auto_pair("confirmed") + _auto_pair("placed")
    a = ads_overlay(rows, [])
    assert a is not None
    assert (a.views, a.orders, a.gmv, a.spend) == (400, 1, D(500), D(1000))


def test_a_raw_code_row_with_its_own_figures_is_not_a_duplicate():
    a = ads_overlay(_auto_pair("placed", drift_gmv=900, drift_cost="50"), [])
    assert a is not None and (a.views, a.orders, a.gmv, a.spend) == (800, 2, D(1_400), D(1050))
    alone = ads_overlay(_auto_pair("placed")[1:], [])
    assert alone is not None and alone.gmv == D(500)


def test_a_raw_code_row_beside_an_empty_listed_row_keeps_its_figures():
    # the two rows state no figure in common: not "the same" figures, so nothing is dropped
    empty = _r("placed", "ads_auto_bid", cost=None)
    raw = _r("placed", "o:productgmvmax_", impressions=400, orders=2, gmv=900, cost=50)
    assert unique_ad_rows([empty, raw]) == [empty, raw]
    a = ads_overlay([empty, raw], [])
    assert a is not None and (a.orders, a.gmv, a.spend) == (2, D(900), D(50))


def test_a_raw_code_row_keeps_its_gmv_beside_a_listed_row_stating_only_a_zero_cost():
    listed = _r("placed", "ads_auto_bid", cost=0)
    raw = _r("placed", "o:productgmvmax_", orders=1, gmv=500, cost=0)
    a = ads_overlay([listed, raw], [])
    assert a is not None and (a.orders, a.gmv, a.spend) == (1, D(500), D(0))


def test_a_raw_code_row_stating_more_than_the_listed_row_is_kept():
    listed = _r("placed", "ads_auto_bid", impressions=400, cost=None)
    raw = _r("placed", "o:productgmvmax_", impressions=400, orders=1, gmv=500, cost=None)
    assert unique_ad_rows([listed, raw]) == [listed, raw]
