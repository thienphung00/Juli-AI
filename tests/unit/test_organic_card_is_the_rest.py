"""(2c option A, #2523): with the Organic parent on the one-calc figure, Thẻ sản phẩm is the
parent's rest after Trang shop, Video and LIVE, so the sub-rows add up; never below 0."""

from __future__ import annotations

from decimal import Decimal as D

from juli_backend.services.shopee_analytics.channel_split import (
    _card_is_the_organic_rest,
    _row,
)


def _rows(parent_gmv, parent_orders, card=(500, 40, 9, 300_000), shop=(0, 0, 2, 100_000)):
    views, clicks, orders, gmv = card
    s_views, s_clicks, s_orders, s_gmv = shop
    return [
        _row("organic", None, D(600), D(50), parent_orders, parent_gmv),
        _row("organic_card", "organic", D(views), D(clicks), D(orders), D(gmv)),
        _row("organic_shop", "organic", D(s_views), D(s_clicks), D(s_orders), D(s_gmv)),
        _row("organic_video", "organic", D(100), D(10), D(1), D(50_000)),
        _row("ads", None, None, None, D(3), D(70_000)),
    ]


def _by_key(rows):
    return {r["key"]: r for r in rows}


def test_card_is_the_parent_less_the_report_sub_rows_and_traffic_stays():
    got = _by_key(_card_is_the_organic_rest(_rows(D(750_000), D(20))))
    card = got["organic_card"]
    assert (card["gmv"], card["orders"]) == (600_000, 17)  # 750k - 100k - 50k; 20 - 2 - 1
    assert (card["views"], card["clicks"]) == (500, 40)  # funnel-only, unchanged
    assert card["aov"] == round(600_000 / 17, 2)  # rates follow the new cells
    kids = [got[k] for k in ("organic_card", "organic_shop", "organic_video")]
    assert sum(k["gmv"] for k in kids) == got["organic"]["gmv"]
    assert got["ads"]["gmv"] == 70_000  # other rows untouched


def test_card_never_goes_below_zero_when_the_report_rows_exceed_the_parent():
    got = _by_key(_card_is_the_organic_rest(_rows(D(120_000), D(2))))
    assert (got["organic_card"]["gmv"], got["organic_card"]["orders"]) == (0, 0)


def test_an_unknown_parent_leaves_the_card_unknown():
    got = _by_key(_card_is_the_organic_rest(_rows(None, None)))
    assert got["organic_card"]["gmv"] is None
    assert got["organic_card"]["orders"] is None
