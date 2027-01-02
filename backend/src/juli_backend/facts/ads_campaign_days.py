"""Shopee's own ads per campaign-day: ONE typed loader (GAP-r4-sc-ads-extra; owner Q2, R4).

The only place the Seller Centre ads report rows (``platform_daily_metrics`` dataset
``ads_campaign_daily``) have their ``extra`` JSON money keys read: ``cost``, ``daily_budget``,
``direct_gmv``, ``direct_order``, ``roi_two_target``. The rows come through
:class:`PlatformDailyMetricsRepo` (shop-scoped, own platform); this module holds no SQL and
imports nothing above L1: the reader is a Protocol (the caller passes
``PlatformDailyMetricsRepo(session)``), as ``facts.ads_hours`` does. The R4 guard flags any
other read of those keys in L4-L6 code.

No number changes from moving the read here: a :class:`CampaignDay` carries the row's columns
as stored and the ``extra`` values as the report stated them (JSON scalars, None when the key
is absent), so each caller converts exactly as it did when it read ``extra`` itself (a
non-numeric value stays non-numeric). Absent is None, never 0.
"""

from __future__ import annotations

import uuid
from collections.abc import Collection, Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal
from typing import Any, Protocol

#: the dataset of Shopee's ads-by-campaign-day rows
ADS_DAILY = "ads_campaign_daily"


class CampaignRow(Protocol):
    """The fields of a ``platform_daily_metrics`` row this loader reads; a Protocol, so the
    facts library never imports the model (L1 imports nothing above L1)."""

    @property
    def day(self) -> date: ...
    @property
    def segment(self) -> str: ...
    @property
    def order_type(self) -> str | None: ...
    @property
    def platform_source(self) -> str | None: ...
    @property
    def captured_at(self) -> datetime | None: ...
    @property
    def orders(self) -> Decimal | None: ...
    @property
    def gmv(self) -> Decimal | None: ...
    @property
    def impressions(self) -> Decimal | None: ...
    @property
    def clicks(self) -> Decimal | None: ...
    @property
    def extra(self) -> Mapping[str, Any] | None: ...


class CampaignReader(Protocol):
    """The day-row reader (``PlatformDailyMetricsRepo`` has this method); holds the SQL."""

    async def window(
        self,
        shop_id: uuid.UUID,
        *,
        datasets: Collection[str],
        start: date,
        end: date,
        streams: Collection[str] | None = None,
        any_item: bool = False,
    ) -> Sequence[CampaignRow]: ...


@dataclass(frozen=True)
class CampaignDay:
    """One ads report row of a campaign (``segment``) on a day, ``order_type`` its basis.

    ``cost`` / ``daily_budget`` / ``direct_gmv`` / ``direct_order`` / ``roi_two_target`` are the
    ``extra`` values as stored (None = key absent or null: unknown, not 0);
    ``has_roi_two_target`` is whether the key is present at all (a null target says the campaign
    has none, a missing key says nothing)."""

    day: date
    segment: str
    order_type: str | None
    platform_source: str | None
    captured_at: datetime | None
    orders: Decimal | None
    reported_gmv: Decimal | None  # the row's ``gmv`` column (Shopee's all-credited figure)
    impressions: Decimal | None
    clicks: Decimal | None
    cost: Any
    daily_budget: Any
    direct_gmv: Any
    direct_order: Any
    roi_two_target: Any
    has_roi_two_target: bool
    campaign_id: Any
    ad_type: Any


def campaign_day(row: CampaignRow | CampaignDay) -> CampaignDay:
    """One typed day from a stored row (a CampaignDay passes through)."""
    if isinstance(row, CampaignDay):
        return row
    extra = getattr(row, "extra", None) or {}
    return CampaignDay(
        day=row.day,
        segment=row.segment,
        # a row that does not carry a column reads as None, as the readers' own ``getattr`` did
        order_type=getattr(row, "order_type", None),
        platform_source=getattr(row, "platform_source", None),
        captured_at=getattr(row, "captured_at", None),
        orders=getattr(row, "orders", None),
        reported_gmv=getattr(row, "gmv", None),
        impressions=getattr(row, "impressions", None),
        clicks=getattr(row, "clicks", None),
        cost=extra.get("cost"),
        daily_budget=extra.get("daily_budget"),
        direct_gmv=extra.get("direct_gmv"),
        direct_order=extra.get("direct_order"),
        roi_two_target=extra.get("roi_two_target"),
        has_roi_two_target="roi_two_target" in extra,
        campaign_id=extra.get("campaign_id"),
        ad_type=extra.get("ad_type"),
    )


def campaign_days(rows: Iterable[CampaignRow | CampaignDay]) -> list[CampaignDay]:
    """Typed days from stored rows, in the rows' order."""
    return [campaign_day(r) for r in rows]


async def load_campaign_days(
    reader: CampaignReader,
    shop_id: uuid.UUID,
    start: date,
    end: date,
    *,
    streams: Collection[str] | None = None,
) -> list[CampaignDay]:
    """The shop's ads report rows over ``[start, end]`` (campaign rows and the ``all`` total
    row alike, as the callers filter), one query, in the reader's order. No platform check: the
    reader reads the shop's own platform and ``ads_campaign_daily`` is a Shopee ingest dataset."""
    found = await reader.window(
        shop_id, datasets=[ADS_DAILY], start=start, end=end, streams=streams, any_item=True
    )
    return campaign_days(found)


__all__ = [
    "ADS_DAILY",
    "CampaignDay",
    "CampaignReader",
    "CampaignRow",
    "campaign_day",
    "campaign_days",
    "load_campaign_days",
]
