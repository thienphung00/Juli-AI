"""D696 rule 9 at product level (v10 §6.7): a product's TTLK đơn / GMV are its flagged, kept
order lines on every surface (Kênh table, funnel, product picker, Phân tích, the export); the
traffic report stays funnel-only (views / clicks). The expected figures come from an independent
SQL read of ``order_lines``. Synthetic shop, invented figures.
"""

from __future__ import annotations

from datetime import datetime
from decimal import Decimal
from typing import Any

import pytest
from sqlalchemy import distinct, func, or_, select

from juli_backend.domains.exports.services import collect
from juli_backend.models.shopee_profit import ShopeeOrderLine
from juli_backend.services.shopee_analytics import channel_split, metric_view
from tests.support import screen_payload as sp

pytestmark = pytest.mark.timeout(240)

ITEM = "2003"  # the product sold through affiliates (flagged on 3 days, one unflagged order)
SKU = sp.ITEMS[ITEM][1]  # its lines carry only the SKU (``sku:PC``); the catalog maps it
REVERSED = ("cancelled", "refunded_accepted", "refunded_not_received", "returned")
SPAN: dict[str, Any] = {"period": "custom", "start": sp.CUR_START, "end": sp.CUR_END}


async def _flagged(session: Any, shop_id: Any, sku: str | None = None) -> tuple[Decimal, Decimal]:
    """(GMV, đơn) of the flagged, kept lines: a plain query, not the code under test."""
    L = ShopeeOrderLine
    stmt = select(
        func.count(distinct(L.order_ref)), func.coalesce(func.sum(L.deal_price * L.qty), 0)
    ).where(
        L.shop_id == shop_id,
        L.affiliate.is_(True),
        L.day >= sp.CUR_START,
        L.day <= sp.CUR_END,
        or_(L.status.is_(None), L.status.notin_(REVERSED)),
    )
    if sku:
        stmt = stmt.where(L.sku == sku)
    orders, gmv = (await session.execute(stmt)).one()
    return Decimal(str(gmv)), Decimal(str(orders))


def D(v: Any) -> Decimal | None:
    return None if v is None else Decimal(str(v))


async def test_the_product_kenh_row_is_the_flagged_lines(session):
    fx = await sp.seed_overlap_shop(session)
    gmv, orders = await _flagged(session, fx.shop_id, SKU)
    assert gmv > 0 and orders > 0
    body = await channel_split.channel_split(session, fx.shop_id, product_id=ITEM, **SPAN)
    row = next(r for r in body["rows"] if r["key"] == "affiliate")
    assert (D(row["gmv"]), D(row["orders"])) == (gmv, orders)
    split = body.get("profit_split")
    if split:
        aff = split["rows"]["affiliate"]
        assert (D(aff["gmv"]), D(aff["orders"])) == (gmv, orders)


async def test_the_product_picker_is_the_flagged_lines(session):
    fx = await sp.seed_overlap_shop(session)
    gmv, _ = await _flagged(session, fx.shop_id, SKU)
    picker = await channel_split.channel_split_products(session, fx.shop_id, **SPAN)
    prod = next(p for p in picker["products"] if p["product_id"] == ITEM)
    assert D(prod["affiliate_gmv"]) == gmv


async def test_phan_tich_product_cell_is_the_flagged_lines(session):
    fx = await sp.seed_overlap_shop(session)
    gmv, orders = await _flagged(session, fx.shop_id, SKU)
    for metric, want in (("gmv", gmv), ("orders", orders)):
        mv = await metric_view.metric_view(
            session, fx.shop_id, metric=metric, product_id=ITEM, **SPAN
        )
        cells = {c["key"]: c["now"] for c in mv["channels"]}
        assert D(cells["lien_ket"]) == want, metric


async def test_the_product_export_is_the_flagged_lines(session):
    fx = await sp.seed_overlap_shop(session)
    gmv, orders = await _flagged(session, fx.shop_id, SKU)
    export = await collect.collect_tong_quan(
        session, fx.shop_id, shop_name="Screen Payload Shop", now=datetime(2026, 10, 8, 3),
        product_id=ITEM, **SPAN,
    )  # fmt: skip
    ch = export.now.channel("affiliate")
    assert (D(ch.gmv), D(ch.orders)) == (gmv, orders)
