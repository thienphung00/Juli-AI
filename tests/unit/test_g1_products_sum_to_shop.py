"""ETL-G1 gap 5: the Sản phẩm list adds up to the shop (v7 §11.4).

Shop GMV is Seller Centre's; the product rows are the order lines scaled to it, so a part of the
shop GMV sits in no shown product (excluded listings, cancelled orders, rounding). That part is one
separate row, "Chưa gán sản phẩm" (``unassigned``, never inside ``products``): products +
unassigned = shop GMV, and the row is there only when it is not 0. No product's own number moves.
Synthetic shops, invented figures.
"""

from __future__ import annotations

from decimal import Decimal as D
from typing import Any

import pytest

from juli_backend.services.shopee_analytics import matrix, queries
from tests.support.shopee_analytics import CUR_END, CUR_START, seed_shopee_shop
from tests.unit.test_g1_one_known_order_rule import _shop as lines_only_shop

pytestmark = pytest.mark.timeout(180)


async def _matrix(session: Any, shop_id: Any) -> dict[str, Any]:
    return await queries.matrix(
        session, shop_id, period="custom", start=CUR_START, end=CUR_END, platform="shopee"
    )


async def test_products_plus_the_unassigned_row_equal_the_shop_gmv(session) -> None:
    seeded = await seed_shopee_shop(session, rules=True)
    body = await _matrix(session, seeded.shop_id)
    products = sum((D(str(r["gmv"] or 0)) for r in body["products"]), D(0))
    row = body["unassigned"]
    assert row is not None
    assert row["name"] == matrix.UNASSIGNED_NAME == "Chưa gán sản phẩm"
    assert D(str(row["gmv"])) != 0
    assert products + D(str(row["gmv"])) == D(str(body["sums"]["gmv_shop"]))
    assert all(r.get("product_id") != matrix.UNASSIGNED_KEY for r in body["products"])


async def test_no_unassigned_row_when_the_products_cover_the_shop(session) -> None:
    shop_id = await lines_only_shop(session)
    from juli_backend.services.shopee_analytics import materialize

    await materialize.backfill_shop(session, shop_id)
    await session.flush()
    body = await _matrix(session, shop_id)
    products = sum((D(str(r["gmv"] or 0)) for r in body["products"]), D(0))
    assert products == D(str(body["sums"]["gmv_shop"]))
    assert body["unassigned"] is None
