"""The anchor: ONE entry point for "the last complete day every screen ends on" (R1.F5, D469 C1).

P100 B.2: the anchor is the last day with ``shop_overview`` (Shopee's own daily totals; the
Connector's ``shop_totals`` reader posts it daily), overridden by the last day whose materialized
``shopee_shop_metrics_daily`` row is ``complete`` when the two differ (``limited_by``). The
traffic datasets anchor only a shop with no ``shop_overview`` day (:func:`choose_anchor`), and a
shop with no order lines at all anchors on its last order-line day. A shop with none of those
(a TikTok shop, W3) anchors on its newest complete layer-4 day (:func:`anchor_day`).

Entry points, one query path each:

- :func:`load_anchor`: the :class:`Anchor` object (day, newest day, ``limited_by``, datasets);
- :func:`anchor_day`: its day, with the layer-4 fallback (what every screen's window ends on);
- :func:`default_as_of`: its day without the fallback (a Shopee shop's raw anchor);
- :func:`anchor_for`: the anchor a request's payload names (a requested day wins).

Not the same concept (kept, one-line comments there): ``shopee_kpi.job`` ``default_as_of`` (the KPI
contract's own "last day every contract flow has") and ``analytics_agent.windows.anchor_for``
(Chat's calendar-preset anchor).
"""

from __future__ import annotations

import uuid
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import date

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from juli_backend.models.shopee_metrics import ShopeeShopMetricsDaily
from juli_backend.repositories import PlatformDailyMetricsRepo, ShopeeOrderLinesRepo

#: Shopee's own daily totals: the dataset that says "numbers exist for this day".
SHOP_OVERVIEW_DAILY = "shop_overview"
#: ``order_type`` of the materialized shop rows the screens read.
ORDER_TYPE_CONFIRMED = "confirmed"
#: Daily datasets that say "Shopee numbers exist for this day". ``traffic_overview`` is read only
#: from an open Truy cập tab, so requiring it too pinned the window days behind; a day without
#: traffic keeps its traffic figures ``None``. The traffic datasets anchor only a shop with no
#: ``shop_overview`` day.
ANCHOR_DATASETS = (SHOP_OVERVIEW_DAILY, "traffic_overview", "shop_traffic")
ANCHOR_FALLBACK_DATASETS = ("traffic_overview", "shop_traffic")
#: A traffic dataset more than this many days behind the newest one is stale (an old file
#: upload): it no longer holds the fallback anchor back, and the screens say its totals are
#: partial.
ANCHOR_LAG_TOLERANCE_DAYS = 3


@dataclass(frozen=True)
class Anchor:
    """The one window end every Shopee screen shares (P100 B.2): the last day with
    ``shop_overview``, or the last complete materialized day when that differs. ``limited_by``
    names the dataset or table that trails the newest day (None when they agree); ``stale`` lists
    datasets too old to count (the traffic fallback only)."""

    day: date
    newest: date
    limited_by: str | None
    datasets: Mapping[str, date]
    stale: tuple[str, ...] = ()
    source: str = "auto"  # auto | requested | order_lines

    def json(self) -> dict[str, object]:
        return {
            "day": self.day.isoformat(),
            "newest_day": self.newest.isoformat(),
            "limited_by": self.limited_by,
            "stale_datasets": list(self.stale),
            "datasets": {k: v.isoformat() for k, v in sorted(self.datasets.items())},
            "source": self.source,
            "label": self.label(),
        }

    def label(self) -> str:
        text = f"Số liệu tính đến hết ngày {self.day:%d/%m/%Y}"
        if self.source == "requested":
            return text + " (ngày bạn chọn)."
        if self.limited_by:
            return (
                text + f", ngày cuối cùng mọi nguồn đã có đủ; nguồn {self.limited_by} chậm hơn "
                f"nguồn mới nhất ({self.newest:%d/%m})."
            )
        return text + ", ngày cuối cùng mọi nguồn đã có đủ."


def choose_anchor(latest: Mapping[str, date], datasets: Sequence[str]) -> Anchor | None:
    """The last complete day across ``datasets`` (those the shop has day rows for): the oldest of
    their newest days, ignoring a dataset that trails the freshest by more than
    :data:`ANCHOR_LAG_TOLERANCE_DAYS`. None when the shop has none of them. Used only for a shop
    with no ``shop_overview`` day (:func:`choose_shop_anchor`)."""
    seen = {d: latest[d] for d in datasets if d in latest}
    if not seen:
        return None
    newest = max(seen.values())
    live = {d: day for d, day in seen.items() if (newest - day).days <= ANCHOR_LAG_TOLERANCE_DAYS}
    stale = tuple(sorted(d for d in seen if d not in live))
    day = min(live.values())
    limited = None if day == newest else min((d for d, v in live.items() if v == day), default=None)
    return Anchor(day, newest, limited, dict(seen), stale)


def choose_shop_anchor(latest: Mapping[str, date]) -> Anchor | None:
    """The anchor of :func:`load_anchor` from each dataset's newest day: the last
    ``shop_overview`` day (``limited_by`` = shop_overview when another dataset is newer), else
    the traffic datasets' :func:`choose_anchor`."""
    if SHOP_OVERVIEW_DAILY not in latest:
        return choose_anchor(latest, ANCHOR_FALLBACK_DATASETS)
    seen = {d: latest[d] for d in ANCHOR_DATASETS if d in latest}
    day, newest = latest[SHOP_OVERVIEW_DAILY], max(seen.values())
    return Anchor(day, newest, SHOP_OVERVIEW_DAILY if day < newest else None, seen)


async def last_complete_day(
    session: AsyncSession, shop_id: uuid.UUID, as_of: date | None = None
) -> date | None:
    """The newest day whose materialized shop row is complete (None when nothing is built).
    ``as_of`` bounds it to days on or before that day: Chat's window end (R1, D484 Q8), so a
    question about a past window never reads a later day's freshness."""
    stmt = select(func.max(ShopeeShopMetricsDaily.day)).where(
        ShopeeShopMetricsDaily.shop_id == shop_id,
        ShopeeShopMetricsDaily.order_type == ORDER_TYPE_CONFIRMED,
        ShopeeShopMetricsDaily.complete.is_(True),
    )
    if as_of is not None:
        stmt = stmt.where(ShopeeShopMetricsDaily.day <= as_of)
    return await session.scalar(stmt)


async def load_anchor(session: AsyncSession, shop_id: uuid.UUID) -> Anchor | None:
    """The shared window end (P100 B.2): the last day with ``shop_overview``, else the traffic
    datasets' last common day, else the last order-line day; the last complete materialized day
    replaces the first two when it differs."""
    latest = await PlatformDailyMetricsRepo(session).latest_days(shop_id)
    found = choose_shop_anchor(latest)
    complete = await last_complete_day(session, shop_id)
    if found is not None and complete is not None:
        # the materialized rows say which day is complete: the window ends there
        if complete != found.day:
            return replace(found, day=complete, limited_by="shopee_shop_metrics_daily")
        return found
    if found is not None:
        return found
    bounds = await ShopeeOrderLinesRepo(session).day_bounds(shop_id)
    if not bounds:
        return None
    return Anchor(bounds[1], bounds[1], None, {}, (), "order_lines")


async def default_as_of(session: AsyncSession, shop_id: uuid.UUID) -> date | None:
    """:func:`load_anchor`'s day: a Shopee shop's window end (None for a shop with no raw data)."""
    anchor = await load_anchor(session, shop_id)
    return None if anchor is None else anchor.day


async def anchor_day(session: AsyncSession, shop_id: uuid.UUID) -> date | None:
    """The window end every screen shares: :func:`default_as_of`; a shop with none of the raw
    anchors (a TikTok shop, W3) anchors on its newest complete layer-4 day."""
    return await default_as_of(session, shop_id) or await last_complete_day(session, shop_id)


async def anchor_for(
    session: AsyncSession, shop_id: uuid.UUID, as_of: date | None = None
) -> Anchor | None:
    """The anchor a request's window hangs on, named in the payload: :func:`load_anchor`, or the
    day the caller asked for (``source`` ``requested``)."""
    found = await load_anchor(session, shop_id)
    if as_of is None:
        return found
    if found is None:
        return Anchor(as_of, as_of, None, {}, (), "requested")
    return Anchor(as_of, found.newest, None, found.datasets, found.stale, "requested")
