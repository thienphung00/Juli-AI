"""ETL-B18: write the L3 windows and baselines of one shop (design note §11c; shadow, D453 2).

Called by the per-shop chain's ``windows`` step after gold through :func:`update_shop`: the days
gold rebuilt (:func:`refresh_windows`), or every day the shop has (:func:`rebuild_shop`) when a
row carries an older :data:`WINDOWS_STAMP`, so a windows version bump is rebuilt automatically
on the first chain run after deploy. ``scripts/rebuild_metric_windows.py`` stays an Ops tool.
Reads by key through :func:`load_engine_input` (ETL-B2).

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

ETL-B3 (D688): the engine's cost inputs. Read only where ``capabilities.reads_seller_centre``
(Shopee); elsewhere they stay NULL (unknown).

- A product window's ``ads_gmv`` / ``ads_gmv_direct`` are Shopee's per-product ads GMV on the
  PLACED basis (B9, ``repositories.shopee_product_ads``), where gold has none. Spend stays the gold
  ``ads_spend`` (decision #39: the one ad cost per product). A window with a day that has gold
  spend but no B9 direct GMV, or B9 cost but no gold spend, keeps its ads GMV NULL: never a
  partial sum (it would misstate ROAS). The shop row keeps its gold ads (shop ROAS unknown in t1).
- ``affiliate_gmv`` / ``affiliate_orders`` (product and shop) come from the channel tables, never
  order lines; a window with an order day that has no channel row keeps them NULL.
- :func:`load_engine_input` hands the engine each product's SKU prices and floors from the
  existing floor rule (``shopee_recommendations.loader.floor_prices``, D688 2).

ETL-B5 t5 (D846): :func:`load_engine_input` also hands the engine, per funnel metric, the current
window's worst day of the products whose rule 1 reaches (a) (``a_candidate_items``): ONE statement,
one row per product and metric (egress S1), none read when there is no candidate.

Imports point down only: jobs (L6) -> the engine adapters (cards, L4), the floor rule
(``shopee_recommendations``, L4) and the gold day mapping (``shopee_analytics.stored``, L4) -> the
metrics repository and window sums (L3) -> the B9 ads read (L2).
"""

from __future__ import annotations

import bisect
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
from juli_backend.repositories.metric_windows import ChannelDays, MetricWindowsRepo
from juli_backend.repositories.shopee_product_ads import ProductAdsDay, product_ads_days
from juli_backend.services.bottleneck_engine import EngineInput, adapters
from juli_backend.services.bottleneck_engine.engine import a_candidate_items
from juli_backend.services.bottleneck_engine.inputs import Platform, SkuPrice, WindowDays
from juli_backend.services.capabilities import reads_seller_centre
from juli_backend.services.metrics.registry import DERIVATION_VERSION
from juli_backend.services.metrics.window_sum import (
    DAY_COMPONENTS,
    WINDOW_FIELDS,
    windows_for_end_days,
)
from juli_backend.services.shopee_analytics.stored import day_components
from juli_backend.services.shopee_recommendations import loader as reco_loader

Day = dict[str, Decimal | None]
#: what a stored window holds, versioned: bump it when the window columns or what fills them change
#: (b3.1: ETL-B3, migration 168's affiliate columns and the B9 ads fill). Rows with another stamp
#: are rebuilt by :func:`update_shop` on the next chain run (automatic, no manual step).
WINDOWS_VERSION = "b3.1"
#: ``metric_windows.derivation_version``: the registry's version and the windows version
WINDOWS_STAMP = f"{DERIVATION_VERSION}+w{WINDOWS_VERSION}"
#: the B9 ads fields a product day takes when gold has none, and the affiliate fields
ADS_FIELDS = ("ads_gmv", "ads_gmv_direct")
#: window fields stored as integers
_COUNT_FIELDS = frozenset({"views", "clicks", "orders", "affiliate_orders"})
AFFILIATE_FIELDS = ("affiliate_gmv", "affiliate_orders")


@dataclass
class WindowsReport:
    """What one refresh or rebuild wrote (counts only: no figure, no item id)."""

    windows: int = 0
    baselines: int = 0
    #: a full rebuild (every end day), not the changed-days path
    full: bool = False
    #: window size -> end days whose windows were rewritten
    window_end_days: dict[int, int] = field(default_factory=dict)
    #: window size -> end days whose baselines were rewritten
    baseline_end_days: dict[int, int] = field(default_factory=dict)

    def as_json(self) -> dict[str, Any]:
        return {
            "windows": self.windows,
            "baselines": self.baselines,
            "full": self.full,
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


# -- ETL-B3 inputs merged into the day rows -----------------------------------------------------


@dataclass
class Extras:
    """What the windows read beside gold (ETL-B3): B9 per-product ads and the channel tables.
    ``None`` = not read (not a Seller Centre platform): the fields stay unknown."""

    ads: dict[tuple[str, date], ProductAdsDay] | None = None
    channels: ChannelDays | None = None


#: item (None = shop) -> field -> the order days that leave the field unknown in any window
#: holding them
Holes = dict[str | None, dict[str, list[date]]]


def _merge_extras(by_item: dict[str | None, dict[date, Day]], extras: Extras) -> Holes:
    """Put the B9 ads and the affiliate channel figures on the gold day rows; return, per item
    and field, the order days whose figure is missing (a window holding one is unknown)."""
    holes: Holes = defaultdict(lambda: defaultdict(list))
    for item_id, days in by_item.items():
        for day, row in days.items():
            if row.get("orders") is None:
                continue  # no day of any window
            if extras.ads is not None and item_id is not None:
                if _ads_hole(row, extras.ads.get((item_id, day))):
                    for f in ADS_FIELDS:
                        holes[item_id][f].append(day)
            if extras.channels is not None:
                cell = (
                    extras.channels.shop.get(day)
                    if item_id is None
                    else extras.channels.products.get((item_id, day))
                )
                if cell is None:
                    for f in AFFILIATE_FIELDS:
                        holes[item_id][f].append(day)
                else:
                    row["affiliate_gmv"], row["affiliate_orders"] = cell[0], Decimal(cell[1])
    return holes


def _ads_hole(row: Day, ads: ProductAdsDay | None) -> bool:
    """Set the day's B9 ads GMV where gold has none; True when the day's spend and B9 ads don't
    pair up (gold spend without B9 direct GMV, or B9 cost without gold spend)."""
    if row.get("ads_gmv_direct") is not None:
        return False  # gold states it: gold wins
    spend = row.get("ads_spend")
    if ads is not None:
        row["ads_gmv"], row["ads_gmv_direct"] = ads.gmv_broad, ads.gmv_direct
    spent = spend is not None and spend > 0
    if spent and (ads is None or ads.gmv_direct is None):
        return True
    return ads is not None and (ads.cost or 0) > 0 and spend is None


def _hole_in(days: list[date], end: date, n: int) -> bool:
    """A day of ``days`` (sorted) inside the window of ``n`` days ending ``end``."""
    i = bisect.bisect_left(days, end - timedelta(days=n - 1))
    return i < len(days) and days[i] <= end


async def _read_extras(
    session: AsyncSession, shop_id: uuid.UUID, platform: str, start: date, end: date
) -> Extras:
    if not reads_seller_centre(platform):
        return Extras()
    ads = await product_ads_days(session, shop_id, start, end)
    channels = await MetricWindowsRepo(session).channel_days(shop_id, start, end)
    return Extras(ads, channels)


def _window_row(
    item_id: str | None, end_day: date, sums: Mapping[str, Any], *, partial: bool = False
) -> dict[str, Any]:
    row: dict[str, Any] = {"item_id": item_id, "end_day": end_day, "partial": partial}
    for f in WINDOW_FIELDS:
        v = sums[f]
        row[f] = int(v) if v is not None and f in _COUNT_FIELDS else v
    row["days_with_data"] = sums["days_with_data"]
    row["derivation_version"] = WINDOWS_STAMP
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
    extras: Extras | None = None,
) -> list[dict[str, Any]]:
    """The windows of these end days from the gold day rows (an end day whose window holds no
    order day gets no row: unknown, never 0). A window starting before the item's (or the shop
    row's) first gold day with order data, ``first_days``, is stored ``partial``. ``extras``
    (ETL-B3) are merged into the day rows first; a window holding a hole day of a field keeps
    that field unknown."""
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
    holes = _merge_extras(by_item, extras or Extras())
    out = []
    for item_id, days in by_item.items():
        gaps = {f: sorted(d) for f, d in holes.get(item_id, {}).items()}
        for end, sums in windows_for_end_days(days, n, end_days).items():
            if not sums["days_with_data"]:
                continue
            for f, missing in gaps.items():
                if _hole_in(missing, end, n):
                    sums[f] = None
            partial = adapters.window_is_partial(end, n, first_days.get(item_id))
            out.append(_window_row(item_id, end, sums, partial=partial))
    return out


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
    wins = {n: window_end_days(changed, n, first, last) for n in WINDOW_SIZES}
    spans = [(w[0] - timedelta(days=n - 1), w[-1]) for n, w in wins.items() if w]
    extras = (
        await _read_extras(
            session, shop_id, platform, min(s for s, _ in spans), max(e for _, e in spans)
        )
        if spans
        else Extras()
    )
    for n in WINDOW_SIZES:
        win = wins[n]
        fresh = await _window_rows(repo, shop_id, n, win, first_days, extras)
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
        return WindowsReport(full=True)
    report = await _run(
        session, shop_id, platform, _all_days(*bounds), full=True, write=not dry_run
    )
    report.full = True
    return report


async def update_shop(
    session: AsyncSession, shop_id: uuid.UUID, platform: str, days: Iterable[date]
) -> WindowsReport | None:
    """The windows step's entry (no commit): a shop with a window row an older windows version
    wrote (:data:`WINDOWS_STAMP`) is rebuilt in full (every row ends at the current stamp, so the
    next run takes the normal path); otherwise the changed ``days`` are refreshed. ``None`` when
    there is nothing to do."""
    if await MetricWindowsRepo(session).has_other_stamp(shop_id, WINDOWS_STAMP):
        return await rebuild_shop(session, shop_id, platform)
    changed = list(days)
    if not changed:
        return None
    return await refresh_windows(session, shop_id, platform, changed)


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
    its baseline end days, read in one key query, and (Seller Centre platforms) each product's SKU
    prices and floors from the existing floor rule, with the SKU units of the window."""
    keys = (end_day, *adapters.baseline_end_days(end_day, window_days))
    rows = await MetricWindowsRepo(session).windows(shop_id, window_days, keys)
    seller_centre = reads_seller_centre(platform)
    prices = await _sku_prices(session, shop_id, window_days, end_day) if seller_centre else None
    inp = adapters.engine_input(
        platform,
        window_days,
        end_day,
        [_stored(r) for r in rows],
        ads_read=seller_centre,
        sku_prices=prices,
    )
    return await _with_worst_days(session, shop_id, inp)


async def _with_worst_days(
    session: AsyncSession, shop_id: uuid.UUID, inp: EngineInput
) -> EngineInput:
    """ETL-B5 t5 (D846): per funnel metric, the worst day of the current window of the products
    whose rule 1 reaches (a), in ONE statement returning one row per product and metric (egress
    S1); no candidate, no read."""
    items = a_candidate_items(inp)
    if not items:
        return inp
    start = inp.end_day - timedelta(days=inp.window_days - 1)
    rows = await MetricWindowsRepo(session).worst_funnel_days(shop_id, items, start, inp.end_day)
    return adapters.with_worst_days(inp, items, rows)


async def _sku_prices(
    session: AsyncSession, shop_id: uuid.UUID, window_days: int, end_day: date
) -> dict[str, tuple[SkuPrice, ...]]:
    """The floor rule's per-SKU price, floor and window units, as plain engine values."""
    found = await reco_loader.floor_prices(
        session, shop_id, as_of=end_day, since=end_day - timedelta(days=window_days - 1)
    )
    return {
        item: tuple(SkuPrice(r.sku, r.price, r.floor, r.units) for r in rows)
        for item, rows in found.items()
    }


__all__ = [
    "WINDOWS_STAMP",
    "WINDOWS_VERSION",
    "WindowsReport",
    "baseline_end_days",
    "load_engine_input",
    "rebuild_shop",
    "rebuilt_since",
    "refresh_windows",
    "update_shop",
    "window_end_days",
]
