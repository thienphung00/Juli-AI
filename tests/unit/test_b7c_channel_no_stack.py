"""Batch 7 D1 (owner D365, ads x affiliate no-stack): an order with a TTLK marker is TTLK's only
(never Quảng cáo, never Organic, never an ad-cost share), and Organic / Quảng cáo / TTLK never add
up past the total, Organic never negative. Synthetic figures."""

from __future__ import annotations

from dataclasses import replace
from decimal import Decimal

import pytest

from juli_backend.services.shopee_analytics import channel_split as cs
from tests.unit.test_c1_in_transit_ads import _pair

D = Decimal


def _aff(pair):
    ln, pb = pair
    return replace(ln, affiliate=True), pb


def test_an_order_with_a_ttlk_marker_is_ttlk_only_and_never_taken_by_ads_or_organic():
    pairs = [_aff(_pair("a1", 400, 1, 100)), _pair("n1", 300, 2, 100), _pair("n2", 300, 3, 100)]
    # the ads report claims more GMV than the non-TTLK lines hold (a placed-order overlay)
    out = cs.split_scope(pairs, ads_gmv=D(1000), ads_spend=D(50))
    assert (out["affiliate"]["gmv"], out["affiliate"]["orders"]) == (D(400), D(1))
    assert out["ads"]["gmv"] == D(600) and out["ads"]["orders"] == D(2)  # only n1 + n2
    assert out["organic"]["gmv"] == 0 and out["organic"]["orders"] == 0
    assert out["ads"]["cost_affiliate"] == 0 and out["organic"]["cost_affiliate"] == 0
    assert out["affiliate"]["cost_ads"] == 0  # no ad-cost share on the TTLK order
    for col in ("gmv", "orders"):
        assert sum(out[k][col] for k in out) == (D(1000) if col == "gmv" else D(3))


def test_with_no_ads_the_ttlk_order_still_leaves_organic_the_rest_only():
    pairs = [_aff(_pair("a1", 400, 1, 100)), _pair("n1", 600, 2, 100)]
    out = cs.split_scope(pairs, ads_gmv=None, ads_spend=None)
    assert (out["organic"]["gmv"], out["ads"]["gmv"], out["affiliate"]["gmv"]) == (600, 0, 400)


@pytest.mark.parametrize(
    ("total", "ads", "aff"),
    [(100, 80, 50), (100, 150, 0), (100, 0, 130), (100, 60, 40), (0, 5, 5), (100, -5, -5)],
)
def test_the_three_channels_never_sum_past_the_total_and_organic_is_never_negative(total, ads, aff):
    a, f, o = cs.partition_channels(D(total), D(ads), D(aff))
    assert min(a, f, o) >= 0
    assert a + f + o == D(total)


def _rows(g_ads, g_aff, o_ads, o_aff):
    def r(key, gmv, orders):
        return {"key": key, "gmv": gmv, "orders": orders}

    return [r("organic", 0, 0), r("ads", g_ads, o_ads), r("affiliate", g_aff, o_aff)]


def test_product_rows_orders_also_never_pass_the_total_or_go_negative():
    rows = _rows(900, 500, 9, 5)  # ads + TTLK pass the 1000 total on GMV and 10 on đơn
    cs._partition_product_rows(rows, D(1000), D(10))
    by = {r["key"]: r for r in rows}
    assert by["affiliate"]["orders"] == 5 and by["ads"]["orders"] == 5
    assert by["organic"]["orders"] == 0
    assert by["ads"]["overlay_orders"] == 9
    assert by["ads"]["gmv"] + by["affiliate"]["gmv"] + by["organic"]["gmv"] == 1000
    assert min(r["orders"] for r in rows) >= 0
    assert sum(r["orders"] for r in rows) == 10
