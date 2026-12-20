"""Date-range analytics with bounded-parallel detail calls (fast track SPEC §3.3–3.5).

``sync.py::sync_analytics`` fetches one fixed day, ``[yesterday, today)``,
every fifteen minutes, with one serial detail call per SKU and per product.
This module is the range-shaped replacement the per-shop scheduler, the
bootstrap fast phase and the history phase share:

- **date range** (§3.4): A-31 SKU detail, A-33 product detail and A-36 shop
  performance take ``start_date_ge`` / ``end_date_lt`` and answer with daily
  ``intervals[]`` -- one call per product per range, not per day. A range
  longer than ``TIKTOK_ANALYTICS_MAX_RANGE_DAYS`` is split into windows.
- **bounded parallelism** (§3.5): the per-product / per-SKU detail calls run
  ``TIKTOK_ANALYTICS_DETAIL_CONCURRENCY`` at a time (default 5). The vendor
  client is synchronous ``requests``, so each call runs in a worker thread via
  ``asyncio.to_thread`` (which copies the context, so the enclosing
  ``pagination_scope`` budget travels with it). Everything that touches the
  database -- the ETL handoff -- runs back on the event loop, one row at a
  time, in the consuming coroutine: the ``AsyncSession`` is never shared across
  threads or used concurrently.
- **rate limiter**: every vendor call still goes through ``_acquire`` (the
  per-endpoint Redis window), called on the event loop before the call is
  dispatched to a thread. When the window is exhausted the caller either backs
  off until it resets (``wait_on_rate_limit=True``) or stops issuing detail
  calls for that endpoint group, as ``sync_analytics`` always has.
- **cycle budget**: ``deadline.check`` runs before every detail call, so an
  exhausted budget stops new calls and raises ``PollCycleTimeoutError``; calls
  already in a thread finish (``requests`` cannot be preempted) and their
  results are discarded.

ROWS THAT ARE NOT DAILY ARE NEVER STORED. If the vendor answers a multi-day
request with one aggregate interval instead of daily ones, writing it would put
a 30-day total into a column every reader treats as one day. Such rows are
dropped and counted (``non_daily_rows_dropped``, logged at ERROR); for A-36 the
window is then re-fetched one day at a time, which is cheap (one call per day).
The A-32 list rows (aggregates over the requested window by definition) are
handed off only for single-day windows, preserving ``sync_analytics``'s fallback
semantics there.

PRODUCTS ONE DAY AT A TIME (ETL-B13). A-34 has no per-day granularity, so the
product list is read ONE CALL PER DAY of the window (G-SPEED: one list call per
history day). A-33 defaults to ``granularity=ALL`` (one aggregate interval for
the window, which the rule above would drop); it is asked with
``PRODUCT_DETAIL_GRANULARITY`` (``1D``) once per listed product per window. Each
day's one-day list row is merged into that day's detail row through P1-A's
``merge_product_analytics_rows`` (``integrations/tiktok/mapping.py``: the detail
wins, the list fills what the detail lacks); a day with no detail row hands off
the list row alone.

OUT OF RANGE IS PER DATASET (ETL-B17). SKU, product and shop data
(``HISTORY_DATASETS``) are refused at different depths. ``refused_datasets``
names the ones TikTok refused in this range; ``out_of_range`` is set only when
every dataset still walked was refused; ``skip_datasets`` leaves out the ones
whose walk already ended.
"""

from __future__ import annotations

import asyncio
import logging
import os
import time
from collections.abc import Awaitable, Callable, Iterable
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta
from functools import partial
from typing import Any, Protocol

from juli_backend.integrations.tiktok import (
    ANALYTICS_LIVE_PERFORMANCE_LIST_PATH,
    ANALYTICS_SHOP_PERFORMANCE_PATH,
    ANALYTICS_SHOP_PRODUCTS_PERFORMANCE_PATH,
    ANALYTICS_SHOP_SKUS_PERFORMANCE_PATH,
    AuthenticationError,
    PermissionDeniedError,
    RateLimiter,
    RateLimitError,
    TikTokAPIError,
    TikTokSystemError,
    analytics_shop_performance_per_hour_path,
    analytics_shop_product_performance_path,
    analytics_shop_sku_performance_path,
    expand_analytics_live_session,
    expand_analytics_product_detail,
    expand_analytics_product_list_item,
    expand_analytics_shop_performance,
    expand_analytics_shop_performance_per_hour,
    expand_analytics_sku_detail,
    expand_analytics_sku_list_item,
)
from juli_backend.services.ingest import noted_call
from juli_backend.services.ingest_dispatch import HandoffFn
from juli_backend.workers.services.polling.sync import (
    SyncOutcome,
    _acquire,
    _handoff_analytics_rows,
    _StepRun,
)

logger = logging.getLogger(__name__)

DETAIL_CONCURRENCY_ENV = "TIKTOK_ANALYTICS_DETAIL_CONCURRENCY"
_DEFAULT_DETAIL_CONCURRENCY = 5
MAX_RANGE_DAYS_ENV = "TIKTOK_ANALYTICS_MAX_RANGE_DAYS"
_DEFAULT_MAX_RANGE_DAYS = 30
#: How many backoff waits one call may spend on an exhausted window before the
#: caller gives up on it. Bounds a limiter whose TTL never resets.
_MAX_RATE_LIMIT_WAITS = 30

SleepFn = Callable[[float], Awaitable[None]]
MergeListRowFn = Callable[[list[dict[str, Any]], dict[str, Any] | None], list[dict[str, Any]]]

_DAILY_GRAINS = frozenset({"shop", "product", "sku"})
#: ETL-B17: the datasets one history window reads; each may hit TikTok's limit on its own.
HISTORY_DATASETS = frozenset({"sku", "product", "shop"})
_ACTIVITY_METRICS = ("gmv", "orders_count", "items_sold", "sku_orders", "visitors", "customers")


def detail_concurrency() -> int:
    """Bounded pool size for per-product / per-SKU detail calls."""
    try:
        value = int(os.getenv(DETAIL_CONCURRENCY_ENV, str(_DEFAULT_DETAIL_CONCURRENCY)))
    except ValueError:
        value = _DEFAULT_DETAIL_CONCURRENCY
    return max(1, value)


def max_range_days() -> int:
    """The longest window one detail call is asked for."""
    try:
        value = int(os.getenv(MAX_RANGE_DAYS_ENV, str(_DEFAULT_MAX_RANGE_DAYS)))
    except ValueError:
        value = _DEFAULT_MAX_RANGE_DAYS
    return max(1, value)


class DeadlineLike(Protocol):
    """The slice of ``orchestrate._CycleDeadline`` this module needs."""

    def check(self, *, stage: str) -> float: ...


def parse_vendor_date(value: Any) -> date | None:
    if not value:
        return None
    try:
        return date.fromisoformat(str(value)[:10])
    except ValueError:
        return None


def _merge_product_list_row(
    detail_rows: list[dict[str, Any]], list_row: dict[str, Any] | None
) -> list[dict[str, Any]]:
    """Merge the A-34 list row into the A-33 detail rows (P1-A hook).

    Resolved at call time so this branch neither copies nor depends on P1-A's
    function: until ``merge_product_analytics_rows`` exists in
    ``integrations/tiktok/mapping.py`` this returns ``detail_rows`` unchanged.
    """
    if list_row is None or not detail_rows:
        return detail_rows
    from juli_backend.integrations.tiktok import mapping as _mapping

    merge = getattr(_mapping, "merge_product_analytics_rows", None)
    if merge is None:
        return detail_rows
    return list(merge(detail_rows, list_row))


@dataclass
class AnalyticsRangeResult:
    """What one range pass did, beyond the step's outcome triple."""

    outcome: SyncOutcome
    start: date
    end_exclusive: date
    latest_available_date: date | None = None
    detail_calls: int = 0
    list_calls: int = 0
    listed_products: int = 0
    listed_skus: int = 0
    shop_activity: bool = False
    rate_limited: bool = False
    list_failed: bool = False
    out_of_range: bool = False
    #: ETL-B17: datasets TikTok refused as out of range in some window while others answered.
    refused_datasets: frozenset[str] = frozenset()
    #: ETL-B17 C1: the per-product read (A-33) refused this range with its look-back code;
    #: no window ending on or before this day needs an A-33 call (:func:`a33_needed`).
    a33_ended_before: date | None = None
    non_daily_rows_dropped: int = 0
    days_with_rows: set[str] = field(default_factory=set)

    @property
    def has_data(self) -> bool:
        """Did TikTok return anything for this range at all?"""
        return bool(self.listed_products or self.listed_skus or self.shop_activity)

    @property
    def complete(self) -> bool:
        """Every list endpoint answered and no detail call was refused.

        A detail call that failed with a vendor error for one product is not
        incompleteness -- it is logged and the product falls back -- but a
        rate-limit refusal is: a cursor must not advance past a window whose
        calls were never made.
        """
        return not (self.rate_limited or self.list_failed or self.out_of_range)


@dataclass
class _Counters:
    detail_calls: int = 0
    list_calls: int = 0
    rate_limited: bool = False
    non_daily: int = 0
    latest: date | None = None
    days: set[str] = field(default_factory=set)
    last_error: BaseException | None = None

    def see_latest(self, response: Any) -> None:
        if isinstance(response, dict):
            seen = parse_vendor_date(response.get("latest_available_date"))
            if seen is not None and (self.latest is None or seen > self.latest):
                self.latest = seen


def _is_daily(row: dict[str, Any]) -> bool:
    if row.get("grain") not in _DAILY_GRAINS or row.get("hour_index") is not None:
        return True
    start = parse_vendor_date(row.get("start_date"))
    end = parse_vendor_date(row.get("end_date"))
    if start is None or end is None:
        return True
    return (end - start).days == 1


def _daily_only(rows: Iterable[dict[str, Any]], counters: _Counters, *, source: str) -> list[dict]:
    kept: list[dict[str, Any]] = []
    for row in rows:
        if _is_daily(row):
            kept.append(row)
            if row.get("grain") in _DAILY_GRAINS and row.get("start_date"):
                counters.days.add(str(row["start_date"])[:10])
        else:
            counters.non_daily += 1
            logger.error(
                "analytics_range_non_daily_row_dropped",
                extra={
                    "source": source,
                    "grain": row.get("grain"),
                    "start_date": row.get("start_date"),
                    "end_date": row.get("end_date"),
                },
            )
    return kept


def _has_activity(rows: Iterable[dict[str, Any]]) -> bool:
    for row in rows:
        for key in _ACTIVITY_METRICS:
            value = row.get(key)
            try:
                if value is not None and float(value) > 0:
                    return True
            except (TypeError, ValueError):
                continue
    return False


async def acquire_or_wait(
    rate_limiter: RateLimiter,
    *,
    app_id: str,
    shop_id: str,
    endpoint: str,
    sleep: SleepFn,
    wait: bool,
    deadline: DeadlineLike | None = None,
    stage: str = "analytics",
) -> bool:
    """``_acquire``, optionally backing off until the window resets.

    Returns False when the window stays exhausted (``wait=False``, or the
    backoff allowance is spent). Raises ``PollCycleTimeoutError`` through
    ``deadline.check`` if the cycle budget runs out while waiting.
    """
    waits = 0
    while True:
        if _acquire(rate_limiter, app_id=app_id, shop_id=shop_id, endpoint=endpoint):
            return True
        if not wait or waits >= _MAX_RATE_LIMIT_WAITS:
            logger.info(
                "analytics_range_rate_limited",
                extra={"shop_id": shop_id, "endpoint": endpoint, "waits": waits},
            )
            return False
        if deadline is not None:
            deadline.check(stage=stage)
        try:
            ttl = float(rate_limiter.time_until_reset(app_id, shop_id, endpoint))
        except Exception:
            ttl = 1.0
        waits += 1
        logger.info(
            "rate_limit_backoff",
            extra={"shop_id": shop_id, "endpoint": endpoint, "seconds": max(ttl, 1.0)},
        )
        await sleep(max(ttl, 1.0))


async def _run_bounded(
    items: list[Any],
    worker: Callable[[Any], Awaitable[Any]],
    handle: Callable[[Any], Awaitable[None]],
    *,
    concurrency: int,
) -> None:
    """Run ``worker`` over ``items`` at most ``concurrency`` at a time.

    ``handle`` is awaited for each result in completion order, sequentially, in
    THIS coroutine -- the only place results reach the database. Any exception
    (a budget timeout, a non-vendor error) cancels everything not yet started.
    """
    semaphore = asyncio.Semaphore(concurrency)

    async def guarded(item: Any) -> Any:
        async with semaphore:
            return await worker(item)

    tasks = [asyncio.ensure_future(guarded(item)) for item in items]
    try:
        for next_done in asyncio.as_completed(tasks):
            await handle(await next_done)
    finally:
        pending = [task for task in tasks if not task.done()]
        for task in pending:
            task.cancel()
        if pending:
            await asyncio.gather(*pending, return_exceptions=True)
        # Mark every finished task's exception as retrieved: after the first
        # failure the rest are siblings of an error already propagating, and
        # asyncio would otherwise log each as "never retrieved".
        for task in tasks:
            if task.done() and not task.cancelled():
                task.exception()


_SKIPPED = object()


async def _detail_fan_out(
    listed: list[dict[str, Any]],
    *,
    kind: str,
    path_for: Callable[[str], str],
    call: Callable[[str], Any],
    on_result: Callable[[str, dict[str, Any], Any], Awaitable[None]],
    rate_limiter: RateLimiter,
    app_id: str,
    shop_id: str,
    sleep: SleepFn,
    wait_on_rate_limit: bool,
    deadline: DeadlineLike | None,
    concurrency: int,
    counters: _Counters,
    lookback_probe: bool = False,
) -> bool:
    """Fetch one detail per listed item, bounded, and hand each result back.

    ``lookback_probe`` (A-33, ETL-B17 C1): the first item is asked alone; when TikTok
    refuses it with :data:`LOOKBACK_REFUSAL_CODE` the window is past the endpoint's
    look-back window for every item, so no other item is called -- each gets the same
    refusal -- and the function returns True. One call, not one per product."""
    stopped = False

    async def worker(item: dict[str, Any]) -> tuple[str, dict[str, Any], Any]:
        nonlocal stopped
        item_id = str(item["id"])
        if stopped:
            return item_id, item, _SKIPPED
        if deadline is not None:
            deadline.check(stage="analytics")
        acquired = await acquire_or_wait(
            rate_limiter,
            app_id=app_id,
            shop_id=shop_id,
            endpoint=path_for(item_id),
            sleep=sleep,
            wait=wait_on_rate_limit,
            deadline=deadline,
        )
        if not acquired:
            stopped = True
            counters.rate_limited = True
            return item_id, item, _SKIPPED
        counters.detail_calls += 1
        try:
            # P101 W2 (B-3b): a 429 starts the shop's backoff; a success resets it.
            response = await asyncio.to_thread(
                noted_call, rate_limiter, app_id, shop_id, call, item_id
            )
            return item_id, item, response
        except TikTokAPIError as exc:
            return item_id, item, exc

    async def handle(result: tuple[str, dict[str, Any], Any]) -> None:
        item_id, item, response = result
        if isinstance(response, TikTokAPIError):
            logger.warning(
                f"sync_analytics_{kind}_detail_failed",
                extra={"shop_id": shop_id, f"{kind}_id": item_id, "error": str(response)[:200]},
            )
        else:
            counters.see_latest(response)
        await on_result(item_id, item, response)

    eligible = [item for item in listed if isinstance(item, dict) and item.get("id")]
    if lookback_probe and eligible:
        first = await worker(eligible[0])
        _item_id, _item, response = first
        if is_lookback_refusal(response):
            logger.info(
                f"sync_analytics_{kind}_detail_lookback_ended",
                extra={"shop_id": shop_id, "items": len(eligible)},
            )
            for item in eligible:
                await on_result(str(item["id"]), item, response)
            return True
        await handle(first)
        eligible = eligible[1:]
    await _run_bounded(eligible, worker, handle, concurrency=concurrency)
    return False


async def _list_call(
    fetch: Callable[[], Any],
    *,
    endpoint: str,
    label: str,
    rate_limiter: RateLimiter,
    app_id: str,
    shop_id: str,
    sleep: SleepFn,
    wait_on_rate_limit: bool,
    deadline: DeadlineLike | None,
    counters: _Counters,
) -> tuple[Any, BaseException | None, bool]:
    """One list / shop-level call. Returns (response, vendor_error, refused)."""
    if deadline is not None:
        deadline.check(stage="analytics")
    acquired = await acquire_or_wait(
        rate_limiter,
        app_id=app_id,
        shop_id=shop_id,
        endpoint=endpoint,
        sleep=sleep,
        wait=wait_on_rate_limit,
        deadline=deadline,
    )
    if not acquired:
        counters.rate_limited = True
        return None, None, True
    counters.list_calls += 1
    try:
        response = await asyncio.to_thread(noted_call, rate_limiter, app_id, shop_id, fetch)
    except TikTokAPIError as exc:
        logger.warning(
            f"sync_analytics_{label}_failed",
            extra={"shop_id": shop_id, "error": str(exc)[:200]},
        )
        counters.last_error = exc
        return None, exc, False
    counters.see_latest(response)
    return response, None, False


def _by_id(
    method: Callable[..., Any], id_param: str, start_ge: str, end_lt: str, **fixed: Any
) -> Callable[[str], Any]:
    """A one-argument detail call for one window, bound without a lambda."""

    def call(item_id: str) -> Any:
        return method(
            **{id_param: item_id, "start_date_ge": start_ge, "end_date_lt": end_lt, **fixed}
        )

    return call


#: ETL-B13 (D511): A-33 202509 answers one interval per day only when asked for ``1D``.
PRODUCT_DETAIL_GRANULARITY = "1D"

#: ETL-B17 C1: the code TikTok answers when a date range is older than an analytics
#: endpoint's look-back window (PLATFORM probe 2026-12-19/20: A-33 202509 refuses everything
#: older than about 180 days, rolling, with "... must stay within the lookback window
#: supported by this API version"). For A-33 it means "this read has ended at this date",
#: for every product of the shop; any other per-product error fails that product alone.
LOOKBACK_REFUSAL_CODE = 28001022


#: R2-2: 28001022 is TikTok's generic "Invalid Parameter" code. It is read as A-33's look-back
#: end only for a window starting more than this many days ago (the probed limit is about
#: 180) whose message names the look-back window; any other 28001022 is a product error.
A33_LOOKBACK_MIN_AGE_DAYS = 150


def is_lookback_refusal(error: object) -> bool:
    """TikTok refused the date range as older than the endpoint's look-back window: the code
    AND a message naming the look-back window (``lookback``, any case)."""
    return (
        isinstance(error, TikTokAPIError)
        and error.code == LOOKBACK_REFUSAL_CODE
        and "lookback" in str(getattr(error, "message", "") or "").lower()
    )


def a33_window_is_old(window_start: date, today: date) -> bool:
    """Is the window old enough that a look-back refusal can be A-33's end (R2-2)?"""
    return window_start < today - timedelta(days=A33_LOOKBACK_MIN_AGE_DAYS)


def is_a33_lookback_end(error: object, *, window_start: date, today: date) -> bool:
    """A look-back refusal of an old window: A-33 ended at this date for every product.
    A recent window's 28001022 is never read as the end, whatever its message says."""
    return a33_window_is_old(window_start, today) and is_lookback_refusal(error)


def a33_needed(window_end: date, a33_ended_before: date | None) -> bool:
    """Does a window ending on ``window_end`` still need per-product (A-33) calls?

    ``a33_ended_before`` is the start of the newest window A-33 refused with
    :data:`LOOKBACK_REFUSAL_CODE`; every older window (ending on or before it) is past the
    look-back window too, so it is read from the product list alone."""
    return a33_ended_before is None or window_end > a33_ended_before


@dataclass
class _DatasetWindow:
    """What one dataset did in one window."""

    listed: int = 0
    list_failed: bool = False
    #: The dataset was refused as out of range (history phase only).
    out_of_range: bool = False
    #: The per-product read (A-33) refused this window with its look-back code (C1).
    a33_refused: bool = False


async def _sku_window(
    resource: Any,
    *,
    start_ge: str,
    end_lt: str,
    single_day: bool,
    stamp: int,
    handoff: HandoffFn,
    rate_limiter: RateLimiter,
    app_id: str,
    shop_id: str,
    sleep: SleepFn,
    wait_on_rate_limit: bool,
    deadline: DeadlineLike | None,
    concurrency: int,
    counters: _Counters,
    out_of_range_is_end: bool,
) -> _DatasetWindow:
    """A-32 SKU list for the window -> one A-31 detail per SKU (unchanged by ETL-B13)."""
    result = _DatasetWindow()
    skus, error, refused = await _list_call(
        partial(resource.list_sku_performance_all, start_date_ge=start_ge, end_date_lt=end_lt),
        endpoint=ANALYTICS_SHOP_SKUS_PERFORMANCE_PATH,
        label="sku_list",
        rate_limiter=rate_limiter,
        app_id=app_id,
        shop_id=shop_id,
        sleep=sleep,
        wait_on_rate_limit=wait_on_rate_limit,
        deadline=deadline,
        counters=counters,
    )
    if error is not None and out_of_range_is_end and _is_out_of_range(error):
        result.out_of_range = True
        return result
    if error is not None:
        result.list_failed = True
    if not isinstance(skus, list):
        return result
    result.listed = len(skus)

    async def on_sku(sku_id: str, item: dict[str, Any], response: Any) -> None:
        if isinstance(response, dict):
            rows = _daily_only(
                expand_analytics_sku_detail(response, synced_at=stamp),
                counters,
                source="sku_detail",
            )
            await _handoff_analytics_rows(handoff, shop_id, rows)
            return
        if single_day:
            list_row = expand_analytics_sku_list_item(
                item, start_date=start_ge, end_date=end_lt, synced_at=stamp
            )
            if list_row is not None:
                await _handoff_analytics_rows(handoff, shop_id, [list_row])

    await _detail_fan_out(
        skus,
        kind="sku",
        path_for=analytics_shop_sku_performance_path,
        call=_by_id(resource.get_sku_performance, "sku_id", start_ge, end_lt),
        on_result=on_sku,
        rate_limiter=rate_limiter,
        app_id=app_id,
        shop_id=shop_id,
        sleep=sleep,
        wait_on_rate_limit=wait_on_rate_limit,
        deadline=deadline,
        concurrency=concurrency,
        counters=counters,
    )
    return result


async def _product_window(
    resource: Any,
    *,
    window_start: date,
    window_end: date,
    stamp: int,
    handoff: HandoffFn,
    rate_limiter: RateLimiter,
    app_id: str,
    shop_id: str,
    sleep: SleepFn,
    wait_on_rate_limit: bool,
    deadline: DeadlineLike | None,
    concurrency: int,
    counters: _Counters,
    out_of_range_is_end: bool,
    a33_ended_before: date | None = None,
    today: date | None = None,
) -> _DatasetWindow:
    """ETL-B13: product traffic for every day of the window.

    The A-34 list has no per-day granularity, so it is read ONE CALL PER DAY; each day's list
    row (impressions, clicks, channel blocks) belongs to that day only. Then one A-33 detail
    call per listed product for the whole window with ``granularity=1D`` gives the daily
    intervals; each day's list row is merged into that day's detail row (detail values win, the
    list fills what is missing). A product whose detail call fails keeps its list rows.

    History phase (``out_of_range_is_end``): a day TikTok refuses as out of range is skipped,
    not a failure, and the window counts as refused for products (the walk then narrows its
    window to the exact limit, as for the window-level reads).

    A-33 look-back (ETL-B17 C1): a window past ``a33_ended_before`` makes no A-33 call; a
    window A-33 refuses with :data:`LOOKBACK_REFUSAL_CODE` costs one call (the probe) and
    sets ``a33_refused``. Either way the day's list rows are handed off and the window is
    complete.
    """
    result = _DatasetWindow()
    days = [day for day, _ in iter_windows(window_start, window_end, 1)]
    lists: dict[str, dict[str, dict[str, Any]]] = {}
    listed: dict[str, dict[str, Any]] = {}
    answered: list[date] = []
    refused_days = 0
    for day in days:
        start_ge, end_lt = _window_strings(day, day + timedelta(days=1))
        products, error, refused = await _list_call(
            partial(
                resource.list_product_performance_all,
                start_date_ge=start_ge,
                end_date_lt=end_lt,
            ),
            endpoint=ANALYTICS_SHOP_PRODUCTS_PERFORMANCE_PATH,
            label="product_list",
            rate_limiter=rate_limiter,
            app_id=app_id,
            shop_id=shop_id,
            sleep=sleep,
            wait_on_rate_limit=wait_on_rate_limit,
            deadline=deadline,
            counters=counters,
        )
        if error is not None and out_of_range_is_end and _is_out_of_range(error):
            refused_days += 1
            continue
        if refused:
            # Rate-limited: the window is incomplete (``counters.rate_limited``) and is read
            # again; no detail call is spent on a partial list.
            return result
        if error is not None:
            result.list_failed = True
            continue
        answered.append(day)
        for item in products if isinstance(products, list) else []:
            if not isinstance(item, dict) or not item.get("id"):
                continue
            product_id = str(item["id"])
            listed.setdefault(product_id, item)
            row = expand_analytics_product_list_item(
                item, start_date=start_ge, end_date=end_lt, synced_at=stamp
            )
            if row is not None:
                lists.setdefault(product_id, {})[start_ge] = row
    result.out_of_range = refused_days > 0
    result.listed = len(listed)
    if not listed:
        return result

    # The detail window starts at the first day TikTok answered for the list.
    range_ge, range_lt = _window_strings(min(answered), window_end)

    async def on_product(product_id: str, item: dict[str, Any], response: Any) -> None:
        day_rows = lists.get(product_id, {})
        if not isinstance(response, dict):
            rows = [day_rows[key] for key in sorted(day_rows)]
        else:
            rows = _daily_only(
                expand_analytics_product_detail(response, synced_at=stamp, product_id=product_id),
                counters,
                source="product_detail",
            )
            covered = {str(row.get("start_date"))[:10] for row in rows}
            for key in sorted(day_rows):
                if key in covered:
                    # One handoff per product per window: the detail rows with the day's
                    # list row merged in -- never both under the same ``synced_at``, which
                    # the upsert's newer-only rule would collapse.
                    rows = _merge_product_list_row(rows, day_rows[key])
                else:
                    rows.append(day_rows[key])
        if rows:
            await _handoff_analytics_rows(handoff, shop_id, rows)

    if not a33_needed(window_end, a33_ended_before):
        for product_id in listed:
            await on_product(product_id, listed[product_id], None)
        return result
    result.a33_refused = await _detail_fan_out(
        list(listed.values()),
        kind="product",
        path_for=analytics_shop_product_performance_path,
        call=_by_id(
            resource.get_product_performance,
            "product_id",
            range_ge,
            range_lt,
            granularity=PRODUCT_DETAIL_GRANULARITY,
        ),
        on_result=on_product,
        rate_limiter=rate_limiter,
        app_id=app_id,
        shop_id=shop_id,
        sleep=sleep,
        wait_on_rate_limit=wait_on_rate_limit,
        deadline=deadline,
        concurrency=concurrency,
        counters=counters,
        lookback_probe=out_of_range_is_end
        and a33_window_is_old(window_start, today or utc_today()),
    )
    return result


def _window_strings(start: date, end_exclusive: date) -> tuple[str, str]:
    return start.isoformat(), end_exclusive.isoformat()


def iter_windows(start: date, end_exclusive: date, span_days: int) -> list[tuple[date, date]]:
    """Split ``[start, end_exclusive)`` into windows no longer than ``span_days``."""
    windows: list[tuple[date, date]] = []
    cursor = start
    while cursor < end_exclusive:
        window_end = min(cursor + timedelta(days=span_days), end_exclusive)
        windows.append((cursor, window_end))
        cursor = window_end
    return windows


async def sync_analytics_range(
    *,
    resource: Any,
    rate_limiter: RateLimiter,
    handoff_fn: HandoffFn,
    app_id: str,
    shop_id: str,
    start: date,
    end_exclusive: date,
    sleep: SleepFn = asyncio.sleep,
    deadline: DeadlineLike | None = None,
    concurrency: int | None = None,
    wait_on_rate_limit: bool = True,
    include_per_day_extras: bool = False,
    out_of_range_is_end: bool = False,
    synced_at: int | None = None,
    raise_on_dropped: bool = True,
    skip_datasets: frozenset[str] = frozenset(),
    a33_ended_before: date | None = None,
    today: date | None = None,
) -> AnalyticsRangeResult:
    """Fetch SKU, product and shop analytics for ``[start, end_exclusive)``.

    ``include_per_day_extras`` adds the per-day endpoints (A-28 LIVE sessions
    and A-37 per-hour) for every day in the range -- the daily cadence wants
    them, the fast and history phases do not.

    ``out_of_range_is_end`` (history phase): a non-transient, non-auth vendor
    error on a list / shop-level call means "TikTok will not serve this far
    back" for THAT dataset (``refused_datasets``, ETL-B17); the range is
    ``out_of_range`` only when every dataset still walked refused it.
    ``skip_datasets`` (``sku`` / ``product`` / ``shop``): datasets whose walk
    already ended at TikTok's limit; they are not called.
    ``a33_ended_before`` (ETL-B17 C1): the per-product read already ended at TikTok's
    look-back window; windows past it read products from the list alone
    (:func:`a33_needed`). A window A-33 refuses moves it (``result.a33_ended_before``).
    """
    pool = concurrency or detail_concurrency()
    stamp = synced_at if synced_at is not None else int(time.time())
    counters = _Counters()
    listed_products = 0
    listed_skus = 0
    shop_activity = False
    list_failed = False
    out_of_range = False
    refused_datasets: set[str] = set()
    a33_floor = a33_ended_before

    with _StepRun("analytics", shop_id, backfill=False, handoff_fn=handoff_fn) as step:
        handoff = step.handoff

        for window_start, window_end in iter_windows(start, end_exclusive, max_range_days()):
            start_ge, end_lt = _window_strings(window_start, window_end)
            single_day = (window_end - window_start).days == 1

            # ETL-B17: out of range is decided PER DATASET; the window is out of range only
            # when every dataset still walked (not in ``skip_datasets``) refused it.
            window_refused: set[str] = set()

            # -- A-32 SKU list -> A-31 SKU detail ---------------------------------
            if "sku" not in skip_datasets:
                sku = await _sku_window(
                    resource,
                    start_ge=start_ge,
                    end_lt=end_lt,
                    single_day=single_day,
                    stamp=stamp,
                    handoff=handoff,
                    rate_limiter=rate_limiter,
                    app_id=app_id,
                    shop_id=shop_id,
                    sleep=sleep,
                    wait_on_rate_limit=wait_on_rate_limit,
                    deadline=deadline,
                    concurrency=pool,
                    counters=counters,
                    out_of_range_is_end=out_of_range_is_end,
                )
                listed_skus += sku.listed
                list_failed = list_failed or sku.list_failed
                if sku.out_of_range:
                    window_refused.add("sku")

            # -- A-34 product list (one call per day) -> A-33 product detail (1D) --
            if "product" not in skip_datasets:
                products_window = await _product_window(
                    resource,
                    window_start=window_start,
                    window_end=window_end,
                    stamp=stamp,
                    handoff=handoff,
                    rate_limiter=rate_limiter,
                    app_id=app_id,
                    shop_id=shop_id,
                    sleep=sleep,
                    wait_on_rate_limit=wait_on_rate_limit,
                    deadline=deadline,
                    concurrency=pool,
                    counters=counters,
                    out_of_range_is_end=out_of_range_is_end,
                    a33_ended_before=a33_floor,
                    today=today,
                )
                if products_window.a33_refused:
                    a33_floor = window_start if a33_floor is None else max(a33_floor, window_start)
                listed_products += products_window.listed
                list_failed = list_failed or products_window.list_failed
                if products_window.out_of_range:
                    window_refused.add("product")

            # -- A-36 shop performance -------------------------------------------
            if "shop" not in skip_datasets:
                counters.last_error = None
                shop_rows = await _shop_performance_rows(
                    resource,
                    window_start=window_start,
                    window_end=window_end,
                    stamp=stamp,
                    rate_limiter=rate_limiter,
                    app_id=app_id,
                    shop_id=shop_id,
                    sleep=sleep,
                    wait_on_rate_limit=wait_on_rate_limit,
                    deadline=deadline,
                    counters=counters,
                )
                if shop_rows is None:
                    shop_error = counters.last_error
                    if (
                        out_of_range_is_end
                        and shop_error is not None
                        and _is_out_of_range(shop_error)
                    ):
                        window_refused.add("shop")
                    else:
                        list_failed = True
                else:
                    shop_activity = shop_activity or _has_activity(shop_rows)
                    await _handoff_analytics_rows(handoff, shop_id, shop_rows)

            refused_datasets.update(window_refused)
            if window_refused >= HISTORY_DATASETS - skip_datasets:
                # TikTok refused every dataset for this window: the walk's end.
                out_of_range = True
                break

            # -- per-day extras (daily cadence only) -----------------------------
            if include_per_day_extras:
                await _per_day_extras(
                    resource,
                    window_start=window_start,
                    window_end=window_end,
                    stamp=stamp,
                    handoff=handoff,
                    rate_limiter=rate_limiter,
                    app_id=app_id,
                    shop_id=shop_id,
                    sleep=sleep,
                    deadline=deadline,
                    counters=counters,
                )

        step.fetched = step.handoff.offered
        outcome = step.report() if raise_on_dropped else step._report()

    result = AnalyticsRangeResult(
        outcome=outcome,
        start=start,
        end_exclusive=end_exclusive,
        latest_available_date=counters.latest,
        detail_calls=counters.detail_calls,
        list_calls=counters.list_calls,
        listed_products=listed_products,
        listed_skus=listed_skus,
        shop_activity=shop_activity,
        rate_limited=counters.rate_limited,
        list_failed=list_failed,
        out_of_range=out_of_range,
        refused_datasets=frozenset(refused_datasets),
        a33_ended_before=a33_floor,
        non_daily_rows_dropped=counters.non_daily,
        days_with_rows=counters.days,
    )
    logger.info(
        "analytics_range_synced",
        extra={
            "shop_id": shop_id,
            "start_date_ge": start.isoformat(),
            "end_date_lt": end_exclusive.isoformat(),
            "detail_calls": result.detail_calls,
            "list_calls": result.list_calls,
            "listed_products": listed_products,
            "listed_skus": listed_skus,
            "days_with_rows": len(result.days_with_rows),
            "rate_limited": result.rate_limited,
            "out_of_range": out_of_range,
            "refused_datasets": sorted(refused_datasets),
            "a33_ended_before": a33_floor.isoformat() if a33_floor else None,
            "non_daily_rows_dropped": result.non_daily_rows_dropped,
            "persisted": outcome.persisted,
        },
    )
    return result


#: Vendor codes the client itself treats as transient (`client.py`
#: `_RETRYABLE_APP_CODES`). Restated rather than deep-imported: a transient
#: error must never be read as "TikTok has no data this far back".
_TRANSIENT_CODES = frozenset({100005, 100006, 36009003})


def _is_out_of_range(error: BaseException) -> bool:
    """A non-transient, non-auth vendor refusal: TikTok will not serve this far back.

    Auth and permission failures are real failures, and rate-limit / system
    errors are transient -- none of them may end the history walk.
    """
    if not isinstance(error, TikTokAPIError):
        return False
    if isinstance(
        error, (RateLimitError, TikTokSystemError, AuthenticationError, PermissionDeniedError)
    ):
        return False
    return error.code not in _TRANSIENT_CODES


#: Public name for the other history walks (orders, ETL-B17) that share the same stop rule.
is_out_of_range = _is_out_of_range


async def _shop_performance_rows(
    resource: Any,
    *,
    window_start: date,
    window_end: date,
    stamp: int,
    rate_limiter: RateLimiter,
    app_id: str,
    shop_id: str,
    sleep: SleepFn,
    wait_on_rate_limit: bool,
    deadline: DeadlineLike | None,
    counters: _Counters,
) -> list[dict[str, Any]] | None:
    """A-36 over the window as daily rows, or ``None`` if a call failed.

    If the range answer is not daily (one aggregate interval), the window is
    re-fetched one day at a time.
    """
    start_ge, end_lt = _window_strings(window_start, window_end)
    response, error, refused = await _list_call(
        lambda: resource.get_shop_performance(start_date_ge=start_ge, end_date_lt=end_lt),
        endpoint=ANALYTICS_SHOP_PERFORMANCE_PATH,
        label="shop_performance",
        rate_limiter=rate_limiter,
        app_id=app_id,
        shop_id=shop_id,
        sleep=sleep,
        wait_on_rate_limit=wait_on_rate_limit,
        deadline=deadline,
        counters=counters,
    )
    if error is not None or refused:
        return None
    if not isinstance(response, dict):
        return []
    rows = expand_analytics_shop_performance(response, synced_at=stamp)
    if all(_is_daily(row) for row in rows):
        return _daily_only(rows, counters, source="shop_performance")
    if (window_end - window_start).days <= 1:
        return _daily_only(rows, counters, source="shop_performance")

    logger.warning(
        "analytics_range_shop_performance_not_daily",
        extra={"shop_id": shop_id, "start_date_ge": start_ge, "end_date_lt": end_lt},
    )
    daily: list[dict[str, Any]] = []
    for day_start, day_end in iter_windows(window_start, window_end, 1):
        day_rows = await _shop_performance_rows(
            resource,
            window_start=day_start,
            window_end=day_end,
            stamp=stamp,
            rate_limiter=rate_limiter,
            app_id=app_id,
            shop_id=shop_id,
            sleep=sleep,
            wait_on_rate_limit=wait_on_rate_limit,
            deadline=deadline,
            counters=counters,
        )
        if day_rows is None:
            return None
        daily.extend(day_rows)
    return daily


async def _per_day_extras(
    resource: Any,
    *,
    window_start: date,
    window_end: date,
    stamp: int,
    handoff: HandoffFn,
    rate_limiter: RateLimiter,
    app_id: str,
    shop_id: str,
    sleep: SleepFn,
    deadline: DeadlineLike | None,
    counters: _Counters,
) -> None:
    """A-28 LIVE sessions and A-37 per-hour, one call each per day.

    Both are labelled with the day they were requested for, so they are
    fetched per day rather than per range. Failures are logged and do not make
    the range incomplete: neither feeds the daily cursor.
    """
    for day_start, day_end in iter_windows(window_start, window_end, 1):
        start_ge, end_lt = _window_strings(day_start, day_end)
        sessions, _, _ = await _list_call(
            partial(resource.list_live_performance_all, start_date_ge=start_ge, end_date_lt=end_lt),
            endpoint=ANALYTICS_LIVE_PERFORMANCE_LIST_PATH,
            label="live_list",
            rate_limiter=rate_limiter,
            app_id=app_id,
            shop_id=shop_id,
            sleep=sleep,
            wait_on_rate_limit=False,
            deadline=deadline,
            counters=_Counters(),
        )
        if isinstance(sessions, list):
            live_rows = [
                row
                for row in (
                    expand_analytics_live_session(
                        session, start_date=start_ge, end_date=end_lt, synced_at=stamp
                    )
                    for session in sessions
                    if isinstance(session, dict)
                )
                if row is not None
            ]
            await _handoff_analytics_rows(handoff, shop_id, live_rows)

        per_hour, _, _ = await _list_call(
            partial(resource.get_shop_performance_per_hour, date=start_ge),
            endpoint=analytics_shop_performance_per_hour_path(start_ge),
            label="shop_performance_per_hour",
            rate_limiter=rate_limiter,
            app_id=app_id,
            shop_id=shop_id,
            sleep=sleep,
            wait_on_rate_limit=False,
            deadline=deadline,
            counters=_Counters(),
        )
        if isinstance(per_hour, dict):
            await _handoff_analytics_rows(
                handoff,
                shop_id,
                expand_analytics_shop_performance_per_hour(
                    per_hour, date=start_ge, synced_at=stamp
                ),
            )


async def probe_latest_available_date(
    resource: Any,
    *,
    rate_limiter: RateLimiter,
    app_id: str,
    shop_id: str,
    today: date,
    sleep: SleepFn = asyncio.sleep,
    deadline: DeadlineLike | None = None,
) -> date | None:
    """Ask TikTok which day its analytics are complete through.

    One A-36 call for ``[today - 1, today)`` -- the exact request the old
    every-15-minutes poll made, so it is known to be accepted -- read only for
    ``latest_available_date``. No detail call. ``None`` when the field is
    absent or the call fails; callers fall back to ``today - 1``.
    """
    counters = _Counters()
    start_ge, end_lt = _window_strings(today - timedelta(days=1), today)
    await _list_call(
        lambda: resource.get_shop_performance(start_date_ge=start_ge, end_date_lt=end_lt),
        endpoint=ANALYTICS_SHOP_PERFORMANCE_PATH,
        label="latest_available_probe",
        rate_limiter=rate_limiter,
        app_id=app_id,
        shop_id=shop_id,
        sleep=sleep,
        wait_on_rate_limit=True,
        deadline=deadline,
        counters=counters,
    )
    return counters.latest


def utc_today(now: datetime | None = None) -> date:
    current = now or datetime.now(UTC)
    if current.tzinfo is None:
        current = current.replace(tzinfo=UTC)
    return current.astimezone(UTC).date()


# -- W3: the one 90-day re-read of the A-34 channel blocks ------------------------------

#: W3 (owner W3-Q4 = D): how far back the A-34 channel blocks are re-read once per shop when
#: the shop has no history floor yet. ETL-B17 (§11c, A7): once the history walk has stored
#: days, the re-read goes back to the walk's earliest day (``history_floor``), not 90 days.
BLOCKS_REREAD_DAYS = 90
#: ``tiktok_sync_state`` cursor (endpoint ``shop_product_blocks_reread``): the ordinal of the
#: oldest day re-read so far. Absent = never started; at or before ``today - 90`` = done.
BLOCKS_REREAD_STATE_KEY = "shop_product_blocks_reread_through"
#: ETL-B17 C1 / Q192: ``tiktok_sync_state`` key (endpoint ``shop_product_detail_lookback``)
#: holding the ordinal of :func:`a33_needed`'s ``a33_ended_before``: the start of the newest
#: window A-33 refused with its look-back code. Stored so a later run makes no refused call.
A33_LOOKBACK_STATE_KEY = "shop_product_detail_lookback_ended_before"


def load_a33_end(sync_state: dict[str, Any]) -> date | None:
    """The stored A-33 end (:data:`A33_LOOKBACK_STATE_KEY`), ``None`` when none is stored."""
    value = sync_state.get(A33_LOOKBACK_STATE_KEY)
    return date.fromordinal(int(value)) if value else None


def store_a33_end(sync_state: dict[str, Any], ended_before: date | None) -> bool:
    """Record a newer A-33 end in ``sync_state`` (the caller saves it); never moves it back.
    True when the stored value changed."""
    if ended_before is None:
        return False
    current = load_a33_end(sync_state)
    if current is not None and current >= ended_before:
        return False
    sync_state[A33_LOOKBACK_STATE_KEY] = ended_before.toordinal()
    return True


def blocks_reread_floor(today: date, history_floor: date | None) -> date:
    """The oldest day the channel-block re-read covers: the history walk's earliest stored
    day (ETL-B17 A7: tied to the history floor, no fixed cap), or ``today - 90`` before the
    walk has stored anything. When the walk later reaches further back, the floor moves with
    it and the re-read resumes from its cursor."""
    if history_floor is None:
        return today - timedelta(days=BLOCKS_REREAD_DAYS)
    return history_floor


@dataclass
class BlocksReread:
    """One window of the re-read: the days whose product rows were handed off."""

    start: date
    end_exclusive: date
    days: list[date]
    complete: bool
    list_calls: int = 0
    detail_calls: int = 0
    rows: int = 0
    #: ETL-B17 C1: where A-33's look-back window ended (pass it to the next window).
    a33_ended_before: date | None = None


async def reread_product_blocks(
    *,
    resource: Any,
    rate_limiter: RateLimiter,
    handoff_fn: HandoffFn,
    app_id: str,
    shop_id: str,
    sync_state: dict[str, Any],
    today: date,
    sleep: SleepFn = asyncio.sleep,
    deadline: DeadlineLike | None = None,
    concurrency: int | None = None,
    window_days: int | None = None,
    synced_at: int | None = None,
    history_floor: date | None = None,
    a33_ended_before: date | None = None,
) -> BlocksReread | None:
    """Re-read one window (newest first) of the shop's days back to :func:`blocks_reread_floor`
    so every stored product-day carries the A-34 channel blocks; ``None`` once the walk is done.

    The days before W3 hold the A-34 list row's totals only (multi-day windows never kept the
    list row at all). Per window: one A-34 list call per day (the blocks are per day) and one
    A-33 detail call per product for the window; each day's list row is merged into that day's
    detail row (the interval upsert also merges breakdown keys, so neither wipes the other). A
    product whose detail call fails is handed off not at all and the window is incomplete: the
    cursor in ``sync_state`` moves only when every call answered.

    ETL-B17 C1: past A-33's look-back window (TikTok answers :data:`LOOKBACK_REFUSAL_CODE`,
    about 180 days, rolling) the window is read from the list alone and is COMPLETE: one
    probe call finds the end (``BlocksReread.a33_ended_before``), and windows past
    ``a33_ended_before`` make no A-33 call at all."""
    floor = blocks_reread_floor(today, history_floor)
    marker = sync_state.get(BLOCKS_REREAD_STATE_KEY)
    end = date.fromordinal(int(marker)) if marker else today
    if end <= floor:
        return None
    start = max(end - timedelta(days=window_days or max_range_days()), floor)
    stamp = synced_at if synced_at is not None else int(time.time())
    counters = _Counters()
    pool = concurrency or detail_concurrency()
    days = [day for day, _ in iter_windows(start, end, 1)]
    lists: dict[str, dict[str, dict[str, Any]]] = {}
    listed: dict[str, dict[str, Any]] = {}
    failed = False
    handed = 0

    with _StepRun("analytics_blocks", shop_id, backfill=True, handoff_fn=handoff_fn) as step:
        handoff = step.handoff
        for day in days:
            start_ge, end_lt = _window_strings(day, day + timedelta(days=1))
            products, error, refused = await _list_call(
                partial(
                    resource.list_product_performance_all,
                    start_date_ge=start_ge,
                    end_date_lt=end_lt,
                ),
                endpoint=ANALYTICS_SHOP_PRODUCTS_PERFORMANCE_PATH,
                label="product_list_blocks",
                rate_limiter=rate_limiter,
                app_id=app_id,
                shop_id=shop_id,
                sleep=sleep,
                wait_on_rate_limit=True,
                deadline=deadline,
                counters=counters,
            )
            if error is not None or refused or not isinstance(products, list):
                failed = True
                break
            for item in products:
                if not isinstance(item, dict):
                    continue
                row = expand_analytics_product_list_item(
                    item, start_date=start_ge, end_date=end_lt, synced_at=stamp
                )
                if row is None:
                    continue
                pid = str(row["product_id"])
                lists.setdefault(pid, {})[start_ge] = row
                listed.setdefault(pid, {**item, "id": pid})

        detail_failed = False
        a33_refused = False
        # R2-2: only an old window may read a look-back refusal as A-33's end.
        old_window = a33_window_is_old(start, today)
        if not failed and listed:
            range_ge, range_lt = _window_strings(start, end)

            async def on_product(product_id: str, item: dict[str, Any], response: Any) -> None:
                nonlocal detail_failed, handed
                if response is None or (old_window and is_lookback_refusal(response)):
                    # Past A-33's look-back window: the day's list rows are all there is.
                    rows = [row for _key, row in sorted(lists.get(product_id, {}).items())]
                    handed += len(rows)
                    await _handoff_analytics_rows(handoff, shop_id, rows)
                    return
                if not isinstance(response, dict):
                    detail_failed = True
                    return
                rows = _daily_only(
                    expand_analytics_product_detail(
                        response, synced_at=stamp, product_id=product_id
                    ),
                    counters,
                    source="product_detail_blocks",
                )
                covered = {str(r.get("start_date"))[:10] for r in rows}
                for day_key, list_row in sorted(lists.get(product_id, {}).items()):
                    if day_key in covered:
                        rows = _merge_product_list_row(rows, list_row)
                    else:
                        rows.append(list_row)  # the upsert merges its breakdown keys
                handed += len(rows)
                await _handoff_analytics_rows(handoff, shop_id, rows)

            if not a33_needed(end, a33_ended_before):
                for product_id in listed:
                    await on_product(product_id, listed[product_id], None)
            else:
                a33_refused = await _detail_fan_out(
                    list(listed.values()),
                    kind="product",
                    path_for=analytics_shop_product_performance_path,
                    call=_by_id(
                        resource.get_product_performance,
                        "product_id",
                        range_ge,
                        range_lt,
                        granularity=PRODUCT_DETAIL_GRANULARITY,
                    ),
                    on_result=on_product,
                    rate_limiter=rate_limiter,
                    app_id=app_id,
                    shop_id=shop_id,
                    sleep=sleep,
                    wait_on_rate_limit=True,
                    deadline=deadline,
                    concurrency=pool,
                    counters=counters,
                    lookback_probe=old_window,
                )
        step.fetched = step.handoff.offered
        step._report()

    complete = not (failed or detail_failed or counters.rate_limited)
    if complete:
        sync_state[BLOCKS_REREAD_STATE_KEY] = start.toordinal()
    logger.info(
        "analytics_blocks_reread",
        extra={
            "shop_id": shop_id,
            "start_date_ge": start.isoformat(),
            "end_date_lt": end.isoformat(),
            "list_calls": counters.list_calls,
            "detail_calls": counters.detail_calls,
            "rows": handed,
            "complete": complete,
            "a33_refused": a33_refused,
        },
    )
    return BlocksReread(
        start=start,
        end_exclusive=end,
        days=days,
        complete=complete,
        list_calls=counters.list_calls,
        detail_calls=counters.detail_calls,
        rows=handed,
        a33_ended_before=start if a33_refused else a33_ended_before,
    )


__all__ = [
    "BLOCKS_REREAD_DAYS",
    "A33_LOOKBACK_STATE_KEY",
    "load_a33_end",
    "store_a33_end",
    "BLOCKS_REREAD_STATE_KEY",
    "AnalyticsRangeResult",
    "BlocksReread",
    "HISTORY_DATASETS",
    "A33_LOOKBACK_MIN_AGE_DAYS",
    "LOOKBACK_REFUSAL_CODE",
    "a33_window_is_old",
    "is_a33_lookback_end",
    "PRODUCT_DETAIL_GRANULARITY",
    "a33_needed",
    "is_lookback_refusal",
    "blocks_reread_floor",
    "reread_product_blocks",
    "DETAIL_CONCURRENCY_ENV",
    "MAX_RANGE_DAYS_ENV",
    "acquire_or_wait",
    "detail_concurrency",
    "is_out_of_range",
    "iter_windows",
    "max_range_days",
    "parse_vendor_date",
    "probe_latest_available_date",
    "sync_analytics_range",
    "utc_today",
]
