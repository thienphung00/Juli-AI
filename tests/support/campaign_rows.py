"""A stored Seller Centre ads campaign-day row for tests: every column of
:class:`juli_backend.facts.ads_campaign_days.CampaignRow`, ``None`` unless given.

The loader reads the columns directly (a missing column is a contract break, not a None), so a
fake row must carry them all; build it here instead of listing columns in each test."""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

COLUMNS = (
    "day", "segment", "order_type", "platform_source", "captured_at",
    "orders", "gmv", "impressions", "clicks", "extra",
)  # fmt: skip


def campaign_row(**fields: Any) -> SimpleNamespace:
    """A row with every :data:`COLUMNS` entry; an unknown field name is a test typo and raises."""
    unknown = set(fields) - set(COLUMNS)
    if unknown:
        raise TypeError(f"not a campaign-day column: {sorted(unknown)}")
    return SimpleNamespace(**{**dict.fromkeys(COLUMNS), **fields})
