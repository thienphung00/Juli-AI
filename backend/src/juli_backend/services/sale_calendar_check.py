"""The daily sale-calendar check (R1-S1, D470, D487 Q-D): GMV spikes on a day the calendar misses.

``juli_backend.sale_calendar_check`` (daily, worker): first the base rows of the current and the
next year are made sure of (``facts.calendar.ensure_base_rows``, as ``juli_ops``; only a
(platform, year) with no row is seeded), then the calendar is read once, then for every shop:

- the shop's stored days (``shop_metrics_daily``: complete days with a GMV, order type
  ``confirmed``, the one the stored readers use);
- each of the last :data:`CHECK_DAYS` days up to yesterday (VN) that is not a sale day of the
  shop's platform is a SPIKE when its GMV is above :data:`SPIKE_FACTOR` x the median GMV of the
  non-sale days among the :data:`BASELINE_DAYS` days before it, with at least
  :data:`MIN_BASELINE_DAYS` such days and a median above 0.

A spike is ONE structured log line (``sale_calendar_spike``: shop id, platform, day, ratio,
baseline day count): no table, no card, no number changed. Idempotent per (shop, day): the
result is a pure function of the stored days and the calendar, nothing is written besides the
seed rows (which a second run finds present). A shop that fails is counted and never stops the
rest. The owner reads the lines and adds a row by a read-reviewed SQL command (D484 Q9).
"""

from __future__ import annotations

import logging
import statistics
import uuid
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import date, timedelta
from decimal import Decimal
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from juli_backend.facts import calendar
from juli_backend.models.shopee_metrics import ShopeeShopMetricsDaily

logger = logging.getLogger(__name__)

SPIKE_FACTOR = 3.0
BASELINE_DAYS = 28
MIN_BASELINE_DAYS = 14
#: the days each run looks at, ending yesterday (data for a day can arrive a few days late)
CHECK_DAYS = 7
#: the stored order type every reader uses (``shopee_analytics.stored.ORDER_TYPE``)
ORDER_TYPE = "confirmed"
LOG_EVENT = "sale_calendar_spike"


@dataclass(frozen=True)
class Spike:
    day: date
    #: the day's GMV / the baseline median, rounded to 2 places
    ratio: float
    baseline_days: int


def find_spikes(
    gmv_by_day: Mapping[date, Decimal],
    *,
    platform: str,
    last_day: date,
    snapshot: calendar.CalendarSnapshot,
) -> list[Spike]:
    """The spikes among the :data:`CHECK_DAYS` days ending ``last_day`` (pure)."""
    out: list[Spike] = []
    for back in range(CHECK_DAYS - 1, -1, -1):
        day = last_day - timedelta(days=back)
        if day not in gmv_by_day or snapshot.is_sale_day(platform, day):
            continue
        baseline = [
            gmv_by_day[d]
            for d in (day - timedelta(days=i) for i in range(1, BASELINE_DAYS + 1))
            if d in gmv_by_day and not snapshot.is_sale_day(platform, d)
        ]
        if len(baseline) < MIN_BASELINE_DAYS:
            continue
        median = statistics.median(baseline)
        if median <= 0:
            continue
        ratio = float(gmv_by_day[day] / median)
        if ratio > SPIKE_FACTOR:
            out.append(Spike(day, round(ratio, 2), len(baseline)))
    return out


async def stored_gmv(
    session: AsyncSession, shop_id: uuid.UUID, *, first: date, last: date
) -> dict[date, Decimal]:
    """The shop's complete days with a GMV in ``[first, last]`` (one query; caller holds the
    shop's scope)."""
    rows = (
        await session.execute(
            select(ShopeeShopMetricsDaily.day, ShopeeShopMetricsDaily.gmv).where(
                ShopeeShopMetricsDaily.shop_id == shop_id,
                ShopeeShopMetricsDaily.order_type == ORDER_TYPE,
                ShopeeShopMetricsDaily.complete.is_(True),
                ShopeeShopMetricsDaily.gmv.is_not(None),
                ShopeeShopMetricsDaily.day >= first,
                ShopeeShopMetricsDaily.day <= last,
            )
        )
    ).all()
    return {day: Decimal(gmv) for day, gmv in rows}


def window(today: date) -> tuple[date, date]:
    """The stored days one run reads: the baseline of the oldest checked day .. yesterday."""
    last = today - timedelta(days=1)
    return last - timedelta(days=CHECK_DAYS - 1 + BASELINE_DAYS), last


async def check_shop(
    session: AsyncSession,
    shop_id: uuid.UUID,
    platform: str,
    *,
    today: date,
    snapshot: calendar.CalendarSnapshot,
) -> list[Spike]:
    first, last = window(today)
    gmv = await stored_gmv(session, shop_id, first=first, last=last)
    return find_spikes(gmv, platform=platform, last_day=last, snapshot=snapshot)


async def run_all(
    factory: Callable[[], Any], *, today: date | None = None, seed: bool = True
) -> dict[str, int]:
    """Seed missing years, read the calendar once, check every shop; returns counts only."""
    from juli_backend.database.tenant_context import with_shop_scope
    from juli_backend.services.ops.overview import list_shops
    from juli_backend.services.shop_proposals.lifecycle import vn_today

    day = today or vn_today()
    seeded = 0
    async with factory() as session:
        if seed:
            seeded = await calendar.ensure_base_rows(session, (day.year, day.year + 1))
            await session.commit()
        snapshot = await calendar.load(session)
        calendar.install(snapshot)
        shops = [(s.shop_id, s.platform) for s in await list_shops(session)]
    spikes = failed = 0
    for shop_id, platform in shops:
        if platform not in calendar.BASE_RULES:
            continue
        try:
            async with factory() as session:
                async with with_shop_scope(session, shop_id):
                    found = await check_shop(
                        session, shop_id, platform, today=day, snapshot=snapshot
                    )
        except Exception as exc:  # type only: a message can carry client values
            failed += 1
            logger.error(
                "sale_calendar_check_shop_failed",
                extra={"shop_id": str(shop_id), "error_type": type(exc).__name__},
            )
            continue
        for spike in found:
            spikes += 1
            logger.warning(
                LOG_EVENT,
                extra={
                    "shop_id": str(shop_id),
                    "platform": platform,
                    "day": spike.day.isoformat(),
                    "ratio": spike.ratio,
                    "baseline_days": spike.baseline_days,
                },
            )
    return {"shops": len(shops), "seeded": seeded, "spikes": spikes, "failed": failed}


__all__ = [
    "BASELINE_DAYS",
    "CHECK_DAYS",
    "LOG_EVENT",
    "MIN_BASELINE_DAYS",
    "SPIKE_FACTOR",
    "Spike",
    "check_shop",
    "find_spikes",
    "run_all",
    "stored_gmv",
    "window",
]
