"""ETL-B8 / ETL-B11: product rows of ``product_metrics_daily`` carry the nine ladder components,
from the one ``components_of`` the shop row uses (items' pairs, ``basis=view.pairs``).

Producer-side: the real materializer fills the columns; synthetic shops only."""

from __future__ import annotations

from datetime import date
from decimal import Decimal

import pytest
from sqlalchemy import select

from juli_backend.models.shopee_metrics import (
    RESIDUAL_ITEM,
    ShopeeProductMetricsDaily,
    ShopeeShopMetricsDaily,
)
from juli_backend.services.shopee_analytics import materialize, tiktok_days
from juli_backend.services.shopee_profit.ladder import components_of
from tests.support.shopee_analytics import CUR_START, _line, seed_shopee_shop

COMPONENTS = (
    "net_revenue_known",
    "cogs",
    "packaging",
    "fees",
    "shipping_net",
    "affiliate_commission",
    "offer_promo",
    "offer_voucher",
    "offer_combo",
)
DAY = CUR_START


async def _rows(session, shop_id, day):
    shop = (
        await session.execute(
            select(ShopeeShopMetricsDaily).where(
                ShopeeShopMetricsDaily.shop_id == shop_id, ShopeeShopMetricsDaily.day == day
            )
        )
    ).scalar_one()
    products = list(
        (
            await session.execute(
                select(ShopeeProductMetricsDaily).where(
                    ShopeeProductMetricsDaily.shop_id == shop_id,
                    ShopeeProductMetricsDaily.day == day,
                )
            )
        ).scalars()
    )
    return shop, products


def _assert_sums(shop, products):
    for c in COMPONENTS:
        total = sum((getattr(p, c) or Decimal(0)) for p in products)
        assert total == getattr(shop, c), c


async def test_b8_every_product_row_carries_the_nine_components(session):
    s = await seed_shopee_shop(session, rules=True)
    shop, products = await _rows(session, s.shop_id, DAY)
    named = [p for p in products if p.item_id != RESIDUAL_ITEM]
    assert named
    for p in products:
        assert all(getattr(p, c) is not None for c in COMPONENTS)
    assert any(p.net_revenue_known > 0 and p.cogs > 0 for p in named)


async def test_b8_products_plus_residual_equal_the_shop_row_every_day(session):
    s = await seed_shopee_shop(session, rules=True)
    seen = 0
    for i in range(7):
        shop, products = await _rows(session, s.shop_id, date.fromordinal(DAY.toordinal() + i))
        _assert_sums(shop, products)
        seen += shop.net_revenue_known > 0
    assert seen  # the identity was checked on days with known orders, not only on zeros


async def test_b8_unknown_order_split_across_two_products_and_a_gift_line(session):
    """One order of two products, one of them without a cost: out of both products and of the
    shop row. A 0-price gift line carries no revenue and breaks nothing."""
    s = await seed_shopee_shop(session, rules=True, materialized=False)
    split_a = _line(s.shop_id, 301, DAY, "G1", deal=100_000)
    split_b = _line(
        s.shop_id, 301, DAY, "T1", original=50_000, deal=45_000, affiliate=True, commission=None
    )
    split_b.line_no = 1
    gift = _line(s.shop_id, 302, DAY, "G1", original=100_000, deal=0, fees=None)
    gift.line_no = 0
    session.add_all([split_a, split_b, gift])
    await session.flush()
    await materialize.backfill_shop(session, s.shop_id)
    await session.flush()
    shop, products = await _rows(session, s.shop_id, DAY)
    _assert_sums(shop, products)
    by = {p.item_id: p for p in products}
    # the split order (G1 + cost-less T1) is out of BOTH products and of the shop row:
    # the shop's known revenue is what the seed's known orders already made, no more
    base = await _rows_without(session, s, extra=(split_a, split_b, gift))
    assert shop.net_revenue_known == base
    t1 = by["1003"]
    assert t1.net_revenue_known == 0 and t1.orders >= 1
    assert gift.deal_price == 0


async def _rows_without(session, s, extra):
    """The day's known revenue with the extra lines removed and the day rebuilt."""
    for ln in extra:
        await session.delete(ln)
    await session.flush()
    await materialize.rebuild_days(session, s.shop_id, [DAY])
    await session.flush()
    shop, _ = await _rows(session, s.shop_id, DAY)
    return shop.net_revenue_known


async def test_b8_a_product_day_with_no_known_order_stores_zeros(session):
    s = await seed_shopee_shop(session, rules=True, materialized=False)
    day = date.fromordinal(DAY.toordinal() + 4)  # the seed has no known order on this day
    session.add(
        _line(s.shop_id, 303, day, "T1", deal=45_000, affiliate=True, commission=None)
    )  # an affiliate line without commission: unknown
    await session.flush()
    await materialize.backfill_shop(session, s.shop_id)
    await session.flush()
    shop, products = await _rows(session, s.shop_id, day)
    t1 = next(p for p in products if p.item_id == "1003")
    assert t1.orders >= 1
    for c in COMPONENTS:
        assert getattr(t1, c) == 0, c
        assert getattr(shop, c) == 0, c
    assert t1.net_revenue_known == 0  # the not-known marker, never NULL


def test_residual_helper_takes_the_pairs_without_a_product_row():
    pairs = _fake_pairs()
    per_item, residual = materialize.product_components(pairs, {"A"})
    assert per_item["A"] == components_of([p for p in pairs if p[0].product_id == "A"], basis=pairs)
    assert residual == components_of([p for p in pairs if p[0].product_id != "A"], basis=pairs)
    assert residual["net_revenue_known"] > 0  # the item without a row lands in the residual
    total = components_of(pairs)
    for c in COMPONENTS:
        assert per_item["A"][c] + residual[c] == total[c]


def _fake_pairs():
    from types import SimpleNamespace as NS

    def pair(order, item, rev):
        ln = NS(order_id=order, product_id=item)
        pb = NS(
            excluded_reason=None,
            contribution=Decimal(1),
            revenue=Decimal(rev),
            cogs=Decimal(10),
            vat_input_credit=Decimal(0),
            packaging=Decimal(0),
            fees_total=Decimal(5),
            income_costs_total=Decimal(0),
            commission=Decimal(0),
            promo_discount=Decimal(0),
            voucher=Decimal(0),
            bundle=Decimal(0),
            unknown=False,
        )
        return ln, pb

    return [pair("o1", "A", 100), pair("o2", "B", 200)]


# ------------------------------------------------------------------------------ TikTok


@pytest.fixture
def _tiktok_reads(monkeypatch):
    from juli_backend.repositories import shopee_analytics as repo

    monkeypatch.setattr(repo, "PLATFORM_SHOPEE", "tiktok")


def test_tiktok_analytics_only_products_start_from_zero_components():
    assert set(tiktok_days.ZERO_COMPONENTS) == set(COMPONENTS)
    assert all(v == 0 for v in tiktok_days.ZERO_COMPONENTS.values())


async def test_b11_tiktok_product_rows_carry_components_and_profit_stays_null(
    session, _tiktok_reads
):
    from tests.support.builders import make_shop, make_user
    from tests.unit.test_w3_t1_tiktok_layer4 import _line as tt_line
    from tests.unit.test_w3_t1_tiktok_layer4 import _settlement

    shop = await make_shop(session, await make_user(session), platform="tiktok")
    d = date(2026, 11, 10)
    session.add_all([tt_line(shop.id, 1, d, "p1"), tt_line(shop.id, 2, d, "p2")])
    session.add_all([_settlement(shop.id, 1, 120_000), _settlement(shop.id, 2, 120_000)])
    await session.flush()
    await materialize.backfill_shop(session, shop.id)
    sh, products = await _rows(session, shop.id, d)
    named = [p for p in products if p.item_id != RESIDUAL_ITEM]
    assert len(named) == 2
    assert all(p.profit is None for p in products)  # ads unknown: profit stays NULL (B11-2)
    for p in products:
        assert all(getattr(p, c) is not None for c in COMPONENTS)
    assert all(p.fees == -15_000 or p.fees == 15_000 for p in named)  # settlement fee, per line
    assert sh.fees != 0
    _assert_sums(sh, products)
