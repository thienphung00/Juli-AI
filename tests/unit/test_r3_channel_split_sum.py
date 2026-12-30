"""R3 channel sum (gap 11): Tổng quan's top-level channels are a partition of the shop.

Organic + Quảng cáo + TTLK (the rows without a parent) add up to the shop's GMV and đơn, and a
window with affiliate (TTLK) orders shows a TTLK row above zero: the affiliate-first partition
(D365) can never leave the TTLK orders in Organic. Synthetic shop, invented figures.
"""

from __future__ import annotations

from decimal import Decimal as D

import pytest

from juli_backend.services.shopee_analytics import channel_split
from tests.support.shopee_analytics import CUR_END, CUR_START, seed_shopee_shop

pytestmark = pytest.mark.timeout(180)


async def test_the_top_level_channels_add_up_to_the_shop_and_ttlk_is_not_zero(session):
    seeded = await seed_shopee_shop(session, rules=True)  # one TTLK line (G1, day 4)
    body = await channel_split.channel_split(
        session, seeded.shop_id, period="custom", start=CUR_START, end=CUR_END
    )
    top = {r["key"]: r for r in body["rows"] if r.get("parent") is None}
    # D696 (v10 §6.7 rule 2) supersedes the 3-row partition: Quảng cáo keeps the platform figure
    # and the overlap is a named line, subtracted (old: set(top) == the 3 channels, plain sum)
    overlap = top.pop("channel_overlap", None)
    assert set(top) == {"organic", "ads", "affiliate"}
    for col in ("gmv", "orders"):
        parts = sum(D(str(r[col] or 0)) for r in top.values())
        parts -= D(str((overlap or {}).get(col) or 0))
        assert parts == D(str(body["kpis"][col])), (col, parts, body["kpis"][col])
    assert top["affiliate"]["orders"] > 0
    assert top["affiliate"]["gmv"] > 0
