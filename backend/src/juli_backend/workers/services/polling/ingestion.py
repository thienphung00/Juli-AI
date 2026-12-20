"""Per-shop ingestion: bootstrap fast phase, history phase, scheduled cycle (fast track P1-B).

SPEC §3.1–3.3 and §3.7. Three entrypoints, one per Celery task in
``workers/tasks/shop_ingestion.py``:

``run_bootstrap_fast_phase``
    Right after a shop connects (high-priority queue). Commerce cold start
    (the same four search steps as every cycle -- with no watermark they run
    under the 400-page backfill budget) plus the last ``SHOP_BOOTSTRAP_FAST_DAYS``
    (30) days of analytics as ONE date-range pass, then the existing scoring +
    card persistence for that shop, with no second poll. Its only job is the
    first card.

``run_history_chunks``
    Low-priority queue, after the fast phase. Walks analytics backwards in
    ``SHOP_HISTORY_CHUNK_DAYS`` chunks from the earliest date already stored,
    with NO look-back cap (ETL-B17, D500: full history), until TikTok refuses
    the range as out of bounds for every dataset, or returns no data for
    ``HISTORY_EMPTY_DAYS_TO_STOP`` (60) days in a row. Product traffic is read
    one day at a time inside each chunk (ETL-B13), and each chunk also reads the
    orders created in it, older than the connect read (ETL-B17). The earliest
    date reached is persisted after every chunk, so a
    re-run resumes where the last one stopped and never refetches a completed
    chunk. A chunk whose calls were rate-limited is not recorded and is retried.
    P17: right after connect the chain stops at ``SHOP_HISTORY_CONNECT_DAYS``
    (60) days (``stop_at_days``); the nightly ``shop-history-extend`` beat then
    reads a few small chunks a night (``nightly``) until the walk ends.

``run_shop_cycle``
    The scheduled cycle, once per shop per fan-out (every 15 minutes, kept for
    bootstrap pickup and the daily analytics probe). Commerce steps (orders,
    inventory, returns, products, order costs) at most once per
    ``SHOP_COMMERCE_INTERVAL_MINUTES`` (60, D27.3) per shop, exactly as before
    otherwise (watermarks, page caps, verdicts); a cycle inside the interval
    skips them (``commerce_skip_reason = "interval"``).
    Analytics at most once a day: from the last fully-fetched day + 1 up to
    TikTok's ``latest_available_date``, read from a single A-36 probe; when
    nothing is new the cycle makes zero analytics detail calls. A day pass that
    fetched new days re-runs scoring (D11). After the commerce steps, a bounded
    number of orders' cost data (price detail, finance transactions; P14-C) is
    read by ``services.order_costs.sync_order_costs``, which never fails the cycle.

TENANT SCOPE. Every entrypoint resolves the shop's own credential with
``resolve_read_credential_for_shop``, refuses it unless it is read-capable and
owned by that shop (``_assert_pollable_read_credential``), and only then enters
``with_sticky_shop_scope(shop_id)`` for the whole unit of work -- the #1967
order (resolve -> assert -> scope). The scope is sticky because the ETL handoff,
the scoring step and this module's own state writes all commit mid-cycle.

LATENCY (SPEC §3.7, AC-1.10). Each transition is written to
``shop_ingestion_state`` (first occurrence only) and emitted as a structured
log event carrying ``seconds_since_connect``:

    shop_connect_committed      (logged by the OAuth callback)
    shop_bootstrap_enqueued     (logged by the dispatcher; stamped here)
    shop_bootstrap_fast_started
    shop_bootstrap_fast_done
    shop_first_card_persisted
    shop_history_started
    shop_history_chunk_done
    shop_history_done
    shop_bootstrap_failed
"""

from __future__ import annotations

import asyncio
import functools
import logging
import os
import uuid
from collections.abc import Awaitable, Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from juli_backend.core.privacy import error_label
from juli_backend.database.tenant_context import with_shop_scope, with_sticky_shop_scope
from juli_backend.integrations.tiktok import (
    READ_CAPABILITIES,
    ProductionReadClientFactory,
    ProductionReadResources,
    RateLimiter,
    TikTokAPIError,
    TikTokCapability,
)
from juli_backend.models.ingestion import (
    BOOTSTRAP_FAILED,
    BOOTSTRAP_FAST_DONE,
    BOOTSTRAP_FAST_RUNNING,
    BOOTSTRAP_HISTORY_DONE,
    BOOTSTRAP_HISTORY_RUNNING,
    ShopIngestionState,
)
from juli_backend.models.models import (
    AnalyticsPerformanceInterval,
    Shop,
    TikTokCredential,
    User,
)
from juli_backend.repositories import ShopIngestionStateRepo, TikTokSyncStateRepo, utc_now_naive
from juli_backend.services.ingest import (
    CanonicalApplyResult,
    RefetchQueue,
    TikTokCanonicalSync,
    connect_read_start,
    history_order_window,
    record_touched_days,
)
from juli_backend.services.ingest_dispatch import HandoffFn
from juli_backend.services.onboarding import history_days_available
from juli_backend.services.order_costs import OrderCostsResult, sync_order_costs
from juli_backend.services.tiktok import (
    backfill_shop_cipher,
    backfill_tiktok_numeric_shop_id,
    list_authorized_shops,
)
from juli_backend.workers.services.polling.analytics_range import (
    BLOCKS_REREAD_STATE_KEY,
    HISTORY_DATASETS,
    AnalyticsRangeResult,
    is_out_of_range,
    load_a33_end,
    probe_latest_available_date,
    reread_product_blocks,
    store_a33_end,
    sync_analytics_range,
    utc_today,
)
from juli_backend.workers.services.polling.orchestrate import (
    _CLIENT_SHOP_A_POLL_STEPS,
    ClientShopAPollConfig,
    CreateResourcesFn,
    DriftTarget,
    ResolveCredentialFn,
    SleepFn,
    _assert_cycle_succeeded,
    _assert_pollable_read_credential,
    _CycleDeadline,
    _default_resolve_credential,
    _factory_config,
    _record_cycle,
    _run_poll_step,
    _synced_product_ids_fn,
    _within_cycle_budget,
    canonical_sync_for,
    finish_canonical,
)
from juli_backend.workers.services.polling.sync import (
    PollStepDroppedRowsError,
    SyncOutcome,
    sync_orders,
)

logger = logging.getLogger(__name__)

# -- configuration ----------------------------------------------------------

FAST_DAYS_ENV = "SHOP_BOOTSTRAP_FAST_DAYS"
HISTORY_CHUNK_DAYS_ENV = "SHOP_HISTORY_CHUNK_DAYS"
HISTORY_CHUNKS_PER_TASK_ENV = "SHOP_HISTORY_CHUNKS_PER_TASK"
BOOTSTRAP_BUDGET_SECONDS_ENV = "SHOP_BOOTSTRAP_BUDGET_SECONDS"
HISTORY_BUDGET_SECONDS_ENV = "SHOP_HISTORY_BUDGET_SECONDS"


def _env_int(name: str, default: int, *, minimum: int = 1) -> int:
    try:
        value = int(os.getenv(name, str(default)))
    except ValueError:
        value = default
    return max(minimum, value)


def _env_float(name: str, default: float) -> float:
    try:
        value = float(os.getenv(name, str(default)))
    except ValueError:
        value = default
    return max(1.0, value)


COMMERCE_INTERVAL_ENV = "SHOP_COMMERCE_INTERVAL_MINUTES"


def commerce_interval() -> timedelta:
    """D27.3: commerce steps run at most once per this interval per shop (60 min)."""
    return timedelta(minutes=_env_int(COMMERCE_INTERVAL_ENV, 60))


def _naive_utc(now: datetime | None) -> datetime:
    current = now or datetime.now(UTC)
    if current.tzinfo is not None:
        current = current.astimezone(UTC).replace(tzinfo=None)
    return current


FORCED_COMMERCE_MIN_INTERVAL_ENV = "SHOP_FORCED_COMMERCE_MIN_INTERVAL_MINUTES"
#: B15: a user-initiated sync ("Đồng bộ ngay") may run the commerce steps inside the
#: 60 min interval, but not more than once per this many minutes per shop.
DEFAULT_FORCED_COMMERCE_MIN_INTERVAL_MINUTES = 3


def forced_commerce_min_interval() -> timedelta:
    """B15: the floor between two commerce runs when the later one is user-forced."""
    return timedelta(
        minutes=_env_int(
            FORCED_COMMERCE_MIN_INTERVAL_ENV, DEFAULT_FORCED_COMMERCE_MIN_INTERVAL_MINUTES
        )
    )


def _commerce_due(state: ShopIngestionState, current: datetime, *, force: bool = False) -> bool:
    """Scheduled: due after ``commerce_interval``. Forced (user sync): due after the shorter
    ``forced_commerce_min_interval`` -- so a user cannot hammer TikTok, and a scheduled run
    right after a forced one is skipped because the forced run stamped the same column."""
    last = state.commerce_last_run_at
    if last is None:
        return True
    interval = forced_commerce_min_interval() if force else commerce_interval()
    return current - last >= min(interval, commerce_interval())


def fast_days() -> int:
    return _env_int(FAST_DAYS_ENV, 30)


def history_chunk_days() -> int:
    return _env_int(HISTORY_CHUNK_DAYS_ENV, 30)


#: ETL-B17: the walk ends after this many days in a row on which TikTok had nothing for the
#: shop (no product, no SKU, no shop activity). Counted in DAYS, not calls or chunks, so a
#: narrowed window or a quiet weekend never ends it early: two 30-day chunks, as before.
HISTORY_EMPTY_DAYS_TO_STOP = 60


def _connect_days() -> int:
    from juli_backend.services.onboarding import connect_days

    return connect_days()


def history_chunks_per_task() -> int:
    return _env_int(HISTORY_CHUNKS_PER_TASK_ENV, 12)


#: Don't start a history chunk with less than this much task budget left.
_HISTORY_CHUNK_MIN_SECONDS = 120.0


def bootstrap_budget_seconds() -> float:
    return _env_float(BOOTSTRAP_BUDGET_SECONDS_ENV, 3600.0)


def history_budget_seconds() -> float:
    return _env_float(HISTORY_BUDGET_SECONDS_ENV, 1800.0)


ScoreFn = Callable[[AsyncSession, uuid.UUID], Awaitable[list[Any]]]


# Scoring is INJECTED, never imported here: `services/action_cards` already
# imports this package (`maybe_poll_tiktok_data` -> `run_client_shop_a_poll_cycle`),
# so importing it back would make the two modules a cycle. The Celery wrappers
# in `workers/tasks/shop_ingestion.py` pass `score_and_persist_cards`.


# -- latency events ---------------------------------------------------------


def _seconds_since(start: datetime | None, at: datetime | None) -> float | None:
    if start is None or at is None:
        return None
    return round((at - start).total_seconds(), 3)


def log_transition(
    event: str, state: ShopIngestionState | None, *, shop_id: uuid.UUID, **extra: Any
):
    """One structured event per bootstrap transition (AC-1.10)."""
    at = utc_now_naive()
    connect = state.connect_committed_at if state is not None else None
    logger.info(
        event,
        extra={
            "shop_id": str(shop_id),
            "event": event,
            "at": at.isoformat(),
            "status": state.status if state is not None else None,
            "seconds_since_connect": _seconds_since(connect, at),
            **extra,
        },
    )


# -- shared plumbing --------------------------------------------------------


@dataclass
class _ShopRun:
    """A resolved, verified, scoped shop and the collaborators a run needs."""

    session: AsyncSession
    shop_id: uuid.UUID
    credential: TikTokCredential
    resources: ProductionReadResources
    shop_key: str
    app_id: str
    sync_state: dict[str, Any]
    sync_state_repo: TikTokSyncStateRepo
    state_repo: ShopIngestionStateRepo
    #: P101 W2: raw -> canonical for this run (``None`` when the kill switch is off).
    canonical: TikTokCanonicalSync | None = None


@asynccontextmanager
async def _scoped_shop_run(
    *,
    session: AsyncSession,
    config: ClientShopAPollConfig,
    shop_id: uuid.UUID,
    resolve_credential: ResolveCredentialFn | None,
    factory: ProductionReadClientFactory | None,
    create_resources: CreateResourcesFn | None,
    sync_state_repo: TikTokSyncStateRepo | None,
):
    """resolve -> assert -> sticky scope, then build the run's collaborators.

    The order is the safety property (#1967 / #1995): the scope grants the
    shop's authority, so it is entered only after the credential has been
    proved to be a read credential OWNED BY ``shop_id``.
    """
    resolve = resolve_credential or _default_resolve_credential
    # The resolve reads `tiktok_credentials`, whose RLS policy is keyed on the
    # shop GUC, and these tasks start with no scope at all (the fan-out names
    # the shop, nothing has entered it). So the read runs under a plain
    # `with_shop_scope` for the NAMED shop: it can only ever see rows that shop
    # owns, which is the resolver's own contract restated by the database. The
    # sticky cycle scope -- the authority to write -- is still granted only
    # after the assert below.
    async with with_shop_scope(session, shop_id):
        credential = await resolve(session, shop_id)
    _assert_pollable_read_credential(credential, shop_id=shop_id)
    async with with_sticky_shop_scope(session, shop_id):
        if not credential.shop_cipher:
            # P58-B (D67): every 202309 shop-scoped call needs the cipher, and the
            # client silently omits it when unset (TikTok 106013 on orders/search,
            # retried on every fan-out tick). Fetch and store it once; a shop
            # TikTok cannot resolve is marked needs_reauth and stops being polled.
            await backfill_shop_cipher(
                session, credential, app_key=config.app_key, app_secret=config.app_secret
            )
        client_factory = factory or ProductionReadClientFactory()
        build = create_resources or client_factory.create_resources
        resources = build(_factory_config(config, credential, shop_id=shop_id))
        shop = await session.get(Shop, shop_id)
        if shop is None or not shop.tiktok_shop_id:
            raise ValueError(
                f"shop ingestion requires a shop with tiktok_shop_id; shop_id={shop_id}"
            )
        if not shop.tiktok_numeric_shop_id:
            # P68 (E11): webhooks name the shop by TikTok's numeric id; a shop connected
            # before migration 102 has none, so its webhooks were DLQ'd. One Get Authorized
            # Shops call fills it; a failure is logged and retried on the next run.
            await backfill_tiktok_numeric_shop_id(
                session,
                shop,
                credential,
                list_authorized_shops=_authorized_shops_lister(
                    config, credential, resources, injected=create_resources is not None
                ),
            )
        repo = sync_state_repo or TikTokSyncStateRepo(session)
        yield _ShopRun(
            session=session,
            shop_id=shop_id,
            credential=credential,
            resources=resources,
            shop_key=shop.tiktok_shop_id,
            app_id=config.app_key,
            sync_state=await repo.load(shop_id),
            sync_state_repo=repo,
            state_repo=ShopIngestionStateRepo(session),
            canonical=canonical_sync_for(session, shop_id),
        )


async def _run_commerce_steps(
    run: _ShopRun,
    *,
    rate_limiter: RateLimiter,
    handoff_fn: HandoffFn,
    sleep: SleepFn,
    deadline: _CycleDeadline,
    outcomes: list[SyncOutcome],
) -> None:
    """Orders, products, returns, inventory -- unchanged semantics (SPEC §3.3)."""
    list_product_ids = _synced_product_ids_fn(run.session, run.shop_id)
    for step in _CLIENT_SHOP_A_POLL_STEPS:
        outcomes.append(
            await _run_poll_step(
                step,
                resources=run.resources,
                rate_limiter=rate_limiter,
                handoff_fn=handoff_fn,
                app_id=run.app_id,
                shop_key=run.shop_key,
                sync_state=run.sync_state,
                sleep=sleep,
                deadline=deadline,
                list_product_ids=list_product_ids,
                canonical=run.canonical,
                drift_target=DriftTarget(session=run.session, shop_id=run.shop_id),
            )
        )


async def _finish_canonical(
    run: _ShopRun,
    *,
    rate_limiter: RateLimiter,
    queue: RefetchQueue | None = None,
    settled_since: datetime | None = None,
) -> CanonicalApplyResult | None:
    """P101 W2: the returned orders the steps did not fetch and the reconcile's queued ids are
    re-fetched by id; the finance rows read since ``settled_since`` become settlements."""
    return await finish_canonical(
        run.canonical,
        resources=run.resources,
        rate_limiter=rate_limiter,
        app_id=run.app_id,
        shop_key=run.shop_key,
        queue=queue,
        settled_since=settled_since,
    )


async def _analytics_range(
    run: _ShopRun,
    *,
    rate_limiter: RateLimiter,
    handoff_fn: HandoffFn,
    sleep: SleepFn,
    deadline: _CycleDeadline,
    start: date,
    end_exclusive: date,
    concurrency: int | None,
    include_per_day_extras: bool = False,
    out_of_range_is_end: bool = False,
    stage: str = "analytics",
    skip_datasets: frozenset[str] = frozenset(),
    a33_ended_before: date | None = None,
    today: date | None = None,
) -> AnalyticsRangeResult:
    return await _within_cycle_budget(
        lambda: sync_analytics_range(
            resource=run.resources.analytics,
            rate_limiter=rate_limiter,
            handoff_fn=handoff_fn,
            app_id=run.app_id,
            shop_id=run.shop_key,
            start=start,
            end_exclusive=end_exclusive,
            sleep=sleep,
            deadline=deadline,
            concurrency=concurrency,
            include_per_day_extras=include_per_day_extras,
            out_of_range_is_end=out_of_range_is_end,
            skip_datasets=skip_datasets,
            a33_ended_before=a33_ended_before,
            today=today,
        ),
        deadline=deadline,
        stage=stage,
    )


async def _probe_latest(
    run: _ShopRun,
    *,
    rate_limiter: RateLimiter,
    sleep: SleepFn,
    deadline: _CycleDeadline,
    today: date,
) -> date | None:
    return await _within_cycle_budget(
        lambda: probe_latest_available_date(
            run.resources.analytics,
            rate_limiter=rate_limiter,
            app_id=run.app_id,
            shop_id=run.shop_key,
            today=today,
            sleep=sleep,
            deadline=deadline,
        ),
        deadline=deadline,
        stage="analytics_probe",
    )


async def max_stored_analytics_day(session: AsyncSession, shop_id: uuid.UUID) -> date | None:
    """The newest day of daily shop/product analytics already stored for the shop."""
    stmt = select(func.max(AnalyticsPerformanceInterval.start_date)).where(
        AnalyticsPerformanceInterval.shop_id == shop_id,
        AnalyticsPerformanceInterval.grain.in_(("shop", "product")),
        AnalyticsPerformanceInterval.hour_index.is_(None),
    )
    value = (await session.execute(stmt)).scalar_one_or_none()
    if isinstance(value, datetime):
        return value.date()
    return value


async def _score(
    run: _ShopRun,
    score_fn: ScoreFn | None,
    *,
    phase: str,
) -> int | None:
    """Run scoring + card persistence; stamp the first card. Never raises.

    A scoring failure must not undo the data the phase just landed, nor send
    the shop back through bootstrap: the next daily pass scores again (D11).
    Returns the number of cards persisted, or ``None`` on failure.
    """
    if score_fn is None:
        logger.warning("shop_scoring_skipped", extra={"shop_id": str(run.shop_id), "phase": phase})
        return None
    try:
        cards = await score_fn(run.session, run.shop_id)
    except Exception as exc:
        logger.error(
            "shop_scoring_failed",
            extra={"shop_id": str(run.shop_id), "phase": phase, "error": error_label(exc)},
            exc_info=True,
        )
        try:
            await run.session.rollback()
            await run.state_repo.update(run.shop_id, last_error=f"scoring: {error_label(exc)}")
            await run.session.commit()
        except Exception:
            logger.error("shop_ingestion_state_write_failed", exc_info=True)
        return None
    count = len(cards or [])
    if count:
        state, written = await run.state_repo.stamp_once(run.shop_id, "first_card_at")
        await run.session.commit()
        if written:
            log_transition(
                "shop_first_card_persisted",
                state,
                shop_id=run.shop_id,
                phase=phase,
                cards=count,
                seconds_since_fast_done=_seconds_since(state.fast_done_at, state.first_card_at),
            )
    return count


async def _save_partial(run: _ShopRun, outcomes: list[SyncOutcome]) -> None:
    """Persist the watermarks and verdicts of the steps that did finish.

    The failing-path twin of the success-path save, committed so it survives
    the exception (``_record_cycle`` itself never raises; the commit is guarded
    for the same reason -- it must not replace the original failure).
    """
    await _record_cycle(
        run.sync_state_repo, run.shop_id, sync_state=run.sync_state, outcomes=outcomes
    )
    try:
        await run.session.commit()
    except Exception:
        logger.error(
            "poll_cycle_partial_state_commit_failed",
            extra={"shop_id": str(run.shop_id)},
            exc_info=True,
        )


async def _mark_failed(run: _ShopRun, *, phase: str, error: BaseException) -> None:
    """Record a failed phase. Guarded: it runs on the failing path."""
    try:
        await run.session.rollback()
        state = await run.state_repo.update(
            run.shop_id,
            status=BOOTSTRAP_FAILED,
            failed_phase=phase,
            failed_at=utc_now_naive(),
            # D16: class and vendor code only (``core.privacy.error_label``); a
            # repr can echo a vendor body or the buyer data a validator rejected.
            last_error=error_label(error),
        )
        await run.session.commit()
        log_transition(
            "shop_bootstrap_failed",
            state,
            shop_id=run.shop_id,
            phase=phase,
            error=error_label(error),
        )
    except Exception:
        logger.error(
            "shop_ingestion_state_write_failed",
            extra={"shop_id": str(run.shop_id), "phase": phase},
            exc_info=True,
        )


# -- fast phase -------------------------------------------------------------


@dataclass
class FastPhaseResult:
    shop_id: uuid.UUID
    skipped: bool = False
    reason: str | None = None
    analytics: AnalyticsRangeResult | None = None
    window_start: date | None = None
    window_end_exclusive: date | None = None
    cards: int | None = None
    outcomes: list[SyncOutcome] = field(default_factory=list)


async def run_bootstrap_fast_phase(
    *,
    session: AsyncSession,
    config: ClientShopAPollConfig,
    shop_id: uuid.UUID,
    rate_limiter: RateLimiter,
    handoff_fn: HandoffFn,
    resolve_credential: ResolveCredentialFn | None = None,
    factory: ProductionReadClientFactory | None = None,
    create_resources: CreateResourcesFn | None = None,
    sync_state_repo: TikTokSyncStateRepo | None = None,
    sleep: SleepFn = asyncio.sleep,
    score_fn: ScoreFn | None = None,
    now: datetime | None = None,
    window_days: int | None = None,
    concurrency: int | None = None,
    budget_seconds: float | None = None,
    connect_committed_at: datetime | None = None,
    enqueued_at: datetime | None = None,
    force: bool = False,
) -> FastPhaseResult:
    """Bootstrap fast phase for one shop. See the module docstring."""
    deadline = _CycleDeadline(budget_seconds=budget_seconds or bootstrap_budget_seconds())
    days = window_days or fast_days()
    today = utc_today(now)

    async with _scoped_shop_run(
        session=session,
        config=config,
        shop_id=shop_id,
        resolve_credential=resolve_credential,
        factory=factory,
        create_resources=create_resources,
        sync_state_repo=sync_state_repo,
    ) as run:
        repo = run.state_repo
        existing = await repo.find(shop_id)
        if existing is not None and existing.fast_done_at is not None and not force:
            logger.info(
                "shop_bootstrap_skipped", extra={"shop_id": str(shop_id), "reason": "fast_done"}
            )
            return FastPhaseResult(shop_id=shop_id, skipped=True, reason="fast_done")

        if connect_committed_at is not None:
            await repo.stamp_once(shop_id, "connect_committed_at", connect_committed_at)
        if enqueued_at is not None:
            await repo.stamp_once(shop_id, "bootstrap_enqueued_at", enqueued_at)
        state, _ = await repo.stamp_once(
            shop_id,
            "fast_started_at",
            status=BOOTSTRAP_FAST_RUNNING,
            failed_phase=None,
        )
        await session.commit()
        log_transition("shop_bootstrap_fast_started", state, shop_id=shop_id, window_days=days)

        outcomes: list[SyncOutcome] = []
        result = FastPhaseResult(shop_id=shop_id, outcomes=outcomes)
        try:
            await _run_commerce_steps(
                run,
                rate_limiter=rate_limiter,
                handoff_fn=handoff_fn,
                sleep=sleep,
                deadline=deadline,
                outcomes=outcomes,
            )
            await _finish_canonical(run, rate_limiter=rate_limiter)
            latest = await _probe_latest(
                run, rate_limiter=rate_limiter, sleep=sleep, deadline=deadline, today=today
            )
            last_day = latest or (today - timedelta(days=1))
            window_end = last_day + timedelta(days=1)
            window_start = window_end - timedelta(days=days)
            result.window_start, result.window_end_exclusive = window_start, window_end
            analytics = await _analytics_range(
                run,
                rate_limiter=rate_limiter,
                handoff_fn=handoff_fn,
                sleep=sleep,
                deadline=deadline,
                start=window_start,
                end_exclusive=window_end,
                concurrency=concurrency,
            )
            result.analytics = analytics
            outcomes.append(analytics.outcome)
        except PollStepDroppedRowsError as exc:
            outcomes.append(exc.outcome)
            await _save_partial(run, outcomes)
            await _mark_failed(run, phase="fast", error=exc)
            raise
        except Exception as exc:
            await _save_partial(run, outcomes)
            await _mark_failed(run, phase="fast", error=exc)
            raise

        await _record_cycle(
            run.sync_state_repo, shop_id, sync_state=run.sync_state, outcomes=outcomes
        )
        await session.commit()
        try:
            _assert_cycle_succeeded(outcomes, shop_id=shop_id)
        except Exception as exc:
            await _mark_failed(run, phase="fast", error=exc)
            raise

        # A window some of whose calls were refused (rate limit) is not "fetched
        # through" any day: the cursor is left before the window so the first
        # daily pass fetches it again rather than skipping its holes forever.
        through = (
            max((date.fromisoformat(d) for d in analytics.days_with_rows), default=None)
            if analytics.complete
            else window_start - timedelta(days=1)
        )
        state = await repo.update(
            shop_id,
            status=BOOTSTRAP_FAST_DONE,
            failed_phase=None,
            last_error=None,
            history_earliest_date=window_start,
            analytics_through_date=through,
            analytics_last_run_on=today if analytics.complete else None,
            latest_available_date=latest,
        )
        state, _ = await repo.stamp_once(shop_id, "fast_done_at")
        await session.commit()
        log_transition(
            "shop_bootstrap_fast_done",
            state,
            shop_id=shop_id,
            window_start=window_start.isoformat(),
            window_end_exclusive=window_end.isoformat(),
            analytics_days=len(analytics.days_with_rows),
            detail_calls=analytics.detail_calls,
            analytics_complete=analytics.complete,
        )

        result.cards = await _score(run, score_fn, phase="fast")
        return result


# -- history phase ----------------------------------------------------------


@dataclass
class HistoryResult:
    shop_id: uuid.UUID
    done: bool = False
    reason: str | None = None
    chunks: list[tuple[date, date]] = field(default_factory=list)
    earliest_date: date | None = None
    detail_calls: int = 0


class _CreateTimeWindowOrders:
    """The order resource pinned to one ``create_time`` window (ETL-B17 A5).

    ``sync_orders`` -- the poll's own order step: raw landing, line items, canonical rows in
    the same job -- reads through it, so the history walk adds older orders by exactly the
    path every other order takes. The step's own filter (``update_time`` watermark or the
    connect window) is ignored; the step runs on a throwaway sync state, so the poll's
    watermark never moves. A vendor error is kept for the caller to classify.
    """

    def __init__(self, orders: Any, *, create_time_ge: int, create_time_lt: int) -> None:
        self._orders = orders
        self._ge = create_time_ge
        self._lt = create_time_lt
        self.error: TikTokAPIError | None = None

    def search_all(self, **_step_filter: Any) -> Any:
        try:
            return self._orders.search_all(create_time_from=self._ge, create_time_to=self._lt)
        except TikTokAPIError as exc:
            self.error = exc
            raise


@dataclass
class _OrderChunk:
    orders: int = 0
    #: TikTok refused this window as out of range: older order reads stop for this run.
    refused: bool = False
    #: Rate-limited or a non-refusal error: the chunk is read again.
    incomplete: bool = False


async def _order_history_chunk(
    run: _ShopRun,
    *,
    rate_limiter: RateLimiter,
    handoff_fn: HandoffFn,
    start: date,
    end: date,
    cutoff: datetime,
) -> _OrderChunk:
    """ETL-B17 A5: the orders CREATED in one history chunk, older than the connect read."""
    window = history_order_window(start, end, cutoff=cutoff)
    if window is None:
        return _OrderChunk()
    pinned = _CreateTimeWindowOrders(
        run.resources.orders, create_time_ge=window[0], create_time_lt=window[1]
    )
    outcome = await sync_orders(
        resource=pinned,
        rate_limiter=rate_limiter,
        handoff_fn=handoff_fn,
        app_id=run.app_id,
        shop_id=run.shop_key,
        sync_state={},
        canonical=run.canonical,
    )
    if pinned.error is not None:
        if is_out_of_range(pinned.error):
            return _OrderChunk(refused=True)
        return _OrderChunk(incomplete=True)
    if outcome.skipped or outcome.error is not None:
        return _OrderChunk(incomplete=True)
    return _OrderChunk(orders=outcome.fetched)


#: The look-back cap the old code stopped every walk at (``max_lookback``, 180 days).
OLD_MAX_LOOKBACK_DAYS = 180


def stopped_at_old_cap(state: ShopIngestionState) -> bool:
    """Did the OLD code end this walk with reason ``max_lookback`` (ETL-B17 N1)?

    The reason was only logged, so it is read from the stored shape the old stop leaves:
    done, the earliest day exactly ``OLD_MAX_LOOKBACK_DAYS`` before the day it finished (the
    old floor, ``today - 180``), and fewer empty days than the empty-day stop. The new code
    ends only on the empty-day stop (60 empty days) or a refusal at TikTok's own limit, so
    a reopened walk does not come back here -- unless TikTok itself refuses exactly at
    ``done - 180``, in which case the next run re-finishes it in one refused chunk."""
    done_at, earliest = state.history_done_at, state.history_earliest_date
    if done_at is None or earliest is None:
        return False
    return (
        earliest == done_at.date() - timedelta(days=OLD_MAX_LOOKBACK_DAYS)
        and state.history_empty_chunks < HISTORY_EMPTY_DAYS_TO_STOP
    )


async def _reopen_capped_history(run: _ShopRun, state: ShopIngestionState) -> bool:
    """Reopen a walk the old code stopped at its 180-day cap, whenever it finished: the walk
    goes on from its earliest day, and the channel-block re-read restarts from today so the
    stored days get their 1D product traffic. Idempotent (the reopened state no longer
    matches :func:`stopped_at_old_cap`)."""
    if not stopped_at_old_cap(state):
        return False
    done_at = state.history_done_at
    assert done_at is not None
    await run.state_repo.update(
        run.shop_id,
        history_done_at=None,
        history_empty_chunks=0,
        status=BOOTSTRAP_HISTORY_RUNNING,
    )
    # The re-read restarts from today (a 0 cursor reads as "not started"; ``save`` cannot
    # delete a row, so a popped key would leave the old cursor stored): the days it re-read
    # before ETL-B13 got no daily product traffic (A-33 answered one aggregate interval).
    run.sync_state[BLOCKS_REREAD_STATE_KEY] = 0
    await run.sync_state_repo.save(run.shop_id, run.sync_state)
    await run.session.commit()
    logger.info(
        "shop_history_reopened",
        extra={
            "shop_id": str(run.shop_id),
            "done_at": done_at.isoformat(),
            "earliest_date": (
                state.history_earliest_date.isoformat() if state.history_earliest_date else None
            ),
        },
    )
    return True


async def run_history_chunks(
    *,
    session: AsyncSession,
    config: ClientShopAPollConfig,
    shop_id: uuid.UUID,
    rate_limiter: RateLimiter,
    handoff_fn: HandoffFn,
    resolve_credential: ResolveCredentialFn | None = None,
    factory: ProductionReadClientFactory | None = None,
    create_resources: CreateResourcesFn | None = None,
    sync_state_repo: TikTokSyncStateRepo | None = None,
    sleep: SleepFn = asyncio.sleep,
    now: datetime | None = None,
    max_chunks: int | None = None,
    chunk_days: int | None = None,
    empty_days_to_stop: int | None = None,
    concurrency: int | None = None,
    budget_seconds: float | None = None,
    stop_at_days: int | None = None,
    once_on: date | None = None,
) -> HistoryResult:
    """Walk analytics backwards from the earliest stored day. See the module docstring.

    P17: ``stop_at_days`` ends the run (not the walk) once that many days are
    available (``connect_window_done``); ``once_on`` (the nightly run's local
    day) makes a second run on the same day a no-op (``already_extended``).
    """
    deadline = _CycleDeadline(budget_seconds=budget_seconds or history_budget_seconds())
    span = chunk_days or history_chunk_days()
    stop_after_empty_days = empty_days_to_stop or HISTORY_EMPTY_DAYS_TO_STOP
    budget_chunks = max_chunks or history_chunks_per_task()
    today = utc_today(now)

    async with _scoped_shop_run(
        session=session,
        config=config,
        shop_id=shop_id,
        resolve_credential=resolve_credential,
        factory=factory,
        create_resources=create_resources,
        sync_state_repo=sync_state_repo,
    ) as run:
        repo = run.state_repo
        state = await repo.find(shop_id)
        result = HistoryResult(shop_id=shop_id)
        if state is None or state.fast_done_at is None:
            result.reason = "fast_not_done"
            logger.info(
                "shop_history_skipped", extra={"shop_id": str(shop_id), "reason": "fast_not_done"}
            )
            return result
        if await _reopen_capped_history(run, state):
            state = await repo.ensure(shop_id)
        if state.history_done_at is not None:
            result.done, result.reason = True, "already_done"
            result.earliest_date = state.history_earliest_date
            return result
        if stop_at_days is not None and history_days_available(state) >= stop_at_days:
            result.reason = "connect_window_done"
            result.earliest_date = state.history_earliest_date
            return result
        if once_on is not None:
            if state.history_extended_on == once_on:
                result.reason = "already_extended"
                result.earliest_date = state.history_earliest_date
                return result
            await repo.update(shop_id, history_extended_on=once_on)

        state, first = await repo.stamp_once(
            shop_id, "history_started_at", status=BOOTSTRAP_HISTORY_RUNNING, failed_phase=None
        )
        await session.commit()
        if first:
            log_transition("shop_history_started", state, shop_id=shop_id, chunk_days=span)

        order_cutoff = connect_read_start(state.connect_committed_at, now=now)
        orders_refused = False
        #: Datasets whose walk reached TikTok's limit in this run (rediscovered next run).
        ended: set[str] = set()
        #: ETL-B17 C1: where the per-product read (A-33) hit TikTok's look-back window, stored
        #: across runs (Q192); older chunks read products from the list alone (no A-33 call).
        a33_ended_before = load_a33_end(run.sync_state)
        try:
            chunks_left = budget_chunks
            # The window length for the next attempt. Halved when TikTok refuses
            # a window as out of range, so the walk ends AT TikTok's limit rather
            # than up to a whole chunk short of it; reset after every chunk.
            window = span
            while chunks_left > 0:
                if deadline.remaining() < _HISTORY_CHUNK_MIN_SECONDS:
                    # Stop between chunks, not inside one: a chunk cut by the
                    # budget raises, while one never started costs nothing.
                    result.reason = "budget"
                    break
                state = await repo.ensure(shop_id)
                end = state.history_earliest_date or (today - timedelta(days=fast_days()))
                start = end - timedelta(days=window)
                analytics = await _analytics_range(
                    run,
                    rate_limiter=rate_limiter,
                    handoff_fn=handoff_fn,
                    sleep=sleep,
                    deadline=deadline,
                    start=start,
                    end_exclusive=end,
                    concurrency=concurrency,
                    out_of_range_is_end=True,
                    stage="history",
                    skip_datasets=frozenset(ended),
                    a33_ended_before=a33_ended_before,
                    today=today,
                )
                result.detail_calls += analytics.detail_calls
                a33_ended_before = analytics.a33_ended_before
                if store_a33_end(run.sync_state, a33_ended_before):
                    await run.sync_state_repo.save(shop_id, run.sync_state)
                newly_refused = set(analytics.refused_datasets) - ended
                if analytics.out_of_range or newly_refused:
                    # ETL-B17 (edge 1): out of range is per dataset. A refusal narrows the
                    # window until it ends AT that dataset's limit; at one day the dataset's
                    # walk ends and the others go on. The walk ends when none is left.
                    if (end - start).days > 1:
                        window = max(1, (end - start).days // 2)
                        continue
                    ended |= newly_refused
                    if analytics.out_of_range or ended >= HISTORY_DATASETS:
                        await _finish_history(run, reason="out_of_range")
                        result.done, result.reason = True, "out_of_range"
                        break
                    logger.info(
                        "shop_history_dataset_ended",
                        extra={
                            "shop_id": str(shop_id),
                            "datasets": sorted(newly_refused),
                            "before": end.isoformat(),
                        },
                    )
                if not analytics.complete:
                    # Not recorded: a chunk whose calls were refused must be
                    # fetched again, not skipped over.
                    result.reason = "incomplete_chunk"
                    logger.warning(
                        "shop_history_chunk_incomplete",
                        extra={
                            "shop_id": str(shop_id),
                            "start_date_ge": start.isoformat(),
                            "end_date_lt": end.isoformat(),
                            "rate_limited": analytics.rate_limited,
                            "list_failed": analytics.list_failed,
                        },
                    )
                    break
                order_chunk = _OrderChunk()
                if not orders_refused:
                    order_chunk = await _order_history_chunk(
                        run,
                        rate_limiter=rate_limiter,
                        handoff_fn=handoff_fn,
                        start=start,
                        end=end,
                        cutoff=order_cutoff,
                    )
                    orders_refused = order_chunk.refused
                if order_chunk.incomplete:
                    result.reason = "incomplete_chunk"
                    logger.warning(
                        "shop_history_orders_incomplete",
                        extra={
                            "shop_id": str(shop_id),
                            "start_date_ge": start.isoformat(),
                            "end_date_lt": end.isoformat(),
                        },
                    )
                    break
                had_data = analytics.has_data or order_chunk.orders > 0
                empty_days_before = state.history_empty_chunks or 0
                state = await repo.record_history_chunk(
                    shop_id, earliest_date=start, had_data=had_data
                )
                # ETL-B17: ``history_empty_chunks`` holds the empty streak in DAYS (the column
                # keeps its migration-074 name; no migration in this batch).
                empty_days = 0 if had_data else empty_days_before + (end - start).days
                state = await repo.update(shop_id, history_empty_chunks=empty_days)
                await session.commit()
                chunks_left -= 1
                window = span
                result.chunks.append((start, end))
                log_transition(
                    "shop_history_chunk_done",
                    state,
                    shop_id=shop_id,
                    start_date_ge=start.isoformat(),
                    end_date_lt=end.isoformat(),
                    had_data=analytics.has_data,
                    detail_calls=analytics.detail_calls,
                    list_calls=analytics.list_calls,
                    refused_datasets=sorted(analytics.refused_datasets),
                    orders=order_chunk.orders,
                    orders_refused=orders_refused,
                    chunks_done=state.history_chunks_done,
                    empty_days=empty_days,
                )
                if empty_days >= stop_after_empty_days:
                    await _finish_history(run, reason="no_data")
                    result.done, result.reason = True, "no_data"
                    break
                if stop_at_days is not None and history_days_available(state) >= stop_at_days:
                    result.reason = "connect_window_done"
                    break
            else:
                if result.reason is None:
                    result.reason = "chunk_budget"
        except Exception as exc:
            await _mark_failed(run, phase="history", error=exc)
            raise

        state = await repo.ensure(shop_id)
        result.earliest_date = state.history_earliest_date
        return result


async def _finish_history(run: _ShopRun, *, reason: str) -> None:
    state, written = await run.state_repo.stamp_once(
        run.shop_id, "history_done_at", status=BOOTSTRAP_HISTORY_DONE
    )
    await run.session.commit()
    if written:
        log_transition(
            "shop_history_done",
            state,
            shop_id=run.shop_id,
            reason=reason,
            earliest_date=(
                state.history_earliest_date.isoformat() if state.history_earliest_date else None
            ),
            chunks_done=state.history_chunks_done,
        )


# -- scheduled cycle --------------------------------------------------------


@dataclass
class ShopCycleResult:
    shop_id: uuid.UUID
    needs_bootstrap: bool = False
    history_done: bool = False
    analytics_ran: bool = False
    analytics_skip_reason: str | None = None
    analytics: AnalyticsRangeResult | None = None
    cards: int | None = None
    outcomes: list[SyncOutcome] = field(default_factory=list)
    #: P17: the post-connect history chain has not reached its 60 days yet, so
    #: the poll keeps it alive; beyond that only the nightly beat extends it.
    history_connect_pending: bool = False
    #: P14-C cost data read this cycle (never fails the cycle).
    order_costs: OrderCostsResult | None = None
    #: D27.3: why the commerce steps did not run this cycle (``"interval"``).
    commerce_skip_reason: str | None = None
    #: P101 W2: what raw -> canonical wrote this cycle (``None`` when no commerce ran).
    canonical: CanonicalApplyResult | None = None


def _authorized_shops_lister(
    config: ClientShopAPollConfig,
    credential: TikTokCredential,
    resources: Any,
    *,
    injected: bool,
) -> Callable[[], object]:
    """Get Authorized Shops for the numeric-id backfill (P68, E11).

    The run's own client carries the shop cipher, which TikTok refuses on the
    authorization endpoint, and sandbox write resources have no ``authorization`` at all;
    so the real path asks on a cipher-less client with the credential's token, as
    ``backfill_shop_cipher`` does. A hand-built (injected) resource bundle answers itself.
    """
    if injected:
        return lambda: resources.authorization.list_all_shops()
    return functools.partial(
        list_authorized_shops,
        app_key=config.app_key,
        app_secret=config.app_secret,
        access_token=credential.access_token,
    )


async def run_shop_cycle(
    *,
    session: AsyncSession,
    config: ClientShopAPollConfig,
    shop_id: uuid.UUID,
    rate_limiter: RateLimiter,
    handoff_fn: HandoffFn,
    resolve_credential: ResolveCredentialFn | None = None,
    factory: ProductionReadClientFactory | None = None,
    create_resources: CreateResourcesFn | None = None,
    sync_state_repo: TikTokSyncStateRepo | None = None,
    sleep: SleepFn = asyncio.sleep,
    score_fn: ScoreFn | None = None,
    now: datetime | None = None,
    concurrency: int | None = None,
    force_commerce: bool = False,
    refetch_queue: RefetchQueue | None = None,
) -> ShopCycleResult:
    """One cycle for one shop. See the module docstring.

    ``force_commerce`` (B15, user-initiated sync) lets the commerce steps run inside the
    60 min interval, bounded by ``forced_commerce_min_interval``.
    """
    # Before resolve, as in `_resolve_and_poll`: the resolve is cycle work.
    deadline = _CycleDeadline()
    today = utc_today(now)

    async with _scoped_shop_run(
        session=session,
        config=config,
        shop_id=shop_id,
        resolve_credential=resolve_credential,
        factory=factory,
        create_resources=create_resources,
        sync_state_repo=sync_state_repo,
    ) as run:
        result = ShopCycleResult(shop_id=shop_id)
        state = await run.state_repo.find(shop_id)
        if state is None or state.fast_done_at is None:
            result.needs_bootstrap = True
            return result
        result.history_done = state.history_done_at is not None
        result.history_connect_pending = (
            not result.history_done and history_days_available(state) < _connect_days()
        )

        outcomes = result.outcomes
        new_days = False
        current = _naive_utc(now)
        commerce = _commerce_due(state, current, force=force_commerce)
        if commerce:
            # Stamped before the steps: a failing cycle still waits the interval.
            await run.state_repo.update(shop_id, commerce_last_run_at=current)
        else:
            result.commerce_skip_reason = "interval"
            logger.info(
                "shop_commerce_skipped",
                extra={"shop_id": str(shop_id), "reason": "interval"},
            )
        try:
            if commerce:
                await _run_commerce_steps(
                    run,
                    rate_limiter=rate_limiter,
                    handoff_fn=handoff_fn,
                    sleep=sleep,
                    deadline=deadline,
                    outcomes=outcomes,
                )
            new_days = await _daily_analytics(
                run,
                state=state,
                result=result,
                rate_limiter=rate_limiter,
                handoff_fn=handoff_fn,
                sleep=sleep,
                deadline=deadline,
                today=today,
                concurrency=concurrency,
            )
        except PollStepDroppedRowsError as exc:
            outcomes.append(exc.outcome)
            await _save_partial(run, outcomes)
            raise
        except Exception:
            await _save_partial(run, outcomes)
            raise
        # P101 W3: the layer-4 rows of the days the analytics pass landed. Never fails the cycle.
        await refresh_analytics_layer4(run, result.analytics)

        await _record_cycle(
            run.sync_state_repo, shop_id, sync_state=run.sync_state, outcomes=outcomes
        )
        await session.commit()
        _assert_cycle_succeeded(outcomes, shop_id=shop_id)
        # P14-C (D24.13): a few orders' price detail / finance transactions,
        # read-only, after the orders were just synced. Never fails the cycle.
        if commerce:
            result.order_costs = await sync_order_costs(
                session=session,
                shop_id=shop_id,
                resources=run.resources,
                rate_limiter=rate_limiter,
                app_id=run.app_id,
                shop_key=run.shop_key,
                deadline=deadline,
                now=now,
                sleep=sleep,
            )
            # P101 W2: returned / queued orders re-fetched by id, then the finance rows read
            # this cycle (since ``current``) mapped to settlements. Never fails the cycle.
            result.canonical = await _finish_canonical(
                run, rate_limiter=rate_limiter, queue=refetch_queue, settled_since=current
            )
        if new_days:
            # D11: scoring once a day, after the analytics pass.
            result.cards = await _score(run, score_fn, phase="daily")
        return result


async def refresh_analytics_layer4(
    run: _ShopRun, analytics: AnalyticsRangeResult | None
) -> frozenset[date]:
    """P101 W3: rebuild the layer-4 rows of the days the analytics pass just landed (no vendor
    call; the hook never raises). Returns those days."""
    if analytics is None or not analytics.days_with_rows:
        return frozenset()
    days = frozenset(date.fromisoformat(d) for d in analytics.days_with_rows)
    await record_touched_days(run.session, run.shop_id, days, dataset="analytics")
    return days


#: P101 W3: the re-read's own wall-clock budget, well inside its cycle-lock TTL
#: (``shop_ingestion`` sets the TTL to this plus grace), and the least time a window may start
#: with -- a window is one list call per day plus one detail call per product.
BLOCKS_REREAD_BUDGET_SECONDS = 1200.0
BLOCKS_REREAD_WINDOW_MIN_SECONDS = 300.0


async def run_blocks_reread(
    *,
    session: AsyncSession,
    config: ClientShopAPollConfig,
    shop_id: uuid.UUID,
    rate_limiter: RateLimiter,
    handoff_fn: HandoffFn,
    resolve_credential: ResolveCredentialFn | None = None,
    factory: ProductionReadClientFactory | None = None,
    create_resources: CreateResourcesFn | None = None,
    sync_state_repo: TikTokSyncStateRepo | None = None,
    sleep: SleepFn = asyncio.sleep,
    now: datetime | None = None,
    concurrency: int | None = None,
    max_windows: int = 3,
    budget_seconds: float = BLOCKS_REREAD_BUDGET_SECONDS,
    window_min_seconds: float = BLOCKS_REREAD_WINDOW_MIN_SECONDS,
    clock: Callable[[], float] | None = None,
) -> frozenset[date]:
    """P101 W3 (owner W3-Q4 = D): the automatic re-read of the A-34 channel blocks back to the
    history floor (ETL-B17 A7; 90 days before the walk has stored anything),
    run by the nightly layer-4 beat under the shop's cycle lock (so the 15-minute cycle's call
    budget is untouched). Walks up to ``max_windows`` windows newest first; the cursor
    (``tiktok_sync_state`` endpoint ``shop_product_blocks_reread``) is saved, so an interrupted
    walk resumes the next night and a finished one makes no call at all. Then the layer-4 rows
    of the re-read days are rebuilt. Returns those days. Never raises past the scoped run.

    It cannot outlive its lock: it runs on its own ``budget_seconds`` (below the lock TTL), starts
    a window only with ``window_min_seconds`` left, and saves the cursor after every complete
    window, so a stop (budget, rate limit, error) loses at most the window in flight."""
    deadline = (
        _CycleDeadline(budget_seconds=budget_seconds, clock=clock)
        if clock is not None
        else _CycleDeadline(budget_seconds=budget_seconds)
    )
    today = utc_today(now)
    days: set[date] = set()
    async with _scoped_shop_run(
        session=session,
        config=config,
        shop_id=shop_id,
        resolve_credential=resolve_credential,
        factory=factory,
        create_resources=create_resources,
        sync_state_repo=sync_state_repo,
    ) as run:
        # ETL-B17 A7: the re-read reaches back to the history walk's earliest stored day.
        ingest_state = await run.state_repo.find(shop_id)
        history_floor = ingest_state.history_earliest_date if ingest_state is not None else None
        # ETL-B17 C1: once A-33 refuses a window (look-back), older windows skip it; the end
        # is stored across runs (Q192) and saved with the cursor below.
        a33_ended_before = load_a33_end(run.sync_state)
        for _ in range(max_windows):
            if deadline.remaining() < window_min_seconds:
                logger.info(
                    "analytics_blocks_reread_paused",
                    extra={"shop_id": str(shop_id), "remaining_seconds": deadline.remaining()},
                )
                break
            try:
                reread = await _within_cycle_budget(
                    lambda: reread_product_blocks(
                        resource=run.resources.analytics,
                        rate_limiter=rate_limiter,
                        handoff_fn=handoff_fn,
                        app_id=run.app_id,
                        shop_id=run.shop_key,
                        sync_state=run.sync_state,
                        today=today,
                        sleep=sleep,
                        deadline=deadline,
                        concurrency=concurrency,
                        history_floor=history_floor,
                        a33_ended_before=a33_ended_before,
                    ),
                    deadline=deadline,
                    stage="analytics_blocks",
                )
            except Exception as exc:
                logger.warning(
                    "analytics_blocks_reread_failed",
                    extra={"shop_id": str(shop_id), "error": error_label(exc)},
                )
                break
            if reread is None:
                break
            a33_ended_before = reread.a33_ended_before
            store_a33_end(run.sync_state, a33_ended_before)
            if reread.rows:
                days.update(reread.days)
            if not reread.complete:
                break
            await run.sync_state_repo.save(shop_id, run.sync_state)  # after every window
        await run.sync_state_repo.save(shop_id, run.sync_state)
        if days:
            await record_touched_days(session, shop_id, frozenset(days), dataset="analytics")
        await session.commit()
    return frozenset(days)


async def _daily_analytics(
    run: _ShopRun,
    *,
    state: ShopIngestionState,
    result: ShopCycleResult,
    rate_limiter: RateLimiter,
    handoff_fn: HandoffFn,
    sleep: SleepFn,
    deadline: _CycleDeadline,
    today: date,
    concurrency: int | None,
) -> bool:
    """At most one analytics fetch per shop per UTC day (SPEC §3.3).

    Returns True when new days landed (so the caller re-scores).
    """
    shop_id = run.shop_id
    if state.analytics_last_run_on is not None and state.analytics_last_run_on >= today:
        result.analytics_skip_reason = "already_ran_today"
        logger.info(
            "shop_analytics_daily_skipped",
            extra={"shop_id": str(shop_id), "reason": "already_ran_today"},
        )
        return False

    latest = await _probe_latest(
        run, rate_limiter=rate_limiter, sleep=sleep, deadline=deadline, today=today
    )
    target = latest or (today - timedelta(days=1))
    last = state.analytics_through_date or await max_stored_analytics_day(run.session, shop_id)
    if last is None:
        last = target - timedelta(days=fast_days())
    if target <= last:
        # Nothing new: zero detail calls. The gate is NOT closed for the day --
        # TikTok publishes yesterday at an unknown hour, and the next cycle's
        # probe is one call, not a detail fan-out.
        result.analytics_skip_reason = "nothing_new"
        await run.state_repo.update(shop_id, latest_available_date=latest)
        logger.info(
            "shop_analytics_daily_skipped",
            extra={
                "shop_id": str(shop_id),
                "reason": "nothing_new",
                "latest_available_date": latest.isoformat() if latest else None,
                "through_date": last.isoformat(),
            },
        )
        return False

    start = last + timedelta(days=1)
    end = target + timedelta(days=1)
    analytics = await _analytics_range(
        run,
        rate_limiter=rate_limiter,
        handoff_fn=handoff_fn,
        sleep=sleep,
        deadline=deadline,
        start=start,
        end_exclusive=end,
        concurrency=concurrency,
        include_per_day_extras=True,
    )
    result.analytics = analytics
    result.analytics_ran = True
    result.outcomes.append(analytics.outcome)

    landed = [date.fromisoformat(d) for d in analytics.days_with_rows]
    new_through = max([last, *landed]) if analytics.complete else last
    closed = analytics.complete and new_through >= target
    await run.state_repo.update(
        shop_id,
        analytics_through_date=new_through,
        latest_available_date=latest,
        analytics_last_run_on=today if closed else state.analytics_last_run_on,
    )
    logger.info(
        "shop_analytics_daily_synced",
        extra={
            "shop_id": str(shop_id),
            "start_date_ge": start.isoformat(),
            "end_date_lt": end.isoformat(),
            "through_date": new_through.isoformat(),
            "detail_calls": analytics.detail_calls,
            "complete": analytics.complete,
        },
    )
    return new_through > last


# -- fan-out enumeration ----------------------------------------------------


@dataclass(frozen=True)
class PollableShop:
    shop_id: uuid.UUID
    fast_done: bool


async def enumerate_pollable_shops(session: AsyncSession) -> list[PollableShop]:
    """Every active shop holding a usable read credential, and its bootstrap verdict.

    The one cross-tenant read on this path, through migration 074's SECURITY
    DEFINER function on Postgres (ADR-089 decision 3). It returns identifiers
    and one boolean only; each per-shop task re-reads its own credential under
    its own shop scope. SQLite (unit tests) has neither the function nor RLS,
    so it runs the same predicate as a plain query.

    The sandbox credential is excluded by CAPABILITY (``READ_CAPABILITIES`` does not contain
    ``sandbox_write``); no merchant id is configured (P61-G, D71.6). A shop whose read row
    carries a merchant a ``sandbox_write`` row also carries is refused per shop by
    ``resolve_read_credential_for_shop``.

    The one exception (fast track P64, D73.2a): the sandbox shop -- the shop of the sandbox
    credential ``resolve_sandbox_write_credential`` would use, when that credential is not
    refused -- is pollable through its OWN ``sandbox_write`` row. Only that shop is added; a
    shop holding a ``sandbox_write`` row that is not the current sandbox credential is not.
    """
    shops = await _enumerate_pollable(
        session, [capability.value for capability in READ_CAPABILITIES]
    )
    sandbox_shop_id = await _pollable_sandbox_shop_id(session)
    if sandbox_shop_id is None or any(shop.shop_id == sandbox_shop_id for shop in shops):
        return shops
    sandbox = [
        shop
        for shop in await _enumerate_pollable(session, [TikTokCapability.SANDBOX_WRITE.value])
        if shop.shop_id == sandbox_shop_id
    ]
    return sorted([*shops, *sandbox], key=lambda shop: str(shop.shop_id))


async def _pollable_sandbox_shop_id(session: AsyncSession) -> uuid.UUID | None:
    """The sandbox shop, when its credential is usable (P64, D73.2a); else None."""
    from juli_backend.core.security import sandbox_write_owners

    owners = await sandbox_write_owners(session)
    if not owners or owners[0].collides or not owners[0].merchant_authorization_id:
        return None
    return owners[0].shop_id


async def _enumerate_pollable(session: AsyncSession, capabilities: list[str]) -> list[PollableShop]:
    """Active shops holding a usable credential of one of ``capabilities`` (074's predicate)."""
    if session.get_bind().dialect.name == "postgresql":
        from sqlalchemy import text

        rows = await session.execute(
            text(
                "SELECT out_shop_id, out_fast_done "
                "FROM public.enumerate_pollable_shops(:capabilities, :excluded)"
            ).bindparams(capabilities=capabilities, excluded="")
        )
        return [PollableShop(shop_id=row[0], fast_done=bool(row[1])) for row in rows.all()]

    credential_exists = (
        select(TikTokCredential.id)
        .where(
            TikTokCredential.shop_id == Shop.id,
            TikTokCredential.capability.in_(capabilities),
            TikTokCredential.status != "needs_reauth",
            TikTokCredential.merchant_authorization_id.is_not(None),
            TikTokCredential.merchant_authorization_id != "",
        )
        .exists()
    )
    # P50-B (D68.10): a shop whose owner asked for deletion stops syncing.
    owner_deleting = (
        select(User.id)
        .where(User.id == Shop.user_id, User.deletion_scheduled_for.is_not(None))
        .exists()
    )
    stmt = (
        select(Shop.id, ShopIngestionState.fast_done_at)
        .outerjoin(ShopIngestionState, ShopIngestionState.shop_id == Shop.id)
        .where(Shop.is_active.is_not(False), credential_exists, ~owner_deleting)
        .order_by(Shop.id)
    )
    listed = (await session.execute(stmt)).all()
    return [PollableShop(shop_id=row[0], fast_done=row[1] is not None) for row in listed]


__all__ = [
    "FastPhaseResult",
    "HistoryResult",
    "PollableShop",
    "ShopCycleResult",
    "bootstrap_budget_seconds",
    "enumerate_pollable_shops",
    "fast_days",
    "history_budget_seconds",
    "history_chunk_days",
    "HISTORY_EMPTY_DAYS_TO_STOP",
    "OLD_MAX_LOOKBACK_DAYS",
    "stopped_at_old_cap",
    "log_transition",
    "max_stored_analytics_day",
    "BLOCKS_REREAD_BUDGET_SECONDS",
    "BLOCKS_REREAD_WINDOW_MIN_SECONDS",
    "refresh_analytics_layer4",
    "run_blocks_reread",
    "run_bootstrap_fast_phase",
    "run_history_chunks",
    "run_shop_cycle",
]
