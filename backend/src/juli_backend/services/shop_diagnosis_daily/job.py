"""Build and store one shop's ADR-108 diagnosis report (fast track P7-A, AC-7.1).

The daily worker job behind ``juli_backend.build_shop_diagnosis``:

1. **Resolve** the shop's own read credential with
   ``resolve_read_credential_for_shop`` under that shop's plain scope, and
   refuse anything that is not a read credential owned by the shop (same
   checks as the poll path's ``_assert_pollable_read_credential``). Decide the
   report end date: the shop's last fully-fetched analytics day, never later
   than yesterday in UTC+7. If the 60-day report for that date is already
   stored, stop (idempotent per shop and end date) -- no TikTok call.
2. **Fetch** the 60-day snapshot read-only (``fetch.fetch_snapshot``, 429
   backoff) into a temporary directory, with no database session open. With a
   ``rate_limiter`` (production), every read first takes a token from the
   poll path's Redis per-endpoint window (``pacing.RateLimitedResources``).
3. **Build** the report for both hero rankings from that one snapshot (pure
   ``shop_diagnosis`` package, no extra calls), then delete the directory:
   orders carry buyer data and are never kept.
   From the same snapshot it builds the ADR-109 d.5 metric rankings
   (``shop_diagnosis.rankings``; P8-A, AC-8.1): one table per stream ×
   clickable metric, videos only when a ``video_metrics`` callable supplies
   per-video window counts. Production passes :func:`fetch_ranking_videos`
   (the worker task), which reads the per-video last-30 / prior-30 windows
   (``video_windows``, P8-B; ≤ 2 list walks + 40 details calls) with the SAME
   rate-limited resources, in the same thread, right after the snapshot. A
   video failure is logged and only drops the two video tables; a ranking
   failure is logged and never blocks the report.
4. **Store** each report's ``to_dict()`` (aggregates only) under the shop's
   scope, replacing a row for the same (shop, end date, ranking), and each
   metric ranking the same way per (shop, end date, stream, metric).
Sandbox shop (P64, D73.3): for a shop read through its OWN ``sandbox_write``
credential, the end date is yesterday (UTC+7) whatever the analytics day, and the
shop's gold product days of the 60 days are read in step 1 (w4-r4 CL-S2: the stored
days, ``stored.load_gold_days``). When the fetched A-34 product-days are all zero,
step 3 builds GMV / SKU orders / AOV and the hero ranking from them
(``gold_source``; only the days of the shop's gold history count, D682, and a 30-day window
without one keeps the A-34 report) and the stored report says
``metrics_source = "orders"`` (else ``"analytics"``); real shops carry no such key
and are built exactly as before. A sandbox report built before this key existed is
not ``already_built``: the next run rebuilds it once.

5. **Compact + summary** (P18, D27.1/27.2): upsert the report's per-day stream
   and product counts into ``shop_daily_streams`` / ``shop_daily_products``
   (``compact.py``) and recompute the shop's Ops Tổng quan row
   (``ops_shop_daily_summary``). This build runs after the daily analytics
   pass landed new days, so both refresh once a day. Each step is logged and
   swallowed on failure: neither can fail the report.

TikTok is only ever read here: the resources come from
``ProductionReadClientFactory``, whose transport refuses non-read methods.
"""

from __future__ import annotations

import asyncio
import logging
import math
import tempfile
import time
import uuid
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from juli_backend.core.security import resolve_read_credential_for_shop
from juli_backend.database.tenant_context import with_shop_scope
from juli_backend.facts import calendar as sale_calendar
from juli_backend.integrations.tiktok import (
    ClientFactoryConfig,
    ProductionReadClientFactory,
    is_own_shop_read_capability,
    is_own_shop_sandbox_read,
)
from juli_backend.models.models import Shop, TikTokCredential
from juli_backend.repositories import (
    ShopDiagnosisReportsRepo,
    ShopIngestionStateRepo,
    ShopMetricRankingsRepo,
    utc_now_naive,
)
from juli_backend.services.shop_diagnosis import Ranking, Snapshot, build_report, load_snapshot
from juli_backend.services.shop_diagnosis.config import ShopDiagnosisConfig
from juli_backend.services.shop_diagnosis.rankings import (
    MetricRanking,
    VideoWindowCounts,
    build_rankings,
)
from juli_backend.services.shop_diagnosis.snapshot import Windows
from juli_backend.services.shop_diagnosis_daily.fetch import DAYS, fetch_snapshot, yesterday_local
from juli_backend.services.shop_diagnosis_daily.gold_source import (
    METRICS_SOURCE_ANALYTICS,
    METRICS_SOURCE_ORDERS,
    GoldWindow,
    ProductDay,
    analytics_all_zero,
    history_covers,
    load_gold_window,
    product_titles,
    snapshot_from_gold,
)
from juli_backend.services.shop_diagnosis_daily.pacing import (
    RateLimitedResources,
    SharedWindowGate,
)
from juli_backend.services.shop_diagnosis_daily.refresh import forget_report_facts
from juli_backend.services.shop_diagnosis_daily.video_windows import (
    fetch_video_windows,
    ranking_videos,
)

logger = logging.getLogger(__name__)

ResolveCredentialFn = Callable[[AsyncSession, uuid.UUID], Awaitable[TikTokCredential]]
CreateResourcesFn = Callable[[ClientFactoryConfig], Any]
SessionFactory = Callable[[], Any]
#: Per-video last-30 / prior-30 counts for the video rankings, called in the
#: fetch thread with the snapshot's own (rate-limited) resources and the loaded
#: snapshot; ``None`` (or no callable) skips the video rankings.
VideoMetricsFn = Callable[[Any, Snapshot], Sequence[VideoWindowCounts] | None]

#: Both rankings are stored; the default one decides idempotency.
RANKINGS: tuple[Ranking, ...] = (Ranking.COMBINED_60D, Ranking.LAST_30D)
DEFAULT_RANKING = Ranking.COMBINED_60D


@dataclass
class DiagnosisBuildResult:
    shop_id: uuid.UUID
    end_date: date | None = None
    built: bool = False
    skipped_reason: str | None = None
    rankings: list[str] = field(default_factory=list)
    #: ``"<stream>/<metric>"`` of every stored ADR-109 metric ranking.
    metric_rankings: list[str] = field(default_factory=list)
    new_daily_files: int = 0
    #: P18 (D27.2): compact daily rows upserted (``None`` when that write failed).
    compact_rows: int | None = None
    #: P18 (D27.1): the shop's Ops summary row was recomputed after this build.
    ops_summary: bool = False


def assert_read_credential_for(credential: TikTokCredential, shop_id: uuid.UUID) -> None:
    """Refuse a credential that is not a read credential owned by ``shop_id``.

    Capability is the authority (P61-G, D71.6): ``sandbox_write`` is not read-capable. The
    sandbox merchant's id is excluded one layer up, from the DB, by
    ``resolve_read_credential_for_shop``; no merchant id is configured here.
    """
    capability = credential.capability
    # P64 (D73.2a): the sandbox credential may read its OWN shop only.
    if not is_own_shop_read_capability(
        capability, credential_shop_id=credential.shop_id, shop_id=shop_id
    ):
        raise ValueError(
            f"shop diagnosis requires a read-capable credential; got capability {capability!r}"
        )
    merchant = credential.merchant_authorization_id
    if not merchant:
        raise ValueError("shop diagnosis requires a credential carrying a merchant id")
    if credential.shop_id != shop_id:
        raise ValueError(
            f"shop diagnosis for shop {shop_id} resolved a credential owned by {credential.shop_id}"
        )


def report_end_date(analytics_through: date | None, *, now: datetime | None = None) -> date:
    """The last fully-fetched analytics day, capped at yesterday (UTC+7)."""
    cap = yesterday_local(now)
    if analytics_through is None:
        return cap
    return min(analytics_through, cap)


def json_safe(value: Any) -> Any:
    """Replace NaN / infinity (invalid JSON, refused by Postgres) with ``None``."""
    if isinstance(value, float):
        return value if math.isfinite(value) else None
    if isinstance(value, dict):
        return {k: json_safe(v) for k, v in value.items()}
    if isinstance(value, list):
        return [json_safe(v) for v in value]
    return value


@dataclass(frozen=True)
class _Plan:
    shop_name: str
    end: date
    config: ClientFactoryConfig
    #: The rate-limit key the poll uses for this shop (``_ShopRun.shop_key``).
    shop_key: str
    #: P64 (D73.3): the sandbox shop read through its own ``sandbox_write`` credential.
    sandbox: bool = False
    #: Its gold product days of the 60 days and their catalog titles (sandbox only).
    gold_days: tuple[ProductDay, ...] = ()
    #: its gold shop days with order data (the history bounds, D682)
    gold: GoldWindow | None = None
    titles: dict[str, str] = field(default_factory=dict)
    #: gold shop days of the 60 (registry day components): the report's shop GMV (D681/D682)
    shop_days: dict[date, dict[str, Decimal | None]] = field(default_factory=dict)


async def _plan(
    session: AsyncSession,
    shop_id: uuid.UUID,
    *,
    app_key: str,
    app_secret: str,
    resolve: ResolveCredentialFn,
    now: datetime | None,
    force: bool,
) -> _Plan | str:
    """Resolve, check and date the run; a string is the reason to skip."""
    async with with_shop_scope(session, shop_id):
        credential = await resolve(session, shop_id)
        assert_read_credential_for(credential, shop_id)
        shop = await session.get(Shop, shop_id)
        if shop is None:
            raise ValueError(f"shop diagnosis: shop {shop_id} not found")
        sandbox = is_own_shop_sandbox_read(
            credential.capability, credential_shop_id=credential.shop_id, shop_id=shop_id
        )
        state = await ShopIngestionStateRepo(session).find(shop_id)
        # P64 (D73.3): a sandbox's analytics day may lag forever; its orders do not.
        through = None if sandbox else (state.analytics_through_date if state else None)
        end = report_end_date(through, now=now)
        existing = await ShopDiagnosisReportsRepo(session).find(shop_id, end, DEFAULT_RANKING)
        gold_days: tuple[ProductDay, ...] = ()
        titles: dict[str, str] = {}
        first = end - timedelta(days=DAYS - 1)
        # the shop GMV of the report (D681/D682): the gold shop days of every shop, one read
        gold = await load_gold_window(session, shop_id, first, end, products=sandbox)
        if sandbox:
            gold_days = gold.days
            titles = await product_titles(session, shop_id, (p.product_id for p in gold_days))
        shop_days = gold.shop_days([first + timedelta(days=n) for n in range(DAYS)])
        config = ClientFactoryConfig(
            app_key=app_key,
            app_secret=app_secret,
            access_token=credential.access_token,
            merchant_auth_id=str(credential.merchant_authorization_id),
            shop_cipher=credential.shop_cipher,
            credential_capability=credential.capability,
            own_shop_sandbox_read=sandbox,
        )
        shop_name = shop.shop_name or ""
        shop_key = shop.tiktok_shop_id or str(shop_id)
    # Close the read transaction before the long fetch.
    await session.commit()
    if existing is not None and not force and _still_current(existing.report, sandbox=sandbox):
        return "already_built"
    return _Plan(
        shop_name=shop_name,
        end=end,
        config=config,
        shop_key=shop_key,
        sandbox=sandbox,
        gold_days=gold_days,
        gold=gold,
        titles=titles,
        shop_days=shop_days,
    )


def _still_current(report: Any, *, sandbox: bool) -> bool:
    """A stored report that this build would not change (the idempotency check).

    P64 (D73.3): a sandbox report stored before ``metrics_source`` existed was built
    from A-34 zeros only; it is rebuilt once, then idempotent again.
    """
    if not sandbox:
        return True
    return isinstance(report, dict) and "metrics_source" in report


def fetch_ranking_videos(
    resources: Any,
    snapshot: Snapshot,
    *,
    sleep_s: float = 0.4,
    backoff_sleep: Callable[[float], Any] = time.sleep,
) -> list[VideoWindowCounts] | None:
    """Production ``video_metrics``: P8-B's per-video windows as the ranking's input.

    ``None`` when the windows were skipped for a 429 (P17): no video tables.

    ``resources`` are the snapshot fetch's own (rate-limited, read-only) ones, so
    no credential is resolved again; the call budget is ``fetch_video_windows``'
    (2 list walks + at most 20 details calls per window).
    """
    windows = fetch_video_windows(resources, snapshot, sleep_s=sleep_s, backoff_sleep=backoff_sleep)
    if windows.skipped_reason is not None:
        # P17 (D25.12): still throttled -- the video tables are skipped this
        # cycle; the other streams' tables are built and stored as usual.
        return None
    videos = ranking_videos(windows)
    logger.info(
        "shop_video_windows_fetched",
        extra={
            "end_date": snapshot.end.isoformat(),
            "basis": windows.basis,
            "calls": windows.calls,
            "videos": len(videos),
            "failed_videos": len(windows.failed_video_ids),
        },
    )
    return videos


def _metric_rankings(
    resources: Any, snapshot: Snapshot, video_metrics: VideoMetricsFn | None, shop_id: str
) -> list[MetricRanking]:
    """ADR-109 d.5 rankings from the same snapshot; a failure is logged, not raised.

    A failing video fetch (or a ranking that fails only with videos) drops the
    two video tables and keeps every other stream's.
    """
    videos: Sequence[VideoWindowCounts] | None = None
    if video_metrics is not None:
        try:
            videos = video_metrics(resources, snapshot)
        except Exception:
            logger.exception("shop_video_windows_failed", extra={"shop_id": shop_id})
    attempts = [videos, None] if videos is not None else [None]
    for attempt in attempts:
        try:
            return [
                MetricRanking(r.stream, r.metric, json_safe(r.payload))
                for r in build_rankings(snapshot, attempt)
            ]
        except Exception:
            event = "shop_metric_rankings_failed"
            if attempt is not None:
                event = "shop_video_rankings_failed"
            logger.exception(event, extra={"shop_id": shop_id})
    return []


def _report_snapshot(snapshot: Snapshot, plan: _Plan) -> tuple[str | None, Snapshot]:
    """The snapshot the report is built from, and its ``metrics_source`` (sandbox only).

    A real shop: the A-34 snapshot, no source key. The sandbox: its gold product days when
    every A-34 product-day is zero and it has any (``gold_source``), on the days of its gold
    history (D682); else A-34, also when one 30-day window holds no history day.
    The metric rankings always read the A-34 snapshot (traffic is never derived).
    """
    if not plan.sandbox:
        return None, snapshot
    if plan.gold is not None and plan.gold_days and analytics_all_zero(snapshot.daily):
        windows = Windows.ending(plan.end, ShopDiagnosisConfig().window_days)
        days = plan.gold.history(windows.all_days())
        if history_covers(days, windows.prior_days(), windows.last_days()):
            return METRICS_SOURCE_ORDERS, snapshot_from_gold(
                snapshot, plan.gold_days, plan.titles, days
            )
    return METRICS_SOURCE_ANALYTICS, snapshot


def _fetch_and_build(
    resources: Any,
    plan: _Plan,
    *,
    tmp_root: Path | None,
    fetch_kwargs: dict[str, Any],
    video_metrics: VideoMetricsFn | None = None,
    shop_id: str = "",
) -> tuple[dict[str, Any], dict[str, dict[str, Any]], list[MetricRanking]]:
    """Fetch into a temp dir, build every report and ranking, delete the dir. In a thread."""
    with tempfile.TemporaryDirectory(prefix="juli-shop-diagnosis-", dir=tmp_root) as tmp:
        folder = Path(tmp)
        meta = fetch_snapshot(resources, folder, plan.end, plan.shop_name, **fetch_kwargs)
        snapshot = load_snapshot(folder, plan.end)
        source, report_snapshot = _report_snapshot(snapshot, plan)
        reports = {
            ranking.value: json_safe(
                build_report(report_snapshot, ranking, shop_days=plan.shop_days).to_dict()
            )
            for ranking in RANKINGS
        }
        if source is not None:
            for report in reports.values():
                report["metrics_source"] = source
        metric_rankings = _metric_rankings(resources, snapshot, video_metrics, shop_id)
    return meta, reports, metric_rankings


async def build_and_store_shop_diagnosis(
    *,
    session_factory: SessionFactory,
    shop_id: uuid.UUID,
    app_key: str,
    app_secret: str,
    resolve_credential: ResolveCredentialFn | None = None,
    create_resources: CreateResourcesFn | None = None,
    now: datetime | None = None,
    force: bool = False,
    tmp_root: Path | None = None,
    sleep_s: float = 0.4,
    backoff_sleep: Callable[[float], Any] = time.sleep,
    rate_limiter: Any | None = None,
    rate_limit_sleep: Callable[[float], Any] = time.sleep,
    video_metrics: VideoMetricsFn | None = None,
) -> DiagnosisBuildResult:
    """Build the shop's report for its latest analytics day and store it. See module doc."""
    result = DiagnosisBuildResult(shop_id=shop_id)
    resolve = resolve_credential or resolve_read_credential_for_shop
    async with session_factory() as session:
        plan = await _plan(
            session,
            shop_id,
            app_key=app_key,
            app_secret=app_secret,
            resolve=resolve,
            now=now,
            force=force,
        )
    if isinstance(plan, str):
        result.skipped_reason = plan
        logger.info("shop_diagnosis_skipped", extra={"shop_id": str(shop_id), "reason": plan})
        return result
    result.end_date = plan.end
    async with session_factory() as session:
        # R1-S1: the report's sale days come from the table as read now, in this process
        await sale_calendar.refresh(session, force=True)

    build = create_resources or ProductionReadClientFactory().create_resources
    resources = build(plan.config)
    if rate_limiter is not None:
        resources = RateLimitedResources(
            resources,
            SharedWindowGate(
                rate_limiter,
                app_id=app_key,
                shop_key=plan.shop_key,
                sleep=rate_limit_sleep,
            ),
        )
    meta, reports, metric_rankings = await asyncio.to_thread(
        _fetch_and_build,
        resources,
        plan,
        tmp_root=tmp_root,
        fetch_kwargs={"sleep_s": sleep_s, "backoff_sleep": backoff_sleep},
        video_metrics=video_metrics,
        shop_id=str(shop_id),
    )
    result.new_daily_files = int(meta.get("new_daily_files") or 0)

    built_at = utc_now_naive()
    async with session_factory() as session:
        async with with_shop_scope(session, shop_id):
            repo = ShopDiagnosisReportsRepo(session)
            for ranking, report in reports.items():
                await repo.save(
                    shop_id, end_date=plan.end, ranking=ranking, report=report, built_at=built_at
                )
            rankings_repo = ShopMetricRankingsRepo(session)
            for table in metric_rankings:
                await rankings_repo.save(
                    shop_id,
                    end_date=plan.end,
                    stream=table.stream.value,
                    metric=table.metric.value,
                    ranking=table.payload,
                    built_at=built_at,
                )
        await session.commit()
    # P82: this process's B12 hook re-reads the new report's end date / source.
    forget_report_facts(shop_id)
    result.built = True
    result.rankings = list(reports)
    result.compact_rows = await _write_compact_days(
        session_factory, shop_id, list(reports.values()), built_at
    )
    result.ops_summary = await _refresh_ops_summary(session_factory, shop_id)
    result.metric_rankings = [f"{t.stream.value}/{t.metric.value}" for t in metric_rankings]
    logger.info(
        "shop_diagnosis_built",
        extra={
            "shop_id": str(shop_id),
            "end_date": plan.end.isoformat(),
            "rankings": result.rankings,
            "metric_rankings": len(result.metric_rankings),
            "new_daily_files": result.new_daily_files,
            "orders_fetch_status": (meta.get("orders_fetch") or {}).get("status"),
        },
    )
    return result


async def _write_compact_days(
    session_factory: Any, shop_id: uuid.UUID, reports: list[dict[str, Any]], built_at: datetime
) -> int | None:
    """D27.2: upsert the report's days into the compact tables. Never fails the build."""
    from juli_backend.services.shop_diagnosis_daily.compact import write_report_days

    try:
        async with session_factory() as session:
            async with with_shop_scope(session, shop_id):
                written = await write_report_days(session, shop_id, reports, written_at=built_at)
            await session.commit()
    except Exception as exc:
        logger.error(
            "shop_daily_compact_write_failed",
            extra={"shop_id": str(shop_id), "error_type": type(exc).__name__},
            exc_info=True,
        )
        return None
    return written


async def _refresh_ops_summary(session_factory: Any, shop_id: uuid.UUID) -> bool:
    """D27.1: the shop's Ops Tổng quan row, once a day after new days landed. Never fails."""
    from juli_backend.services.ops.overview import refresh_shop_summary

    try:
        async with session_factory() as session:
            await refresh_shop_summary(session, shop_id)
            await session.commit()
    except Exception as exc:
        logger.error(
            "ops_shop_summary_failed",
            extra={"shop_id": str(shop_id), "error_type": type(exc).__name__},
            exc_info=True,
        )
        return False
    return True


__all__ = [
    "DEFAULT_RANKING",
    "RANKINGS",
    "DiagnosisBuildResult",
    "VideoMetricsFn",
    "assert_read_credential_for",
    "build_and_store_shop_diagnosis",
    "fetch_ranking_videos",
    "json_safe",
    "report_end_date",
]
