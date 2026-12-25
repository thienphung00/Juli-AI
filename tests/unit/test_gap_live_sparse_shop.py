"""GAP-live-sparse-shop-missing-as-zero (brief §6, A8): a Shopee shop with no Seller Centre totals,
no ads data and order lines on 1 of the 7 days of the window.

The one-GMV rule (``metrics.gmv_window``, M185) says the window's GMV is unknown: 6 days have no
figure and the order lines do not speak for them. The screen (``queries.overview`` /
``channel_split``, the read the live check makes in-process) must show GMV, đơn, AOV and the ads
cost as missing, never the one stored day's sum or a 0 ads cost. The control: lines on the first
and last day, so the lines speak for the whole window and ``gmv_window`` says known; the headline
then stays the stored days' sum and the no-ads true zero holds (D469 D6, the no-ads rule).

D610 (amends D606): only a window with no Seller Centre day at all goes "—" (its figure could
only come from the order lines). A shop younger than the window that has Seller Centre days keeps
D469 D6 (its days with data, and its no-ads 0); a shop that stopped ads long before the window
keeps the true 0.
"""

from __future__ import annotations

from datetime import timedelta
from decimal import Decimal
from typing import Any

from juli_backend.models.platform_data import PlatformItem
from tests.support.builders import make_shop, make_user
from tests.support.shopee_analytics import CUR_END, CUR_START, _daily, _line, _src


async def _shop(
    session: Any,
    line_days: list[int],
    ads_days: tuple[int, ...] = (),
    sc_days: tuple[int, ...] = (),
) -> Any:
    from juli_backend.services.shopee_analytics import materialize

    user = await make_user(session)
    shop = await make_shop(session, user, platform="shopee", shop_name="Sparse Shop")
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
    for n, k in enumerate(line_days, 1):
        session.add(_line(shop.id, n, CUR_START + timedelta(days=k), "G1", deal=79_000))
    for k in sc_days:  # a Seller Centre shop_overview day: 1 order of 79,000
        row = _daily(
            shop.id,
            CUR_START + timedelta(days=k),
            "total",
            "all",
            orders=1,
            gmv=79_000,
            dataset="shop_overview",
        )
        row.visitors = Decimal(50)
        session.add(row)
    for k in ads_days:  # an ads day relative to the window start (negative: before it)
        session.add(
            _daily(
                shop.id,
                CUR_START + timedelta(days=k),
                "ads",
                "ads_roas_custom",
                impressions=100,
                clicks=5,
                orders=1,
                gmv=79_000,
                order_type="placed",
                extra={"ads_expense": 5_000},
            )
        )
    await session.flush()
    await materialize.backfill_shop(session, shop.id)
    await session.flush()
    return shop.id


async def _screen(session: Any, shop_id: Any) -> dict[str, Any]:
    from juli_backend.services.shopee_analytics import channel_split, queries

    args = {"period": "custom", "start": CUR_START, "end": CUR_END}
    ov = await queries.overview(session, shop_id, platform="shopee", **args)
    sp = await channel_split.channel_split(
        session, shop_id, product_id=None, platform="shopee", **args
    )
    strip = ov["kpi_strip"]
    return {
        "gmv": strip["gmv"]["value"],
        "orders": strip["orders"]["value"],
        "aov": strip["aov"]["value"],
        "ads": sp["kpis"]["cost_ads"],
    }


async def test_a_sparse_shop_shows_gmv_orders_aov_and_ads_as_missing(session) -> None:
    shop_id = await _shop(session, [3])
    got = await _screen(session, shop_id)
    assert got == {"gmv": None, "orders": None, "aov": None, "ads": None}


async def test_a_window_the_lines_speak_for_keeps_its_figures_and_the_no_ads_zero(session) -> None:
    shop_id = await _shop(session, [0, 6])
    got = await _screen(session, shop_id)
    assert Decimal(str(got["gmv"])) == Decimal(158_000)
    assert got["orders"] == 2
    assert Decimal(str(got["aov"])) == Decimal(79_000)
    assert got["ads"] is not None and Decimal(str(got["ads"])) == 0


async def test_a_young_shop_with_seller_centre_days_shows_its_days_with_data(session) -> None:
    days = (3, 4, 5, 6)  # days 0-2 are before the shop's first data
    shop_id = await _shop(session, list(days), sc_days=days)
    got = await _screen(session, shop_id)
    assert Decimal(str(got["gmv"])) == Decimal(4 * 79_000)
    assert got["orders"] == 4
    assert Decimal(str(got["aov"])) == Decimal(79_000)
    assert got["ads"] is not None and Decimal(str(got["ads"])) == 0


async def test_a_shop_that_stopped_ads_long_before_the_window_keeps_the_ads_zero(session) -> None:
    shop_id = await _shop(session, [-40, 0, 6], ads_days=(-40, -39))
    got = await _screen(session, shop_id)
    assert Decimal(str(got["gmv"])) == Decimal(158_000)
    assert got["ads"] is not None and Decimal(str(got["ads"])) == 0
