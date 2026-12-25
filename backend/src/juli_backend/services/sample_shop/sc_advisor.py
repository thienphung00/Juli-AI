"""The sample shop's Seller Centre advisor rows (SCA-S1, spec G-1221-sc-advisor v1 §6.1 "Sample
fixture"): fixed Top Từ Khóa and Sản Phẩm Cạnh Tranh reads, shaped as the Connector posts them.

The rows are the Connector's own row models (``ShopeeScTopKeywordRow`` /
``ShopeeScCompetingProductRow``) and are stored by the same ingest step a Connector post reaches
(``services.ingest.sc_advisor.store_*``), into the same five tables: read like any shop. The
Connector path and the Shopee client are never called (C11). The gateway is not used because a
sample post names no Connector version (``sample-1.0``) and the advisor datasets are floored at
0.3.53 (D640, D654).

Shape of a real read: 3 L1 categories x 30 keywords; per own product 1 to 5 matches; one product
with none (an ``empty`` read: Shopee found nothing similar). Every value is synthetic: competitor
shop ids sit inside the sample shop's reserved range, so no real shop is named.

Dated on the Monday of the window's last ISO week (VN), read at 09:00: a nightly reload in the
same week is a no-op (the read is found and nothing is written); a new week adds that week's read,
as a Connector would (the tables keep dated snapshots, D565, and are ``reset.SEED_TABLES``).
"""

from __future__ import annotations

import uuid
from datetime import date, datetime, time, timedelta
from decimal import Decimal
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from juli_backend.repositories.sc_advisor import ScReadLogRepo
from juli_backend.services.ingest.sc_advisor import (
    TOP_KEYWORDS,
    store_competing,
    store_top_keywords,
    week_of,
)
from juli_backend.services.ingest.schemas import ShopeeScCompetingProductRow, ShopeeScTopKeywordRow
from juli_backend.services.sample_shop.catalog import PRODUCTS, SAMPLE_SHOPEE_SHOP_ID_MIN

SOURCE_VERSION = "sample-1.0"
#: Micro-units per VND (SCA-P0 page check: x100000), so the stored prices look as a real read's.
MICRO = 100_000
#: Competitor shops: inside the sample shop's reserved id range, never a real shop.
COMPETITOR_SHOP_BASE = SAMPLE_SHOPEE_SHOP_ID_MIN + 500
COMPETITOR_ITEM_BASE = 990_500_000_000
#: The L1 / L2 / L3 category ids of the sample catalogue (synthetic).
CATEGORIES: tuple[tuple[str, str], ...] = (
    ("990101", "Nhà cửa & Đời sống"),
    ("990102", "Sắc đẹp"),
    ("990103", "Mẹ & Bé"),
)
_STEMS: dict[str, tuple[str, ...]] = {
    "990101": ("nước rửa chén", "khăn lau bếp", "túi đựng rác", "găng tay", "hộp đựng thực phẩm",
               "bình xịt"),
    "990102": ("sữa rửa mặt", "kem chống nắng", "tẩy trang", "dầu gội", "sữa tắm", "kem dưỡng"),
    "990103": ("khăn ướt", "bình sữa", "tã dán", "nước giặt em bé", "yếm ăn", "bỉm quần"),
}  # fmt: skip
_TAILS = ("", " giá rẻ", " chính hãng", " loại tốt", " combo")
#: Matches per own product, in catalogue order; the last product has none (an empty read).
MATCHES_PER_PRODUCT = (5, 3, 1, 4, 2, 0)
#: Read time of day (VN), as the Connector's morning run.
READ_TIME_VN = time(9, 0)


def read_on_for(end_date: date) -> date:
    """The sample read day: the Monday of ``end_date``'s ISO week."""
    return week_of(end_date)


def read_at_for(read_on: date) -> datetime:
    """09:00 VN of the read day, as naive UTC."""
    return datetime.combine(read_on, READ_TIME_VN) - timedelta(hours=7)


def keyword_rows() -> list[ShopeeScTopKeywordRow]:
    rows: list[ShopeeScTopKeywordRow] = []
    for cat_id, cat_title in CATEGORIES:
        stems = _STEMS[cat_id]
        words = [f"{stem}{tail}" for tail in _TAILS for stem in stems][:30]
        for rank, word in enumerate(words, start=1):
            rows.append(
                ShopeeScTopKeywordRow(
                    l1_cat_id=cat_id,
                    l1_cat_title=cat_title,
                    rank=rank,
                    keyword=word,
                    search_cnt=900_000 - rank * 27_000,
                    score=Decimal(100) if rank == 1 else Decimal(str(round(100 - rank * 3.07, 2))),
                )
            )
    return rows


def competing_rows() -> list[ShopeeScCompetingProductRow]:
    rows: list[ShopeeScCompetingProductRow] = []
    for p_index, (product, n) in enumerate(zip(PRODUCTS, MATCHES_PER_PRODUCT, strict=True)):
        own, l2, l3 = product.item_id, str(990_200 + p_index), str(990_300 + p_index)
        if n == 0:
            rows.append(ShopeeScCompetingProductRow(own_itemid=own, l2catid=l2, l3catid=l3))
            continue
        base = min(v.price for v in product.variations)
        for m in range(1, n + 1):
            price = (base + (m - 3) * 2_000) * MICRO
            rows.append(
                ShopeeScCompetingProductRow(
                    own_itemid=own,
                    l2catid=l2,
                    l3catid=l3,
                    shopid=str(COMPETITOR_SHOP_BASE + m),
                    itemid=str(COMPETITOR_ITEM_BASE + p_index * 10 + m),
                    title=f"Sản phẩm tương tự mẫu {p_index + 1}-{m}",
                    image=f"5a5a5a5a5a5a5a5a5a5a5a5a5a5a{p_index + 1:02d}{m:02d}",
                    price=price,
                    price_min=price,
                    price_max=price + (3_000 * MICRO if m == 2 else 0),
                    units_sold=400 // m,
                )
            )
    return rows


async def load_sc_advisor(
    session: AsyncSession, shop_id: uuid.UUID, end_date: date, *, now: datetime
) -> bool:
    """Store the week's fixed reads for the sample shop (the caller set its scope and commits).
    False when this week's read is already stored (a reload in the same week writes nothing)."""
    read_on = read_on_for(end_date)
    read_at = read_at_for(read_on)
    if await ScReadLogRepo(session).has_read_at(shop_id, TOP_KEYWORDS, read_at):
        return False
    kwargs: dict[str, Any] = {
        "read_on": read_on,
        "read_at": read_at,
        "source_version": SOURCE_VERSION,
        "now": now,
    }
    await store_top_keywords(session, shop_id, keyword_rows(), **kwargs)
    await store_competing(session, shop_id, competing_rows(), **kwargs)
    return True


__all__ = [
    "CATEGORIES",
    "MATCHES_PER_PRODUCT",
    "competing_rows",
    "keyword_rows",
    "load_sc_advisor",
    "read_at_for",
    "read_on_for",
]
