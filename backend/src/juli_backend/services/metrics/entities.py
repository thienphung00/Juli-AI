"""The entity table: what a metric can be read at (R3-guards-meta, ETL-R3).

One row per (business, platform, level, id): the kind of thing a number is about, on each
platform, at each level of ``Level``. ``id_field`` names the key that picks one such thing.
A metric's ``levels`` and ``sources`` must resolve to rows here (tests/unit/test_r3_metric_guards).
"""

from __future__ import annotations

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


class EntityRow(NamedTuple):
    business: str
    platform: Platform
    level: Level
    id_field: str


ENTITIES: tuple[EntityRow, ...] = tuple(
    EntityRow(BUSINESS, platform, level, ID_FIELDS[level])
    for platform in Platform
    for level in Level
)


def entity(platform: Platform, level: Level, business: str = BUSINESS) -> EntityRow | None:
    """The row for (business, platform, level), or ``None`` when it is not a readable entity."""
    for row in ENTITIES:
        if (row.business, row.platform, row.level) == (business, platform, level):
            return row
    return None
