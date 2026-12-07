"""Batch 5 T7-1: the Connector posts a SKU-less order line with no SKU at all (never a made-up one).

The ingest schema accepts that row; the backend files it as the read-days hole ``sku:unknown``,
and still reads an old Connector's ``unresolved_item`` marker exactly as before.
"""

from __future__ import annotations

from juli_backend.services.ingest.schemas import ShopeeOrderLineRow
from juli_backend.services.ingest.writers import _line_item


def _line(**extra: object) -> ShopeeOrderLineRow:
    base: dict[str, object] = {
        "order_ref": "a" * 32,
        "ordered_at": "2026-12-01T10:00:00",
        "status": "completed",
        "qty": 1,
        "original_price": 1000,
        "deal_price": 1000,
    }
    return ShopeeOrderLineRow.model_validate({**base, **extra})


def test_a_line_without_any_sku_is_accepted_and_filed_as_the_unknown_hole():
    row = _line()
    assert row.sku is None and row.variation_sku is None
    assert _line_item(row, {})[0] == "sku:unknown"


def test_the_old_unresolved_marker_is_still_accepted_unchanged():
    row = _line(variation_sku="unresolved_item")
    assert _line_item(row, {})[0] == "sku:unresolved_item"
