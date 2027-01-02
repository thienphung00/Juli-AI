"""GAP-ttlk-flags-stale: a seeded shop whose per-order affiliate report covers its data.

The channel cells treat a day after the shop's ``affiliate_order_lines`` coverage (or any day with
affiliate commission when the shop has no such report) as TTLK-unknown. The seeders write their
order lines and flags directly, as if that report had been read, so they record one covering post
here. Every figure is invented."""

from __future__ import annotations

import uuid
from datetime import date, datetime
from typing import Any

from juli_backend.models.ingest import IngestRawPayload

#: far past any seeded day: the fixtures' report covers every day they hold
COVERED_UNTIL = date(2099, 12, 31)


def affiliate_coverage(
    shop_id: uuid.UUID, *, end: date = COVERED_UNTIL, start: date = date(2020, 1, 1)
) -> Any:
    """One ``affiliate_order_lines`` raw post covering ``start``..``end`` (no rows)."""
    return IngestRawPayload(
        id=uuid.uuid4(),
        shop_id=shop_id,
        platform="shopee",
        dataset="affiliate_order_lines",
        source="extension",
        source_version="test",
        captured_at=datetime(2026, 1, 1),
        received_at=datetime(2026, 1, 1),
        period_start=start,
        period_end=end,
        granularity="period",
        order_type="all",
        content_hash=uuid.uuid4().hex + uuid.uuid4().hex,
        row_count=0,
        payload={"rows": []},
    )
