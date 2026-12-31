"""The sample shops' reserved Seller Centre ids (kernel: read by every layer).

Real Shopee ids are at most 10 digits, so a 12-digit id starting 99 never collides with one. The
sample loader creates and writes ONLY shops in this range. ``services/sample_shop/catalog.py``
re-exports these names.
"""

from __future__ import annotations

SAMPLE_SHOPEE_SHOP_ID_MIN = 990_000_000_000
SAMPLE_SHOPEE_SHOP_ID_MAX = 990_000_000_999


def in_reserved_range(shopee_shop_id: str | None) -> bool:
    """Whether a Seller Centre shop id is one of the sample shops' reserved ids."""
    return (
        shopee_shop_id is not None
        and shopee_shop_id.isdigit()
        and SAMPLE_SHOPEE_SHOP_ID_MIN <= int(shopee_shop_id) <= SAMPLE_SHOPEE_SHOP_ID_MAX
    )
