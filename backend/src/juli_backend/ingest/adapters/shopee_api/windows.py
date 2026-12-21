"""Pull windows and Vietnam wall-clock times (spec G-1218-shopee-api v3 §6.3, G-REAL).

Shopee answers Unix seconds. Juli's Shopee rows carry Seller Centre's wall clock (Vietnam,
UTC+7, naive), the same as the Connector sends. An incremental pull reads from the time of the
shop's last API post of that dataset minus 15 minutes (a change Shopee stamps late is read
again; a repeat is a duplicate the gateway ignores), never more than Shopee's 15-day range.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta, timezone
from typing import Any

VN = timezone(timedelta(hours=7))
#: §6.3 "window = last update_time - 15 min"
OVERLAP = timedelta(minutes=15)
#: Shopee: time_from .. time_to of the order / return / escrow lists spans at most 15 days; also
#: the first pull's look-back (older history stays the Connector's and the file import's)
MAX_RANGE = timedelta(days=15)


@dataclass(frozen=True)
class Window:
    start: int
    end: int
    #: no API post of the dataset yet (a full read where the endpoint allows one)
    first: bool = False


def as_utc(now: datetime) -> datetime:
    return now.astimezone(UTC) if now.tzinfo else now.replace(tzinfo=UTC)


def vn_today(now: datetime) -> date:
    return as_utc(now).astimezone(VN).date()


def wall_clock(seconds: Any) -> str | None:
    """Unix seconds -> Vietnam wall clock, ISO without offset; ``None`` for 0 / missing."""
    if isinstance(seconds, bool) or not isinstance(seconds, int | float) or seconds <= 0:
        return None
    return datetime.fromtimestamp(int(seconds), VN).replace(tzinfo=None).isoformat()


def update_window(last_post: datetime | None, now: datetime) -> Window:
    """From the last API post of the dataset minus :data:`OVERLAP` (the first pull: 15 days
    back) to ``now``; never longer than :data:`MAX_RANGE`."""
    end = as_utc(now)
    floor = end - MAX_RANGE
    start = floor if last_post is None else max(as_utc(last_post) - OVERLAP, floor)
    return Window(int(start.timestamp()), int(end.timestamp()), first=last_post is None)


#: §6.3 ads row: Shopee closes an ads day at 06:00 Vietnam time
ADS_DAY_CLOSES = timedelta(hours=6)
#: the ads attribution window (a click's orders count for 7 days), so 7 finished days are re-read
ADS_DAYS = 7


def finished_ads_days(now: datetime) -> list[date]:
    """The :data:`ADS_DAYS` newest Vietnam days whose ads day has closed, oldest first."""
    last = (as_utc(now).astimezone(VN) - ADS_DAY_CLOSES).date() - timedelta(days=1)
    return [last - timedelta(days=n) for n in range(ADS_DAYS - 1, -1, -1)]
