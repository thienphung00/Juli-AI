"""``sc_due_list`` (SCA-B1, spec G-1221-sc-advisor v1 §6.3): what the Connector's advisor reader
reads on its next run, served on ``GET /v1/ingest/market/keywords`` (restate (a), D652).

- ``sc_enabled``: true for every connected Shopee shop whose Connector is 0.3.50 or newer
  (D640), independent of ``market.enabled`` (D567, C10). Every other caller gets the off answer.
- ``sc_due_items``: the own active products with no ``ok`` / ``empty`` Cạnh Tranh read in the last
  :data:`DUE_AFTER_DAYS` VN days, never-read first, then the oldest read, at most
  :data:`MAX_ITEMS_PER_RUN` (the per-run cap, start 10). Each carries the request ids
  (``itemid``, ``l2catid``, ``l3catid``). "Active" = the item's newest item-level snapshot
  (``platform_item_snapshots``) is not unlisted, was seen in the product list in the last
  :data:`ACTIVE_SEEN_DAYS` days and names a category path of 3 or more levels (``l2catid`` /
  ``l3catid`` = levels 2 and 3; a product without them cannot be asked for, never a guess).
- ``sc_keywords_due``: no ``ok`` Top Từ Khóa read in the current VN ISO week.

Reads only, two queries (G-SPEED): the newest item snapshots and the read log. Nothing is
computed per row at request time beyond the list itself.
"""

from __future__ import annotations

import uuid
from datetime import datetime, timedelta
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from juli_backend.repositories import PlatformItemSnapshotsRepo
from juli_backend.repositories.sc_advisor import ScReadLogRepo
from juli_backend.services.ingest import min_version
from juli_backend.services.ingest.sc_advisor import COMPETING, TOP_KEYWORDS, read_day, week_of

#: A product read (ok / empty) this many VN days ago or longer is due again (weekly cadence).
DUE_AFTER_DAYS = 7
#: The per-run cap of Cạnh Tranh reads (spec §6.3: start 10; tuned after SCA-L1).
MAX_ITEMS_PER_RUN = 10
#: An item not seen in the product list for this long is not treated as active.
ACTIVE_SEEN_DAYS = 30
#: ``platform_item_snapshots.status`` of an unlisted item (``writers.snapshot_fields``).
UNLISTED = "unlisted"

OFF: dict[str, Any] = {"sc_enabled": False, "sc_due_items": [], "sc_keywords_due": False}


def enabled(connector_version: str | None) -> bool:
    """True for a Connector with the advisor reader (0.3.50+); a missing version is older."""
    return min_version.at_least(connector_version, min_version.VERSION_0_3_50)


def off() -> dict[str, Any]:
    return {**OFF, "sc_due_items": []}


async def due_fields(session: AsyncSession, shop_id: uuid.UUID, now: datetime) -> dict[str, Any]:
    """The three answer fields for an enabled shop (the caller set the tenant scope). ``now`` is
    naive UTC."""
    today = read_day(now)
    snapshots = await PlatformItemSnapshotsRepo(session).newest_item_snapshots(
        shop_id, now - timedelta(days=ACTIVE_SEEN_DAYS)
    )
    last = await ScReadLogRepo(session).last_good_reads(shop_id)
    candidates: list[dict[str, str]] = []
    seen: set[str] = set()
    for item_id, _captured, status, path in snapshots:
        if item_id in seen:
            continue
        seen.add(item_id)  # rows come newest first per item: the first one decides
        if status == UNLISTED or len(path) < 3:
            continue
        candidates.append({"itemid": item_id, "l2catid": path[1], "l3catid": path[2]})
    good: dict[str, datetime] = {}
    for (dataset, own_item, _outcome), at in last.items():
        if dataset == COMPETING and own_item is not None:
            good[own_item] = max(at, good.get(own_item, at))
    cutoff = today - timedelta(days=DUE_AFTER_DAYS)
    due = []
    for item in candidates:
        read_at = good.get(item["itemid"])
        if read_at is None or read_day(read_at) <= cutoff:
            due.append((read_at is not None, read_at or datetime.min, item["itemid"], item))
    due.sort(key=lambda t: (t[0], t[1], t[2]))
    keywords_read = last.get((TOP_KEYWORDS, None, "ok"))
    return {
        "sc_enabled": True,
        "sc_due_items": [t[3] for t in due[:MAX_ITEMS_PER_RUN]],
        "sc_keywords_due": (
            keywords_read is None or week_of(read_day(keywords_read)) != week_of(today)
        ),
    }


__all__ = [
    "ACTIVE_SEEN_DAYS",
    "DUE_AFTER_DAYS",
    "MAX_ITEMS_PER_RUN",
    "OFF",
    "due_fields",
    "enabled",
    "off",
]
