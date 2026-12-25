"""ETL-B18: write the L3 windows and baselines of one shop (design note §11c; shadow, D453 2).

Called by the per-shop chain's ``windows`` step after gold (:func:`refresh_windows` with the
days gold rebuilt) and by ``scripts/rebuild_metric_windows.py`` (:func:`rebuild_shop`, every
day the shop has). Reads by key through :func:`load_engine_input` (ETL-B2).

- Windows (``metric_windows``): for a changed gold day D, only the end days whose window holds D
  are rewritten, D … D+n-1 for each size n (at most 90 end days per size, never the whole
  history), as differences of cumulative sums (``window_sum.windows_for_end_days``).
- Baselines (``metric_baselines``): a baseline at end day E reads the windows ending E-n,
  E-n-7, … back through the depth (84 days for 7 and 30, 180 for 90) and the current window's
  counts, so D moves the baselines of the end days from D to D + 2n + 7(K-1) - 1 with K the
  baseline window count: D+90 / D+108 / D+263 (:func:`baseline_reach`).
  Each is ``floor_of`` on the input the engine would get (``bottleneck_engine.adapters``).
- End days stop at the shop's newest gold day. Gold basis ``confirmed`` only.
- A window starting before the item's (or the shop row's) first gold day with order data is
  stored ``partial`` and never used as a baseline window (``adapters.window_is_partial``).

Imports point down only: jobs (L6) -> the engine adapters (cards, L4) and the gold day mapping
(``shopee_analytics.stored``, L4) -> the metrics repository and window sums (L3).
"""

from __future__ import annotations

import uuid
from collections import defaultdict
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from decimal import Decimal
from typing import Any, cast

from sqlalchemy.ext.asyncio import AsyncSession

from juli_backend.models.metric_windows import WINDOW_SIZES, MetricWindow
from juli_backend.models.shopee_metrics import ShopeeProductMetricsDaily, ShopeeShopMetricsDaily
from juli_backend.repositories.metric_windows import MetricWindowsRepo
from juli_backend.services.bottleneck_engine import EngineInput, adapters
from juli_backend.services.bottleneck_engine.inputs import Platform, WindowDays
from juli_backend.services.capabilities import reads_seller_centre
from juli_backend.services.metrics.registry import DERIVATION_VERSION
from juli_backend.services.metrics.window_sum import (
    DAY_COMPONENTS,
    WINDOW_FIELDS,
    windows_for_end_days,
)
from juli_backend.services.shopee_analytics.stored import day_components

Day = dict[str, Decimal | None]


@dataclass
class WindowsReport:
    """What one refresh or rebuild wrote (counts only: no figure, no item id)."""

    windows: int = 0
    baselines: int = 0
    #: window size -> end days whose windows were rewritten
    window_end_days: dict[int, int] = field(default_factory=dict)
    #: window size -> end days whose baselines were rewritten
    baseline_end_days: dict[int, int] = field(default_factory=dict)

    def as_json(self) -> dict[str, Any]:
        return {
            "windows": self.windows,
            "baselines": self.baselines,
            "window_end_days": {str(k): v for k, v in self.window_end_days.items()},
            "baseline_end_days": {str(k): v for k, v in self.baseline_end_days.items()},
        }


# -- ranges -------------------------------------------------------------------------------------


def _clip(days: Iterable[date], reach: int, first: date, last: date) -> list[date]:
    out: set[date] = set()
    for d in days:
        lo = max(d, first)
        hi = min(d + timedelta(days=reach - 1), last)
        out.update(lo + timedelta(days=i) for i in range((hi - lo).days + 1))
    return sorted(out)


def window_end_days(days: Iterable[date], window_days: int, first: date, last: date) -> list[date]:
    """The end days whose window of ``window_days`` holds a changed day: D … D+n-1."""
    return _clip(days, window_days, first, last)


def baseline_reach(window_days: int) -> int:
    """How many end days, from a changed day D on, read D in their window or baseline: the
    span from the oldest baseline window's first day to the end day (91 / 109 / 264 for 7 / 30
    / 90, i.e. D … D+90, D+108, D+263)."""
    count = len(adapters.baseline_end_days(date(2000, 1, 1), window_days))
    return 2 * window_days + adapters.STEP_DAYS * (count - 1)


def baseline_end_days(
    days: Iterable[date], window_days: int, first: date, last: date
) -> list[date]:
    """The end days whose baseline (or current window) reads a changed day."""
    return _clip(days, baseline_reach(window_days), first, last)


# -- gold day rows -> the days the window sums read -------------------------------------------


def _shop_day(row: ShopeeShopMetricsDaily) -> Day:
    out = day_components(row)
    out.update(
        views=None if row.views is None else Decimal(row.views),
        clicks=None if row.product_clicks is None else Decimal(row.product_clicks),
        ads_gmv=row.ads_gmv,
        ads_gmv_direct=row.ads_gmv_direct,
        net_revenue=row.net_revenue,
    )
    return out


def _product_day(row: ShopeeProductMetricsDaily) -> Day:
    out: Day = {c: getattr(row, c, None) for c in DAY_COMPONENTS}
    out.update(
        orders=None if row.orders is None else Decimal(row.orders),
        views=None if row.views is None else Decimal(row.views),
        clicks=None if row.clicks is None else Decimal(row.clicks),
        ads_gmv=row.ads_gmv,
        ads_gmv_direct=row.ads_gmv_direct,
        net_revenue=row.net_revenue,
    )
    return out


def _window_row(
    item_id: str | None, end_day: date, sums: Mapping[str, Any], *, partial: bool = False
) -> dict[str, Any]:
    row: dict[str, Any] = {"item_id": item_id, "end_day": end_day, "partial": partial}
    for f in WINDOW_FIELDS:
        v = sums[f]
        row[f] = int(v) if v is not None and f in ("views", "clicks", "orders") else v
    row["days_with_data"] = sums["days_with_data"]
    row["derivation_version"] = DERIVATION_VERSION
    return row


def _stored(row: MetricWindow) -> dict[str, Any]:
    out: dict[str, Any] = {f: getattr(row, f) for f in WINDOW_FIELDS}
    out.update(
        item_id=row.item_id,
        end_day=row.end_day,
        days_with_data=row.days_with_data,
        partial=row.partial,
    )
    return out


# -- write --------------------------------------------------------------------------------------


async def _window_rows(
    repo: MetricWindowsRepo,
    shop_id: uuid.UUID,
    n: int,
    end_days: list[date],
    first_days: Mapping[str | None, date],
) -> list[dict[str, Any]]:
    """The windows of these end days from the gold day rows (an end day whose window holds no
    order day gets no row: unknown, never 0). A window starting before the item's (or the shop
    row's) first gold day with order data, ``first_days``, is stored ``partial``."""
    if not end_days:
        return []
    shop_rows, product_rows = await repo.gold_rows(
        shop_id, end_days[0] - timedelta(days=n - 1), end_days[-1]
    )
    by_item: dict[str | None, dict[date, Day]] = defaultdict(dict)
    for s in shop_rows:
        by_item[None][s.day] = _shop_day(s)
    for p in product_rows:
        by_item[p.item_id][p.day] = _product_day(p)
    return [
        _window_row(
            item_id,
            end,
            sums,
            partial=adapters.window_is_partial(end, n, first_days.get(item_id)),
        )
        for item_id, days in by_item.items()
        for end, sums in windows_for_end_days(days, n, end_days).items()
        if sums["days_with_data"]
    ]


def _baseline_rows(
    windows: Iterable[Mapping[str, Any]], platform: str, n: int, end_days: list[date]
) -> list[dict[str, Any]]:
    """The baselines of these end days: ``floor_of`` (through the adapter) on the input the
    engine would get from ``windows``."""
    by_end: dict[date, list[Mapping[str, Any]]] = defaultdict(list)
    for w in windows:
        by_end[w["end_day"]].append(w)
    rows: list[dict[str, Any]] = []
    for end in end_days:
        keys = (end, *adapters.baseline_end_days(end, n))
        held = [r for k in keys for r in by_end.get(k, ())]
        inp = adapters.engine_input(
            cast(Platform, platform),
            cast(WindowDays, n),
            end,
            held,
            ads_read=reads_seller_centre(platform),
        )
        marks = adapters.partial_marks(cast(WindowDays, n), end, held)
        rows += [{**r, "end_day": end} for r in adapters.baseline_rows(inp, marks)]
    return rows


async def _run(
    session: AsyncSession,
    shop_id: uuid.UUID,
    platform: str,
    days: Iterable[date],
    *,
    full: bool,
    write: bool,
) -> WindowsReport:
    """``full``: every end day is recomputed, so the baselines read the fresh windows in memory
    (nothing stored is read: a dry run works before migration 162). Otherwise the fresh windows
    are written first and the baselines read the stored ones (their older windows included)."""
    report = WindowsReport()
    changed = sorted(set(days))
    repo = MetricWindowsRepo(session)
    bounds = await repo.gold_bounds(shop_id)
    if not changed or bounds is None:
        return report
    first, last = bounds
    first_days = await repo.first_order_days(shop_id)
    for n in WINDOW_SIZES:
        win = window_end_days(changed, n, first, last)
        fresh = await _window_rows(repo, shop_id, n, win, first_days)
        if write:
            await repo.replace_windows(shop_id, n, win, fresh)
        report.windows += len(fresh)
        report.window_end_days[n] = len(win)
        base = baseline_end_days(changed, n, first, last)
        if not base:
            continue
        if full:
            source: list[Mapping[str, Any]] = list(fresh)
        else:
            lo = adapters.oldest_needed_end_day(base[0], n)
            source = [_stored(w) for w in await repo.windows_between(shop_id, n, lo, base[-1])]
        rows = _baseline_rows(source, platform, n, base)
        if write:
            await repo.replace_baselines(shop_id, n, base, rows)
        report.baselines += len(rows)
        report.baseline_end_days[n] = len(base)
    return report


async def refresh_windows(
    session: AsyncSession, shop_id: uuid.UUID, platform: str, days: Iterable[date]
) -> WindowsReport:
    """Rewrite the windows and baselines the changed gold ``days`` move (no commit)."""
    return await _run(session, shop_id, platform, days, full=False, write=True)


async def rebuild_shop(
    session: AsyncSession, shop_id: uuid.UUID, platform: str, *, dry_run: bool = False
) -> WindowsReport:
    """Every window and baseline of the shop over all the gold days it has (no commit).
    ``dry_run``: compute and count only; nothing is deleted or written (read-only DSN)."""
    repo = MetricWindowsRepo(session)
    bounds = await repo.gold_bounds(shop_id)
    if not dry_run:
        await repo.clear_shop(shop_id)
    if bounds is None:
        return WindowsReport()
    return await _run(session, shop_id, platform, _all_days(*bounds), full=True, write=not dry_run)


def _all_days(first: date, last: date) -> list[date]:
    return [first + timedelta(days=i) for i in range((last - first).days + 1)]


async def rebuilt_since(session: AsyncSession, shop_id: uuid.UUID, since: datetime) -> list[date]:
    """The gold days (re)built at or after ``since`` (the catch-up's changed days)."""
    return await MetricWindowsRepo(session).rebuilt_days_since(shop_id, since)


# -- read (ETL-B2) ----------------------------------------------------------------------------


async def load_engine_input(
    session: AsyncSession,
    shop_id: uuid.UUID,
    platform: Platform,
    window_days: WindowDays,
    end_day: date,
) -> EngineInput:
    """The engine input of one (shop, window, end day): the stored windows of the end day and
    its baseline end days, read in one key query."""
    keys = (end_day, *adapters.baseline_end_days(end_day, window_days))
    rows = await MetricWindowsRepo(session).windows(shop_id, window_days, keys)
    return adapters.engine_input(
        platform,
        window_days,
        end_day,
        [_stored(r) for r in rows],
        ads_read=reads_seller_centre(platform),
    )


__all__ = [
    "WindowsReport",
    "baseline_end_days",
    "load_engine_input",
    "rebuild_shop",
    "rebuilt_since",
    "refresh_windows",
    "window_end_days",
]
