"""The one setting of the bottleneck card sync (ETL-B5, spec G-1217-bottleneck-engine v3 §6.3;
D690 amendment 2026-12-30).

``BOTTLENECK_CARD_SYNC_PLATFORMS``: a platform kill switch, a comma list of the platforms whose
chain runs the card sync step (``jobs/shop_chain._card_sync``). Unset = ``shopee`` (the
default: shadow writes happen on every Shopee shop); set but empty = card sync off everywhere and
every shop keeps today's cards step; an unknown word is ignored. Whether a shop's engine cards
are visible (and its old bottleneck generation stops) is the shop's decisions read switch, not
this setting (D690). Read on every call, so a flip needs no restart. Values are platform names,
never a secret.
"""

from __future__ import annotations

import os

CARD_SYNC_PLATFORMS_ENV = "BOTTLENECK_CARD_SYNC_PLATFORMS"
PLATFORMS: frozenset[str] = frozenset({"shopee", "tiktok"})
DEFAULT_PLATFORMS = "shopee"


def card_sync_platforms() -> frozenset[str]:
    """The platforms the kill switch lets card sync run on now (empty = off everywhere)."""
    raw = os.environ.get(CARD_SYNC_PLATFORMS_ENV)
    if raw is None:
        raw = DEFAULT_PLATFORMS
    return frozenset(p.strip().lower() for p in raw.split(",")) & PLATFORMS


def card_sync_on(platform: str) -> bool:
    return platform in card_sync_platforms()


__all__ = [
    "CARD_SYNC_PLATFORMS_ENV",
    "DEFAULT_PLATFORMS",
    "PLATFORMS",
    "card_sync_on",
    "card_sync_platforms",
]
