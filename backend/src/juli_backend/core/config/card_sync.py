"""The one setting of the bottleneck card sync (ETL-B5, spec G-1217-bottleneck-engine v3 §6.3).

``BOTTLENECK_CARD_SYNC_PLATFORMS``: a comma list of the platforms whose cards come from the
card sync step of the per-shop chain (``jobs/shop_chain._card_sync``) instead of today's
generator. Unset or empty = OFF for both platforms (the default); an unknown word is ignored.
Read on every call, so the owner's flip needs no restart (restate D1: the flip is the owner's,
after the dry-run compare, A2). Values are platform names, never a secret.
"""

from __future__ import annotations

import os

CARD_SYNC_PLATFORMS_ENV = "BOTTLENECK_CARD_SYNC_PLATFORMS"
PLATFORMS: frozenset[str] = frozenset({"shopee", "tiktok"})


def card_sync_platforms() -> frozenset[str]:
    """The platforms the setting turns ON now (empty = OFF everywhere)."""
    raw = os.environ.get(CARD_SYNC_PLATFORMS_ENV, "")
    return frozenset(p.strip().lower() for p in raw.split(",")) & PLATFORMS


def card_sync_on(platform: str) -> bool:
    return platform in card_sync_platforms()


__all__ = ["CARD_SYNC_PLATFORMS_ENV", "PLATFORMS", "card_sync_on", "card_sync_platforms"]
