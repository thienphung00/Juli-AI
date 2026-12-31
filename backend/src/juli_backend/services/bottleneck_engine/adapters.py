"""ETL-B2: stored windows (``metric_windows`` rows, ETL-B18) -> the engine's ``EngineInput``.

Pure, like the rest of the package: the caller (``jobs/metric_windows``) reads the rows of one
(shop, window, end day) key and of the baseline end days in one indexed query and hands them in
as plain mappings. Rules (spec ETL-B2, D662, design note G9):

- unknown stays ``None``, never 0; a window with no stored row is left out of the baseline;
- ``net_revenue_known`` NULL or 0 means the cost parts are not known (D662 1): net revenue,
  contribution, offers, affiliate cost and profit are then ``None``;
- contribution and offers are evaluated by the registry from the stored components;
- pseudo items (``__residual__``, ``sku:`` placeholders) are dropped;
- a gift product (orders > 0 and GMV 0 over the window) is dropped (D662 3); gift lines inside a
  selling product stay in its sums;
- TikTok ads stay unknown (D393: no ads read granted); TikTok Shop-tab orders have no field here,
  so they are unknown by construction;
- ETL-B3: the stored ``ads_gmv_direct`` of a product is Shopee's per-product direct ads GMV on the
  PLACED basis (B9, written by the windows job); ``affiliate_gmv`` / ``affiliate_orders`` come
  from the channel tables. ``sku_prices`` (the floor rule's per-SKU price, floor and units, read
  by the caller) go on the current window of their product only (a current-state input);
- baseline windows follow the input contract in ``MODULE.md`` (:func:`baseline_end_days`);
- a partial window (it starts before the item's, or the shop row's, first gold day with order
  data: the stored ``partial`` flag, :func:`window_is_partial`) is never a baseline window, so it
  never reaches ``floor_of`` and cannot pull a floor low; :func:`partial_marks` counts what was
  left out. A gap day in the middle of history is not partial: it keeps the registry's
  ``sum_days`` convention (no order data = no day of the window).

:func:`baseline_rows` gives the ``metric_baselines`` rows of an input through ``floors.floor_of``,
the engine's own floor maths (D662 2): there is no second implementation.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, replace
from datetime import date, timedelta
from decimal import Decimal
from typing import Any

from juli_backend.services.metrics.compute import raw_value

from .floors import COST_RATIO, FUNNEL, floor_of, window_metric
from .inputs import (
    EngineInput,
    EngineParams,
    ItemSeries,
    PeriodSums,
    Platform,
    SkuPrice,
    WindowDays,
    WorstDay,
)

#: = ``models.shopee_metrics.RESIDUAL_ITEM`` and ``services.ingest.combo_parent.PLACEHOLDER``
#: (checked by ``tests/unit/test_b2_engine_adapters.py``; the engine imports no model)
RESIDUAL_ITEM = "__residual__"
PLACEHOLDER_PREFIX = "sku:"
#: the days the baseline windows cover before the current window (design note §11b)
BASELINE_DEPTH: Mapping[int, int] = {7: 84, 30: 84, 90: 180}
STEP_DAYS = 7

WindowRow = Mapping[str, Any]


def baseline_end_days(end_day: date, window_days: int) -> tuple[date, ...]:
    """The end days of the baseline windows of the window ending on ``end_day``: the newest ends
    the day before the window starts, then every 7 days back, each window wholly inside the depth
    (84 days for 7 and 30, 180 for 90); newest last."""
    count = (BASELINE_DEPTH[window_days] - window_days) // STEP_DAYS + 1
    newest = end_day - timedelta(days=window_days)
    return tuple(newest - timedelta(days=STEP_DAYS * k) for k in reversed(range(count)))


def oldest_needed_end_day(end_day: date, window_days: int) -> date:
    """The oldest stored end day an input for ``end_day`` reads."""
    return baseline_end_days(end_day, window_days)[0]


def is_pseudo(item_id: str | None) -> bool:
    return item_id is not None and (
        item_id == RESIDUAL_ITEM or item_id.startswith(PLACEHOLDER_PREFIX)
    )


def window_is_partial(end_day: date, window_days: int, first_day: date | None) -> bool:
    """The window ending ``end_day`` starts before ``first_day``, the item's (or the shop row's)
    first gold day with order data: its sum covers days the item had no history for yet."""
    return first_day is not None and end_day - timedelta(days=window_days - 1) < first_day


def is_partial(row: WindowRow) -> bool:
    """The stored window is partial (``metric_windows.partial``)."""
    return bool(row.get("partial"))


@dataclass(frozen=True)
class PartialMark:
    """What :func:`engine_input` left out of one item's input as partial."""

    #: baseline windows that exist but are partial (not handed to the engine)
    baseline_windows: int = 0
    #: the current window itself is partial (then so is every baseline window before it)
    current: bool = False


def is_gift(sums: PeriodSums) -> bool:
    return sums.orders is not None and sums.orders > 0 and sums.gmv == 0


def _num(row: WindowRow, field: str) -> Decimal | None:
    v = row.get(field)
    return None if v is None else Decimal(v)


def _registry(metric_id: str, comps: dict[str, Decimal | None]) -> Decimal | None:
    value = raw_value(metric_id, comps)
    return value if isinstance(value, Decimal) else None


def period_sums(
    row: WindowRow, platform: str, *, ads_read: bool, end_day: date | None = None
) -> PeriodSums:
    """One stored window as the engine's sums (the rules in the module docstring)."""
    nrk = _num(row, "net_revenue_known")
    costs_known = nrk is not None and nrk > 0
    # ``ads_read`` comes from the caller (``capabilities.reads_seller_centre``): the engine imports
    # nothing below L3. False (TikTok until the Business API grant, D393 / ETL-B12): ads unknown
    ads = ads_read
    comps = {
        f: _num(row, f)
        for f in (
            "net_revenue_known",
            "cogs",
            "packaging",
            "fees",
            "shipping_net",
            "offer_promo",
            "offer_voucher",
            "offer_combo",
        )
    }
    return PeriodSums(
        views=_num(row, "views"),
        clicks=_num(row, "clicks"),
        orders=_num(row, "orders"),
        gmv=_num(row, "gmv"),
        ads_spend=_num(row, "ads_spend") if ads else None,
        ads_gmv_direct=_num(row, "ads_gmv_direct") if ads else None,
        affiliate_commission=_num(row, "affiliate_commission") if costs_known else None,
        affiliate_gmv=_num(row, "affiliate_gmv"),
        affiliate_orders=_num(row, "affiliate_orders"),
        offers_cost=_registry("cost_offers", comps) if costs_known else None,
        net_revenue=_num(row, "net_revenue") if costs_known else None,
        net_revenue_known=nrk if costs_known else None,
        contribution=_registry("contribution", comps) if costs_known else None,
        profit=_num(row, "profit") if costs_known else None,
        end_day=end_day,
    )


def engine_input(
    platform: Platform,
    window_days: WindowDays,
    end_day: date,
    rows: Iterable[WindowRow],
    params: EngineParams | None = None,
    *,
    ads_read: bool,
    sku_prices: Mapping[str, tuple[SkuPrice, ...]] | None = None,
) -> EngineInput:
    """The engine input of one (shop, window, end day) from its stored rows: the current window
    (``end_day``) and the baseline end days, shop row ``item_id`` None. ``sku_prices`` (product
    id -> its SKUs' price, floor and units) is set on the product's series; a product it lacks
    keeps ``None`` (unknown)."""
    prices = sku_prices or {}
    by_item: dict[str | None, dict[date, WindowRow]] = defaultdict(dict)
    for row in rows:
        by_item[row["item_id"]][row["end_day"]] = row
    base_days = baseline_end_days(end_day, window_days)

    def series(item_id: str | None, current: WindowRow | None) -> ItemSeries:
        stored = by_item.get(item_id, {})
        window = (
            PeriodSums() if current is None else period_sums(current, platform, ads_read=ads_read)
        )
        baseline = tuple(
            period_sums(stored[d], platform, ads_read=ads_read, end_day=d)
            for d in base_days
            if d in stored and not is_partial(stored[d])
        )
        return ItemSeries(item_id, window, baseline)

    shop = series(None, by_item.get(None, {}).get(end_day))
    products = []
    for item_id in sorted(i for i in by_item if i is not None and not is_pseudo(i)):
        current = by_item[item_id].get(end_day)
        if current is None:
            continue
        item = series(item_id, current)
        item = replace(item, sku_prices=prices.get(item_id) or None)
        if not is_gift(item.window):
            products.append(item)
    return EngineInput(
        platform, window_days, end_day, shop, tuple(products), params or EngineParams()
    )


#: the funnel columns of the daily product table the worst-day read returns (ETL-B5 t5, D846)
DAY_FIELDS = ("views", "clicks", "orders", "gmv")


def _funnel(row: WindowRow, prefix: str) -> PeriodSums:
    return PeriodSums(
        views=_num(row, f"{prefix}views"),
        clicks=_num(row, f"{prefix}clicks"),
        orders=_num(row, f"{prefix}orders"),
        gmv=_num(row, f"{prefix}gmv"),
    )


def with_worst_days(
    inp: EngineInput, item_ids: Iterable[str], rows: Iterable[WindowRow]
) -> EngineInput:
    """ETL-B5 t5 (D846): the worst-day rows of the batched read (plain mappings: ``item_id``,
    ``metric``, ``day``, :data:`DAY_FIELDS`, ``w_<field>`` the window's stated sums, ``days``) as
    ``ItemSeries.worst_days`` of the asked products, in row order. An asked product without a row
    gets ``()`` (the engine's check is then unavailable, edge 5); a product not asked keeps
    ``None``. Unknown stays ``None``."""
    asked = set(item_ids)
    by_item: dict[str, list[WorstDay]] = {i: [] for i in asked}
    for row in rows:
        if row["item_id"] in asked:
            by_item[row["item_id"]].append(
                WorstDay(
                    metric=row["metric"],
                    day=row["day"],
                    sums=_funnel(row, ""),
                    window=_funnel(row, "w_"),
                    days=int(row["days"]),
                )
            )
    products = tuple(
        replace(p, worst_days=tuple(by_item[p.item_id])) if p.item_id in asked else p
        for p in inp.products
    )
    return replace(inp, products=products)


def partial_marks(
    window_days: WindowDays, end_day: date, rows: Iterable[WindowRow]
) -> dict[str | None, PartialMark]:
    """Per item (shop row ``None``): the partial rows :func:`engine_input` leaves out of the
    input of ``end_day`` (only items with at least one)."""
    base = set(baseline_end_days(end_day, window_days))
    counts: dict[str | None, int] = defaultdict(int)
    current: set[str | None] = set()
    for row in rows:
        if not is_partial(row):
            continue
        if row["end_day"] == end_day:
            current.add(row["item_id"])
        elif row["end_day"] in base:
            counts[row["item_id"]] += 1
    return {item: PartialMark(counts.get(item, 0), item in current) for item in {*counts, *current}}


def baseline_rows(
    inp: EngineInput, partial: Mapping[str | None, PartialMark] | None = None
) -> list[dict[str, Any]]:
    """One ``metric_baselines`` row per item (shop first) and engine metric: ``floor_of``'s
    baseline, σ, floor (funnel) or ceiling (cost) and windows used. A thin metric (``floor_of``
    None) keeps its row with baseline / σ / bound None and the count of windows that know it.
    ``partial`` (:func:`partial_marks` of the same rows) marks each row with the partial baseline
    windows left out (``partial_windows``) and whether the current window is partial
    (``current_partial``); the input itself already holds no partial baseline window."""
    marks = partial or {}
    metrics = [(name, metric_id, False) for name, (metric_id, _) in FUNNEL.items()]
    metrics += [(name, metric_id, True) for name, metric_id in COST_RATIO.items()]
    out: list[dict[str, Any]] = []
    for item in (inp.shop, *inp.products):
        mark = marks.get(item.item_id, PartialMark())
        for name, metric_id, cost in metrics:
            fl = floor_of(item, name, inp.params, cost=cost)
            used = (
                fl.windows_used
                if fl is not None
                else sum(
                    1 for w in item.baseline_windows if window_metric(w, metric_id) is not None
                )
            )
            out.append(
                {
                    "item_id": item.item_id,
                    "metric": name,
                    "kind": "ceiling" if cost else "floor",
                    "baseline": None if fl is None else fl.baseline,
                    "sigma": None if fl is None else fl.sigma,
                    "bound": None if fl is None else fl.bound,
                    "windows_used": used,
                    "partial_windows": mark.baseline_windows,
                    "current_partial": mark.current,
                }
            )
    return out


__all__ = [
    "BASELINE_DEPTH",
    "DAY_FIELDS",
    "STEP_DAYS",
    "PLACEHOLDER_PREFIX",
    "PartialMark",
    "RESIDUAL_ITEM",
    "baseline_end_days",
    "baseline_rows",
    "engine_input",
    "is_gift",
    "is_partial",
    "is_pseudo",
    "oldest_needed_end_day",
    "partial_marks",
    "period_sums",
    "window_is_partial",
    "with_worst_days",
]
