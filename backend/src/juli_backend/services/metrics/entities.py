"""The entity table: what a metric can be read at (R3-guards-meta, ETL-R3).

One row per (business, platform, level, id field): a kind of thing a number is about, on a
platform that has a read path for it. ``id_field`` names the key that picks one such thing.
A metric's ``levels`` and ``sources`` must resolve to rows here (``unresolved``); a level a
platform has no read path for is rejected, never added to make a metric pass.
"""

from __future__ import annotations

from collections.abc import Iterable
from typing import NamedTuple

from juli_backend.services.metrics.registry import Level, Platform

#: the only business kind today: a seller's shop(s). A second kind adds rows, not a field.
BUSINESS = "seller"

#: the key that picks one entity at each level
ID_FIELDS: dict[Level, str] = {
    Level.business: "business_id",
    Level.shop: "shop_id",
    Level.product: "product_id",
    Level.sku: "sku_id",
    Level.channel: "channel",
    Level.kol: "kol_id",
}

#: the levels each platform has a read path for, from the registry's sources (2026-12-23):
#: Shopee reads shop / product / sku (shop_overview, order_lines, ...), channel
#: (channel_split over ads_report + affiliate_lines) and kol (affiliate_lines). TikTok's
#: sources (analytics_performance_intervals, order_income, order_lines, shop_rules) reach shop,
#: product and sku only; it has no channel split and no KOL read. No metric reads ``business``.
PLATFORM_LEVELS: dict[Platform, tuple[Level, ...]] = {
    Platform.shopee: (Level.shop, Level.product, Level.sku, Level.channel, Level.kol),
    Platform.tiktok: (Level.shop, Level.product, Level.sku),
}


class EntityRow(NamedTuple):
    business: str
    platform: Platform
    level: Level
    id_field: str


ENTITIES: tuple[EntityRow, ...] = tuple(
    EntityRow(BUSINESS, platform, level, ID_FIELDS[level])
    for platform, levels in PLATFORM_LEVELS.items()
    for level in levels
)


def entity(platform: Platform, level: Level, business: str = BUSINESS) -> EntityRow | None:
    """The row for (business, platform, level), or ``None`` when it is not a readable entity."""
    for row in ENTITIES:
        if (row.business, row.platform, row.level) == (business, platform, level):
            return row
    return None


def unresolved(platforms: Iterable[Platform], levels: Iterable[Level]) -> list[tuple[str, str]]:
    """The (platform, level) pairs that have no entity row."""
    return [
        (platform.value, level.value)
        for platform in platforms
        for level in levels
        if entity(platform, level) is None
    ]
