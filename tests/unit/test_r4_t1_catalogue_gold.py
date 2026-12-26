"""w4-r4 t1 step 3: the builder picker's 30 / 90-day GMV comes from gold only (ETL-R4, D668).

The picker read a product's GMV from the window's gold splits and fell back to summing the
order lines (``order_value``) for a product without a split. The fallback goes:

- pin: a sold product's GMV / đơn are its gold split, unchanged;
- a listing with no sale on a window that has gold days is a stated 0;
- a window with no gold day at all is unknown ("—", ``None``), never 0 (G-NOBLOCK).

Synthetic shop, rows from the real materializer, SQLite.
"""

from __future__ import annotations

from datetime import date

from juli_backend.models.platform_data import PlatformItem
from juli_backend.services.shopee_builder import service
from tests.support.shopee_analytics import CUR_END, _src, seed_shopee_shop


async def _with_unsold_listing(session):
    seeded = await seed_shopee_shop(session)
    session.add(
        PlatformItem(
            shop_id=seeded.shop_id,
            item_id="1004",
            variation_id="",
            name="Sản phẩm chưa bán",
            seller_sku="Z1",
            status="Đang hoạt động",
            extra={},
            **_src(),
        )
    )
    await session.flush()
    return seeded


def _rows(body):
    return {
        r["item_id"]: (r["gmv_90d"], r["gmv_30d"], r["orders_90d"], r["orders_30d"])
        for r in body["products"]
    }


async def test_pin_the_picker_gmv_is_the_gold_split(session):
    seeded = await _with_unsold_listing(session)
    body = await service.products(session, seeded.shop_id, as_of=CUR_END)
    rows = _rows(body)
    assert rows["1001"] == (1_987_026, 1_987_026, 33, 33)
    assert rows["1002"] == (819_712, 819_712, 19, 19)
    assert rows["1003"] == (493_262, 493_262, 14, 14)
    assert rows["1004"] == (0, 0, 0, 0)  # gold days, no sale: a stated 0
    assert [r["item_id"] for r in body["products"]] == ["1001", "1002", "1003", "1004"]


async def test_a_window_without_gold_days_is_unknown_not_zero(session):
    seeded = await _with_unsold_listing(session)
    # the 30 days ending 2026-11-20 hold no stored day of the shop; the 90 days do
    body = await service.products(session, seeded.shop_id, as_of=date(2026, 11, 20))
    rows = _rows(body)
    assert rows["1001"][0] == 1_987_026
    assert rows["1001"][1] is None and rows["1001"][3] is None
    assert rows["1004"][1] is None
    assert [r["item_id"] for r in body["products"]][:3] == ["1001", "1002", "1003"]
