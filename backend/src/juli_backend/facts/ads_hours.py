"""Shopee's own ads by GMT+7 hour: ONE typed loader (G4-hourly-ads; D711, D715, D722).

The only place the hourly ads dataset is read for Chat. The rows are
``platform_daily_metrics`` dataset ``ads_hourly`` (stream ``ads``, segment ``ads_hour_00`` ..
``ads_hour_23``), read through :class:`PlatformDailyMetricsRepo` (shop-scoped, own platform) and
shaped here in Python; this module holds no SQL and imports nothing above L1: the reader is a
Protocol (the caller passes ``PlatformDailyMetricsRepo(session)``), as ``facts.stock_history``
does. The registry names it (``ADS_HOUR_SOURCE``) and the R4 guard flags any other read of the
dataset key in L4-L6 code.

Basis (D715), per shop-day: the day's ``placed`` rows when it has any, else its ``paid`` rows; the
two never mix inside a day. Then a day whose
kept rows are only ``ads_hour_00`` (Connector 0.3.46 posted a whole day as one hour) is skipped and
counted, with no fallback to the paid rows.
Orders and GMV are Shopee's attributed figures as reported (never subtracted from line totals);
cost comes from the row's ``extra`` and an absent cost is None, never 0.
"""

from __future__ import annotations

import uuid
from collections import defaultdict
from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from typing import Any, Protocol

#: the dataset of Shopee's ads-by-hour rows, their stream, and the segment prefix / hour-0 segment
ADS_HOURLY = "ads_hourly"
ADS_HOUR_STREAM = "ads"
ADS_HOUR_PREFIX = "ads_hour_"
ADS_HOUR_ZERO = "ads_hour_00"
PLACED = "placed"
PAID = "paid"


class AdsRow(Protocol):
    """The fields of a ``platform_daily_metrics`` row this loader reads; a Protocol, so the facts
    library never imports the model (L1 imports nothing above L1)."""

    @property
    def day(self) -> date: ...
    @property
    def platform(self) -> str: ...
    @property
    def segment(self) -> str: ...
    @property
    def order_type(self) -> str: ...
    @property
    def orders(self) -> Decimal | None: ...
    @property
    def gmv(self) -> Decimal | None: ...
    @property
    def extra(self) -> Mapping[str, Any] | None: ...


class AdsReader(Protocol):
    """The day-row reader (``PlatformDailyMetricsRepo`` has this method); holds the SQL."""

    async def window(
        self,
        shop_id: uuid.UUID,
        *,
        datasets: Collection[str],
        start: date,
        end: date,
        streams: Collection[str] | None = None,
    ) -> Sequence[AdsRow]: ...


@dataclass(frozen=True)
class AdsHour:
    """One GMT+7 hour summed over the used days; None = no day stated it (unknown, not 0)."""

    hour: int
    orders: Decimal | None
    gmv: Decimal | None
    cost: Decimal | None


@dataclass(frozen=True)
class AdsHours:
    """``days`` used, ``days_skipped`` (hour-00-only placed days) and each used day's basis."""

    hours: tuple[AdsHour, ...]
    days: int
    days_skipped: int
    basis_by_day: dict[date, str]


def _add(total: Decimal | None, value: object) -> Decimal | None:
    if value is None:
        return total
    return (total or Decimal(0)) + Decimal(str(value))


def _shape(rows: Sequence[AdsRow]) -> AdsHours | None:
    by_day: dict[date, list[AdsRow]] = defaultdict(list)
    for r in rows:
        if str(r.segment).startswith(ADS_HOUR_PREFIX):
            by_day[r.day].append(r)
    sums: dict[int, list[Decimal | None]] = {}
    basis_by_day: dict[date, str] = {}
    skipped = 0
    for day, day_rows in sorted(by_day.items()):
        types = {r.order_type for r in day_rows}
        basis = PLACED if PLACED in types else PAID
        kept = [r for r in day_rows if r.order_type == basis]
        if not kept:  # neither placed nor paid rows: not a day of either basis
            continue
        if {r.segment for r in kept} == {ADS_HOUR_ZERO}:
            skipped += 1
            continue
        basis_by_day[day] = basis
        for r in kept:
            hour = int(str(r.segment).rsplit("_", 1)[1])
            acc = sums.setdefault(hour, [None, None, None])
            acc[0] = _add(acc[0], r.orders)
            acc[1] = _add(acc[1], r.gmv)
            acc[2] = _add(acc[2], (r.extra or {}).get("cost"))
    if not sums:
        return None
    hours = tuple(AdsHour(h, sums[h][0], sums[h][1], sums[h][2]) for h in sorted(sums))
    return AdsHours(hours, len(basis_by_day), skipped, basis_by_day)


async def load_ads_by_hour(
    reader: AdsReader, shop_id: uuid.UUID, start: date | None, end: date
) -> AdsHours | None:
    """Shopee's ads by hour over ``[start, end]`` (``start`` None = from the first stored day), one
    query. None = no usable day (a TikTok shop, no rows, or only skipped days): unknown, not 0.

    No platform check here: the reader reads the shop's own platform, and ``ads_hourly`` is a
    Shopee-only ingest dataset, so a TikTok shop has no such rows (ratchet: no new platform
    literal)."""
    found = await reader.window(
        shop_id,
        datasets=[ADS_HOURLY],
        streams=[ADS_HOUR_STREAM],
        start=start or date.min,
        end=end,
    )
    return _shape(found)


__all__ = [
    "ADS_HOURLY",
    "ADS_HOUR_ZERO",
    "AdsHour",
    "AdsHours",
    "AdsReader",
    "AdsRow",
    "load_ads_by_hour",
]
