"""The per-shop job chain (ETL-R2; spec G-1217-etl-two-platform v7 §6.3).

One chain per shop, started by ``shop.ingested`` (``services/ingest/events.py``) and by the nightly
catch-up (02:00 VN). A step never runs before the step it reads:

1. ``facts``: the stock read (``facts.stock_history``) from the post's raw rows, the execution
   verification of what was read back (Contract C), the Shopee title edits a product-list read
   stored (``record_title_edits``, D665), the Connector readers a read unblocks;
2. ``gold``: the gold rebuild (layer-4 ``*_metrics_daily``) of the days the posts changed
   (``materialize.after_ingest``, which bumps the read cache); the catch-up also rebuilds the
   shop's whole window (14 days Shopee, 90 days TikTok with the A-34 re-read), every night; a
   Shopee catch-up first restores the ``extra`` keys a later post wiped from the raw payloads
   (``services/ingest/extra_rederive``, t6a) and rebuilds those days;
3. ``windows``: windows and baselines (the Shopee KPI forecast of a contract shop);
4. ``bottleneck`` (ETL-B4): the bottleneck engine on the newest stored windows, 7 / 30 / 90 days,
   stored in ``bottleneck_signals`` with the stale flag the engine's own days give (Shopee: the
   newest complete gold day is 2+ days before yesterday VN, ``jobs/bottleneck_signals``; TikTok
   NULL; both platforms; logged and recorded in the context, never a stop; the Ops freshness mail
   stays its own beat);
4c. ``card_sync`` (ETL-B5): the bottleneck card sync (create / update / close / expire engine
   cards by key) on the end day ``bottleneck`` wrote, for a platform the kill switch
   ``BOTTLENECK_CARD_SYNC_PLATFORMS`` lets through (default ``shopee``; empty = nowhere). Per
   shop (D690, D853): a shop whose owner switch (``bottleneck_engine`` shop rule) is off gets
   hidden (shadow) engine cards; a switched-on shop gets visible ones; logged, never a stop;
5. ``signals``: the Shopee recommendation refresh (stale cards re-run on the new gold);
6. ``cards``: the Shopee daily cards (on a switched-on shop whose card sync ran, without the
   bottleneck path: the opportunity, listing and KOL passes, the expiry and the lifecycle sweep
   still run, D690); the TikTok card lifecycle tick;
7. ``measurement``: proposal results, the pilot learning, the impact readings (before ``alerts``:
   a card that flips executed -> measured here is out of the alert's card windows when the day is
   computed, so the chain's ready row is the day the 07:00 sender computes);
8. ``alerts``: the Shopee stock alert's day, computed through the stock_alert facade and marked
   ready (never sent: the 07:00 GMT+7 beat ``stock-alert-daily`` is the only sender);
9. ``market`` (ETL-I3, D602): the market gold (product groups, keyword demand, category price
   bands) of the days the shop's own keywords have new listing rows (Shopee; no new rows: skipped,
   nothing written; the gold is shared, so a day another shop's chain built is skipped too);
10. ``record``: one ``ops_audit_log`` row (``system_shop_chain``) with every step's time, and the
   Shopee Ops summary.

Each step is its own Celery task (``workers/tasks/shop_chain.py``) and receives the run context
the previous step returned; a step that raises ends that shop's chain (Celery runs a link only
after its parent succeeded) and logs ``type at <frames>``; no other shop's chain is touched. A
post that changed no stored value runs ``facts`` only. Run one after another, a step run twice for
the same shop-day writes no second row: gold upserts its days; windows asks the KPI job's own
"landed / unchanged" guards first; the cards run once per cycle; the proposal results and impact
readings are written only when their data advanced; ``record`` writes one row per run id. Two
runs of one shop never overlap: the event chains and the catch-up share the shop's lock
(``workers/tasks/shop_chain.py``). Every step ends by landing its read-cache bumps.
"""

from __future__ import annotations

import logging
import time
import uuid
from collections.abc import Awaitable, Callable, Sequence
from contextlib import AbstractAsyncContextManager
from datetime import UTC, date, datetime, timedelta
from typing import Any

from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession

from juli_backend.core.observability import describe_error
from juli_backend.database.tenant_context import reapply_shop_scope, with_shop_scope
from juli_backend.services.ingest.events import SHOP_INPUTS, ShopIngested

logger = logging.getLogger(__name__)

SessionFactory = Callable[[], AbstractAsyncContextManager[AsyncSession]]
StepFn = Callable[[SessionFactory, dict[str, Any], datetime], Awaitable[None]]

SHOPEE = "shopee"
TIKTOK = "tiktok"
PLATFORMS = (SHOPEE, TIKTOK)
STEPS: tuple[str, ...] = (
    "facts",
    "gold",
    "windows",
    "bottleneck",
    "card_sync",
    "signals",
    "cards",
    "measurement",
    "alerts",
    "market",
    "record",
)
MODE_EVENT = "event"
#: the nightly run of every active shop: its stranded events, then the full chain with the whole
#: gold window (the safety net for a lost event or a failed chain)
MODE_CATCHUP = "catchup"
#: the nightly run of a shop that is NOT active but still has open cards: the close rules only
#: (no data rebuild, no other step), so its cards still close (owner 2026-12-20, R1)
MODE_CLOSE_RULES = "close_rules"
RUN_ACTION = "system_shop_chain"
#: Registered tasks ETL-R2 took off the beat: their work runs as a chain step (KPI windows, reco
#: refresh, daily cards, impact reader), in the catch-up's gold step (both layer-4 rebuilds) or
#: from the catch-up (history extension, product fanout); the re-derive is manual (D482). They
#: stay registered for a manual run, so the job guards (A3 reach, dry run) keep covering them.
OFF_BEAT_JOBS = (
    "juli_backend.shopee_kpi_daily",
    "juli_backend.shopee_reco_refresh",
    "juli_backend.shopee_daily_cards",
    "juli_backend.daily_impact_reader",
    "juli_backend.shopee_layer4_rebuild",
    "juli_backend.tiktok_layer4_rebuild",
    "juli_backend.shop_history_extend",
    "juli_backend.product_history_fanout",
    "juli_backend.ingest_rederive",
    # Q187: the full TikTok card tick is the card step; the hourly beat runs the retry-only task
    "juli_backend.tiktok_card_lifecycle",
    # ETL-R5: never on a beat; the Shopee cards step backfills its shop first
    "juli_backend.decisions_backfill",
)
_VN = timedelta(hours=7)
SHOPEE_WINDOW_DAYS = 14
#: ETL-B5: the platforms whose old generator the chain can switch off. TikTok's emission runs
#: from the ingest scoring, not from this chain, so TikTok card sync is not wired (restate-exec).
CARD_SYNC_WIRED = (SHOPEE,)


class StepFailed(RuntimeError):
    """A step whose own walk reported a failure it did not raise (the chain stops here)."""


def vn_today(now: datetime) -> date:
    moment = now if now.tzinfo else now.replace(tzinfo=UTC)
    return (moment.astimezone(UTC) + _VN).date()


def _naive(moment: datetime) -> datetime:
    return moment.astimezone(UTC).replace(tzinfo=None) if moment.tzinfo else moment


def new_context(
    shop_id: uuid.UUID | str,
    platform: str,
    *,
    mode: str = MODE_EVENT,
    events: Sequence[ShopIngested] = (),
) -> dict[str, Any]:
    """The run context the chain's steps pass on (JSON: Celery's serializer)."""
    return {
        "run_id": str(uuid.uuid4()),
        "shop_id": str(shop_id),
        "platform": platform,
        "mode": mode,
        "events": [e.to_json() for e in events],
        "changed": mode != MODE_EVENT,
        "skip": False,
        "steps": {},
    }


def _events(ctx: dict[str, Any]) -> list[ShopIngested]:
    return [ShopIngested.from_json(e) for e in ctx.get("events", ())]


def _shop(ctx: dict[str, Any]) -> uuid.UUID:
    return uuid.UUID(ctx["shop_id"])


def failure_text(exc: BaseException) -> str:
    """``type=X at file:line in fn <- ...``: the type and package frames, never the message."""
    return describe_error(exc)


# -- 1. facts --------------------------------------------------------------------------------


async def _snapshot_rows(session: AsyncSession, raw_payload_id: uuid.UUID) -> list[Any]:
    """The stock rows of one stored post, from its raw copy (every declared row field is kept)."""
    from juli_backend.models.ingest import IngestRawPayload
    from juli_backend.services.ingest.schemas import ShopeeItemSnapshotRow

    raw = await session.get(IngestRawPayload, raw_payload_id)
    if raw is None:
        return []
    rows = []
    for row in (raw.payload or {}).get("rows", ()):
        try:
            rows.append(ShopeeItemSnapshotRow.model_validate(row))
        except ValueError:
            logger.warning("shop_chain_stock_row_invalid", extra={"raw_payload_id": str(raw.id)})
    return rows


#: the dataset whose stored snapshots carry the product list's titles (D665, Q261)
ITEM_SNAPSHOT = "item_snapshot"
#: ``external_changes.source`` of a title edit seen in the Shopee product list
TITLE_EDIT_SOURCE = "shopee_product_list"
_TITLE_CHUNK = 500


async def record_title_edits(
    session: AsyncSession, shop_id: uuid.UUID, raw_payload_id: uuid.UUID
) -> int:
    """D665 / Q261: each item-level snapshot this post wrote whose title differs from the item's
    snapshot before it -> one ``external_changes`` row through
    ``product_history.store.record_title_change`` (Juli's own write is labelled ``juli`` there,
    as on TikTok). A first title (no earlier title) is not an edit. Idempotent: the dedup key is
    the snapshot id. Returns the changes recorded (no commit)."""
    from juli_backend.models.platform_data import ITEM_LEVEL_VARIATION
    from juli_backend.models.shopee_profit import PlatformItemSnapshot
    from juli_backend.services.product_history.store import record_title_change

    snap = PlatformItemSnapshot
    written = list(
        (
            await session.execute(
                select(snap).where(
                    snap.shop_id == shop_id,
                    snap.raw_payload_id == raw_payload_id,
                    snap.variation_id == ITEM_LEVEL_VARIATION,
                    snap.title.is_not(None),
                )
            )
        ).scalars()
    )
    if not written:
        return 0
    captured = {row.item_id: row.captured_at for row in written}
    ids = sorted(captured)
    before: dict[str, Any] = {}
    for start in range(0, len(ids), _TITLE_CHUNK):
        earlier = await session.execute(
            select(snap)
            .where(
                snap.shop_id == shop_id,
                snap.platform == written[0].platform,
                snap.variation_id == ITEM_LEVEL_VARIATION,
                snap.item_id.in_(ids[start : start + _TITLE_CHUNK]),
                snap.captured_at < max(captured.values()),
            )
            .order_by(snap.captured_at.desc())
        )
        for row in earlier.scalars():
            if row.captured_at < captured[row.item_id]:
                before.setdefault(row.item_id, row)
    recorded = 0
    for row in written:
        previous = before.get(row.item_id)
        title = row.title
        if title is None or previous is None or previous.title in (None, title):
            continue
        change = await record_title_change(
            session,
            shop_id=shop_id,
            product_id=row.item_id,
            before=previous.title,
            after=title,
            occurred_at=row.captured_at,
            detected_at=row.captured_at,
            source=TITLE_EDIT_SOURCE,
            dedup_key=f"pis:{row.id}:title",
        )
        recorded += change is not None
    return recorded


async def apply_facts(
    session: AsyncSession, shop_id: uuid.UUID, events: Sequence[ShopIngested]
) -> None:
    """The fact-level work of the posts (no commit): stock reads, read-back verification, title
    edits (``external_changes``), the Connector readers unblocked. A verification or title-edit
    failure is logged and never stops the chain (as when the gateway ran it: the scheduled
    verification still runs)."""
    from juli_backend.facts import stock_history
    from juli_backend.services.card_events import verification
    from juli_backend.services.shopee_recommendations import connector_state

    for ev in events:
        captured = ev.captured_at or datetime.now(UTC)
        if ev.stock_snapshot and ev.raw_payload_id is not None:
            rows = await _snapshot_rows(session, ev.raw_payload_id)
            await stock_history.record(
                session, rows, {"shop_id": shop_id, "captured_at": _naive(captured)}
            )
        if ev.item_ids or ev.voucher_ids:
            try:
                async with session.begin_nested():
                    await verification.verify_objects(
                        session,
                        shop_id,
                        captured.astimezone(UTC) if captured.tzinfo else captured,
                        item_ids=ev.item_ids,
                        voucher_ids=ev.voucher_ids,
                    )
            except Exception as exc:  # an evaluator bug must never stop the chain
                logger.error(
                    "readback_verify_failed %s",
                    failure_text(exc),
                    extra={"shop_id": str(shop_id), "error_type": type(exc).__name__},
                )
        if ev.dataset == ITEM_SNAPSHOT and ev.raw_payload_id is not None:
            try:
                async with session.begin_nested():
                    await record_title_edits(session, shop_id, ev.raw_payload_id)
            except Exception as exc:  # a history bug must never stop the chain
                logger.error(
                    "title_edit_record_failed %s",
                    failure_text(exc),
                    extra={"shop_id": str(shop_id), "error_type": type(exc).__name__},
                )
        if ev.connector_read:
            await connector_state.clear_blocks_for_dataset(
                session, shop_id, ev.dataset, captured_at=_naive(captured)
            )


async def _facts(factory: SessionFactory, ctx: dict[str, Any], now: datetime) -> None:
    events = _events(ctx)
    if events:
        shop_id = _shop(ctx)
        async with factory() as session:
            async with with_shop_scope(session, shop_id):
                await apply_facts(session, shop_id, events)
                await session.commit()
    if ctx["mode"] == MODE_EVENT:
        ctx["changed"] = any(e.changed for e in events)
        ctx["skip"] = not ctx["changed"]


# -- 2. gold ---------------------------------------------------------------------------------


def _gold_key(ev: ShopIngested) -> tuple[Any, ...]:
    """The post's identity for the gold step: its order refs are NOT part of it (EG-6), they are
    merged into the one rebuild of the run."""
    return (ev.platform, ev.dataset, ev.start, ev.end)


def _hook_eligible(materialize: Any, ev: ShopIngested) -> bool:
    """Whether the post's dataset changes a stored day (as ``materialize.after_ingest`` decides)."""
    return not (
        ev.platform not in materialize.MATERIALIZED_PLATFORMS
        or ev.dataset in materialize.IGNORED_DATASETS
        or (ev.dataset.endswith("_period") and ev.dataset not in materialize.PRODUCT_AD_DATASETS)
    )


async def _post_days(
    materialize: Any,
    session: AsyncSession,
    shop_id: uuid.UUID,
    key: tuple[Any, ...],
    refs: set[str],
    rate_stale: list[date] | None,
) -> tuple[list[date], list[date] | None]:
    """The days one post wants rebuilt inline: ``after_ingest``'s day rule, unchanged (payload
    period, the days of its orders, the days built with an older fee rate; the newest
    ``HOOK_MAX_DAYS``, the older ones marked outdated). Returns them and the rate-stale days
    (read once per run)."""
    platform, _dataset, start, end = key
    cap = materialize.HOOK_MAX_DAYS
    span = materialize.days_between(start, end)
    days = span[-cap:]
    if platform == TIKTOK and len(span) > cap:
        await materialize.mark_outdated(session, shop_id, span[:-cap])
    if refs:
        wanted = set(days) | set(await materialize.order_days(session, shop_id, sorted(refs)))
        if rate_stale is None:
            rate_stale = list(await materialize.rate_stale_days(session, shop_id))
        wanted |= set(rate_stale)
        ordered = sorted(wanted)
        days = ordered[-cap:]
        await materialize.mark_outdated(session, shop_id, ordered[:-cap])
    return days, rate_stale


async def apply_gold(
    session: AsyncSession,
    shop_id: uuid.UUID,
    events: Sequence[ShopIngested],
    rebuilt: set[date] | None = None,
) -> int:
    """Rebuild the gold days the posts changed, ONE ``rebuild_days`` call for the whole run
    (EG-6; no commit): each distinct post (platform, dataset, period; its order refs merged)
    wants the days ``after_ingest`` would give it, and the union of those days is rebuilt once.
    A failed rebuild is logged, its days are marked outdated for the daily rebuild, and nothing
    is rebuilt (as ``after_ingest``: the ingest never fails because a derived table did).
    ``after_ingest`` bumps the shop's read cache after the commit. Returns the posts' gold runs
    made (0 or 1); ``rebuilt`` (ETL-B18) collects the days rebuilt, for the windows step."""
    from juli_backend.services.shopee_analytics import funnel_check, loaders, materialize

    groups: dict[tuple[Any, ...], set[str]] = {}
    eligible: set[tuple[Any, ...]] = set()
    for ev in events:
        if not ev.changed or ev.dataset == SHOP_INPUTS:
            continue
        key = _gold_key(ev)
        refs = groups.setdefault(key, set())
        refs.update(ev.order_refs)
        if _hook_eligible(materialize, ev):
            eligible.add(key)
    if not groups:
        return 0
    materialize.bump_after_commit(session, shop_id)  # every dataset, as after_ingest did
    if not eligible:
        return 1
    cap = materialize.HOOK_MAX_DAYS
    fallback = sorted({d for k in eligible for d in materialize.days_between(k[2], k[3])[-cap:]})
    union: set[date] = set()
    try:
        # EG-8a: the rate-stale days and the rebuild learn the shop's fees once. Inline, not a
        # helper: the architecture map follows JOB_DEPTH calls from the beat to the table sites
        with loaders.fee_learning_scope():
            async with session.begin_nested():
                rate_stale: list[date] | None = None
                for key in sorted(eligible, key=lambda k: (k[2], k[3], k[0], k[1])):
                    days, rate_stale = await _post_days(
                        materialize, session, shop_id, key, groups[key], rate_stale
                    )
                    union.update(days)
            async with session.begin_nested():
                await materialize.rebuild_days(session, shop_id, sorted(union))
    except (
        SQLAlchemyError,
        RuntimeError,
        ArithmeticError,
        LookupError,
        TypeError,
        ValueError,
    ) as exc:
        logger.error(
            "shop_chain_gold_rebuild_failed %s",
            failure_text(exc),
            extra={"shop_id": str(shop_id), "error_type": type(exc).__name__, "days": len(union)},
        )
        await materialize.mark_failed(session, shop_id, sorted(union | set(fallback)))
        return 1
    await funnel_check.check_days(session, shop_id, sorted(union))  # logs only, never raises
    if rebuilt is not None:
        rebuilt.update(union)
    return 1


async def _gold(factory: SessionFactory, ctx: dict[str, Any], now: datetime) -> None:
    from juli_backend.services.kpi_cache import data_version

    shop_id = _shop(ctx)
    # ETL-B18: the windows step's changed days: the days the posts rebuilt and, in a catch-up,
    # every gold day built from here on (wall clock: ``built_at`` is stamped with it)
    ctx["gold_started_at"] = datetime.now(UTC).isoformat()
    if ctx.get("events"):
        rebuilt: set[date] = set()
        async with factory() as session:
            async with with_shop_scope(session, shop_id):
                await apply_gold(session, shop_id, _events(ctx), rebuilt)
                await session.commit()
        ctx["gold_days"] = sorted(d.isoformat() for d in rebuilt)
    if ctx["mode"] == MODE_CATCHUP:
        if ctx["platform"] == SHOPEE:
            # t6a (S1 ruling 2026-12-30): the ``extra`` keys a later post wiped come back from
            # the raw payloads first (their days rebuilt inside), so the window rebuild reads them
            from juli_backend.services.ingest import extra_rederive

            # S1 (D684): the first real heal writes to prod, so it runs only once the owner
            # turns ``EXTRA_REDERIVE_ENABLED`` on; off, the catch-up is exactly base's
            if extra_rederive.enabled():
                restored = await extra_rederive.run_shop(factory, shop_id, now=now)
            else:
                logger.info("rederive: off (awaiting owner approval)")
                restored = extra_rederive.RederiveResult()
            if restored.days:
                await _rebuild_restored(factory, shop_id, sorted(restored.days))
                days = set(ctx.get("gold_days", [])) | {d.isoformat() for d in restored.days}
                ctx["gold_days"] = sorted(days)
            await _shopee_catchup_gold(factory, shop_id, now=now)
        else:
            from juli_backend.workers.tasks.shop_ingestion import layer4_rebuild_one

            await layer4_rebuild_one(factory, shop_id, full=True, now=now)
    await data_version.flush_pending()


async def _rebuild_restored(factory: SessionFactory, shop_id: uuid.UUID, days: list[date]) -> None:
    """t6a: the gold rebuild of the days the extra re-derive restored (some lie before the 14-day
    window). A failed rebuild is logged and its days marked outdated for the outdated rebuild
    (as ``apply_gold``); the restore is already committed."""
    from juli_backend.services.shopee_analytics import materialize

    async with factory() as session:
        async with with_shop_scope(session, shop_id):
            try:
                async with session.begin_nested():
                    await materialize.rebuild_days(session, shop_id, days)
            except (
                SQLAlchemyError,
                RuntimeError,
                ArithmeticError,
                LookupError,
                TypeError,
                ValueError,
            ) as exc:
                logger.error(
                    "shop_chain_rederive_rebuild_failed %s",
                    failure_text(exc),
                    extra={"shop_id": str(shop_id), "error_type": type(exc).__name__},
                )
                await materialize.mark_failed(session, shop_id, days)
            await session.commit()


async def _shopee_catchup_gold(
    factory: SessionFactory, shop_id: uuid.UUID, *, now: datetime
) -> None:
    """The keyword roles a seed is missing (every night, every shop: no post needed), then the
    shop's whole 14-day window (a day whose event was lost is rebuilt here)."""
    from juli_backend.services.shop_keywords import roles
    from juli_backend.services.shopee_analytics import nightly

    async with factory() as session:
        async with with_shop_scope(session, shop_id):
            await roles.assign_missing(session, shop_id, SHOPEE, now=_naive(now))
            await session.commit()

    async def just_this_shop(_session: Any) -> list[uuid.UUID]:
        return [shop_id]

    report = await nightly.run_shopee_rebuild(
        factory, today=vn_today(now), days=SHOPEE_WINDOW_DAYS, enumerate_fn=just_this_shop
    )
    if report.failed:
        raise StepFailed("shopee gold rebuild failed")


# -- 3. windows and baselines ----------------------------------------------------------------


async def _metric_windows(factory: SessionFactory, ctx: dict[str, Any]) -> None:
    """ETL-B18 (shadow): the L3 windows and baselines of the days gold rebuilt, both platforms.
    Logged and never raised: a failure must not stop the chain's later steps (G-NOBLOCK)."""
    from juli_backend.jobs import metric_windows

    shop_id = _shop(ctx)
    try:
        async with factory() as session:
            async with with_shop_scope(session, shop_id):
                days = {date.fromisoformat(d) for d in ctx.get("gold_days", ())}
                if ctx["mode"] == MODE_CATCHUP and ctx.get("gold_started_at"):
                    since = datetime.fromisoformat(ctx["gold_started_at"])
                    days.update(await metric_windows.rebuilt_since(session, shop_id, since))
                # ETL-B3: rows of an older windows version are rebuilt in full first (automatic)
                report = await metric_windows.update_shop(session, shop_id, ctx["platform"], days)
                if report is None:
                    return
                await session.commit()
        ctx["windows"] = report.as_json()
    except Exception as exc:  # type + frames only: a message can carry client values
        logger.error(
            "shop_chain_metric_windows_failed %s",
            failure_text(exc),
            extra={"shop_id": str(shop_id), "error_type": type(exc).__name__},
        )


async def _agent_tables(factory: SessionFactory, ctx: dict[str, Any]) -> None:
    """ETL-G4: the five agent tables of the days gold rebuilt (the same days as the metric
    windows), both platforms. Logged and never raised (G-NOBLOCK): no later step reads them."""
    from juli_backend.domains.agent_tables import writer
    from juli_backend.jobs import metric_windows
    from juli_backend.services.shopee_analytics.agent_lines import load_agent_lines

    shop_id = _shop(ctx)
    try:
        async with factory() as session:
            async with with_shop_scope(session, shop_id):
                days = {date.fromisoformat(d) for d in ctx.get("gold_days", ())}
                if ctx["mode"] == MODE_CATCHUP and ctx.get("gold_started_at"):
                    since = datetime.fromisoformat(ctx["gold_started_at"])
                    days.update(await metric_windows.rebuilt_since(session, shop_id, since))
                if not days:
                    return
                lines = await load_agent_lines(session, shop_id, ctx["platform"], sorted(days))
                report = await writer.write_days(session, shop_id, ctx["platform"], days, lines)
                await session.commit()
        ctx["agent_tables"] = report.as_json()
    except Exception as exc:  # type + frames only: a message can carry client values
        logger.error(
            "shop_chain_agent_tables_failed %s",
            failure_text(exc),
            extra={"shop_id": str(shop_id), "error_type": type(exc).__name__},
        )


async def _windows(factory: SessionFactory, ctx: dict[str, Any], now: datetime) -> None:
    await _metric_windows(factory, ctx)
    await _agent_tables(factory, ctx)
    if ctx["platform"] != SHOPEE:
        return
    from juli_backend.services import shopee_kpi_daily
    from juli_backend.services.shopee_kpi import job

    shop_id = _shop(ctx)
    async with factory() as session:
        if shop_id not in await shopee_kpi_daily.contract_shop_ids(session):
            return
        try:  # a refusal (no contract / metrics / measure start, bad terms) is an answer
            if not await shopee_kpi_daily.landed_since_last_run(session, shop_id):
                return
            if await shopee_kpi_daily.inputs_unchanged(session, shop_id):
                return
            await job.run_shop_kpi(session, shop_id, now=_naive(now))
        except shopee_kpi_daily.REFUSALS as exc:  # never a stop: signals, cards ... still run
            logger.info(
                "shop_chain_kpi_refused",
                extra={"shop_id": str(shop_id), "reason": type(exc).__name__},
            )
            return
        await session.commit()


# -- 4b. bottleneck --------------------------------------------------------------------------


async def _bottleneck(factory: SessionFactory, ctx: dict[str, Any], now: datetime) -> None:
    """ETL-B4: per window, run the engine on the newest stored end day not after yesterday (VN;
    Shopee: not after the shop's newest complete day unless stale) and replace its rows in
    ``bottleneck_signals`` (one transaction per window). The end day and ``stale`` are decided by
    ``bottleneck_signals.write_newest`` from the shop's own gold days when this step asks for it
    (Shopee), NULL for TikTok. A failed window is logged (type and frames only) and recorded in
    ``ctx["bottleneck"]``; it never stops the chain (G-NOBLOCK)."""
    from juli_backend.jobs import bottleneck_signals
    from juli_backend.models.metric_windows import WINDOW_SIZES

    shop_id = _shop(ctx)
    started = time.perf_counter()
    yesterday = vn_today(now) - timedelta(days=1)
    out: dict[str, Any] = {}
    for n in WINDOW_SIZES:
        try:
            async with factory() as session:
                async with with_shop_scope(session, shop_id):
                    wrote = await bottleneck_signals.write_newest(
                        session,
                        shop_id,
                        ctx["platform"],
                        n,
                        yesterday=yesterday,
                        check_tail=ctx["platform"] == SHOPEE,
                    )
                    if wrote is not None:
                        await session.commit()
            out[str(n)] = None if wrote is None else wrote.as_json()
        except Exception as exc:  # type + frames only: a message can carry client values
            out[str(n)] = {"failed": type(exc).__name__}
            logger.error(
                "shop_chain_bottleneck_failed %s",
                failure_text(exc),
                extra={"shop_id": str(shop_id), "window_days": n, "error_type": type(exc).__name__},
            )
    out["seconds"] = round(time.perf_counter() - started, 3)
    ctx["bottleneck"] = out


# -- 4c. card sync ---------------------------------------------------------------------------


async def _card_sync(factory: SessionFactory, ctx: dict[str, Any], now: datetime) -> None:
    """ETL-B5: card sync on the end day ``bottleneck`` wrote for the shop's Settings window
    (``jobs/card_sync``), one transaction, when the kill switch lets the platform through.

    The switch is per shop (D690, D853, verify F1): the owner's ``bottleneck_engine`` shop rule
    (``shop_rules.bottleneck_engine_on``; off with no row, only the Ops route sets it), read ONCE
    per chain run, in its own session, before card sync decides anything. NOT the ETL-R5
    ``decision_read_switches`` (the backfill sets that itself). Off = shadow cards, and
    ``ctx["engine_cards_visible"]`` False keeps the ``cards`` step's old generation whole. On =
    visible cards, and True drops that generation's bottleneck path for this shop only, also
    when the sync then fails (the engine owns the shop's bottleneck cards; a failed day moves
    none and makes no old one). A failed switch read is OFF (logged
    ``card_sync_switch_read_failed``, type only). A failure is logged (type and frames only) and
    recorded; it never stops the chain (G-NOBLOCK)."""
    from juli_backend.core.config import card_sync_on

    platform = ctx["platform"]
    if not card_sync_on(platform):
        return
    shop_id = _shop(ctx)
    if platform not in CARD_SYNC_WIRED:
        logger.warning(
            "card_sync_platform_not_wired", extra={"shop_id": str(shop_id), "platform": platform}
        )
        return
    from juli_backend.jobs import card_sync

    switched = await _engine_switch(factory, shop_id)
    ctx["engine_cards_visible"] = switched
    try:
        async with factory() as session:
            async with with_shop_scope(session, shop_id):
                counts = await card_sync.run_shop(
                    session,
                    shop_id,
                    platform,
                    written=ctx.get("bottleneck") or {},
                    now=_naive(now),
                    switched=switched,
                )
                await session.commit()
    except Exception as exc:  # type + frames only: a message can carry client values
        ctx["card_sync"] = {"failed": type(exc).__name__}
        logger.error(
            "shop_chain_card_sync_failed %s",
            failure_text(exc),
            extra={"shop_id": str(shop_id), "error_type": type(exc).__name__},
        )
        return
    ctx["card_sync"] = counts.as_json()
    # prefixed: ``created`` is a LogRecord attribute and may not be overwritten
    counted = {f"card_sync_{k}": v for k, v in ctx["card_sync"].items()}
    logger.info("card_sync_done", extra={"shop_id": str(shop_id), **counted})


async def _engine_switch(factory: SessionFactory, shop_id: uuid.UUID) -> bool:
    """The owner's per-shop switch (D853); a failed read is OFF (logged, type only)."""
    from juli_backend.services.shop_rules import rules as shop_rules

    try:
        async with factory() as session:
            async with with_shop_scope(session, shop_id):
                return await shop_rules.bottleneck_engine_on(session, shop_id)
    except Exception as exc:  # type + frames only: a message can carry client values
        logger.error(
            "card_sync_switch_read_failed %s",
            failure_text(exc),
            extra={"shop_id": str(shop_id), "error_type": type(exc).__name__},
        )
        return False


# -- 5. signals, 6. cards --------------------------------------------------------------------


async def _signals(factory: SessionFactory, ctx: dict[str, Any], now: datetime) -> None:
    if ctx["platform"] != SHOPEE:
        return
    from juli_backend.services.shopee_reco_refresh import refresh_one

    await refresh_one(factory, _shop(ctx), "shop_chain", now=_naive(now))


async def _cards(factory: SessionFactory, ctx: dict[str, Any], now: datetime) -> None:
    shop_id = _shop(ctx)
    if ctx["platform"] == SHOPEE:
        from juli_backend.domains.decisions import facade as decisions
        from juli_backend.services.shopee_recommendations import daily_generation

        try:  # ETL-R5: the shop's old cards into decision_cards; a failure keeps the legacy read
            await decisions.jobs.run_shop(factory, shop_id)
        except Exception as exc:
            logger.error(
                "shop_chain_decisions_backfill_failed %s",
                failure_text(exc),
                extra={"shop_id": str(shop_id), "error_type": type(exc).__name__},
            )
        # ETL-B5 / D690: a switched-on shop's bottleneck cards are the engine's (``card_sync``);
        # its other passes, the expiry and the lifecycle sweep run as before
        await daily_generation.run_one(
            factory,
            shop_id,
            "shop_chain",
            now=_naive(now),
            bottleneck=not ctx.get("engine_cards_visible"),
        )
    else:
        from juli_backend.workers.tasks.tiktok_card_lifecycle import run_shop

        await run_shop(factory, shop_id, now=_naive(now))


# -- 7. measurement --------------------------------------------------------------------------


async def _measurement(factory: SessionFactory, ctx: dict[str, Any], now: datetime) -> None:
    from juli_backend.workers.impact_reader.pipeline import run_daily_impact_reader

    shop_id = _shop(ctx)
    moment = _naive(now)
    if ctx["platform"] == SHOPEE:
        from juli_backend.services.shop_proposals.measurement import measure_shop_proposals

        async with factory() as session:
            await measure_shop_proposals(session, shop_id, now=moment)
            await session.commit()
        await _learning(factory, shop_id, moment)
    async with factory() as session:
        await run_daily_impact_reader(session, vn_today(now), shop_id=shop_id)
        await session.commit()


async def _learning(factory: SessionFactory, shop_id: uuid.UUID, moment: datetime) -> None:
    """The pilot shop's learning (calibration rows recomputed in place), then the stored days an
    older rule built (Decision #39)."""
    from juli_backend.services.shopee_reco_learning_daily import pilot_shop_ids
    from juli_backend.services.shopee_recommendations import measure

    async with factory() as session:
        pilots = await pilot_shop_ids(session)
    async with factory() as session:
        async with with_shop_scope(session, shop_id):
            if shop_id in pilots:

                async def checkpoint() -> None:
                    await session.commit()
                    await reapply_shop_scope(session, shop_id)

                await measure.run_learning(session, shop_id, now=moment, checkpoint=checkpoint)
            await measure.rebuild_outdated_isolated(session, shop_id, None)
            await session.commit()


# -- 8. alerts -------------------------------------------------------------------------------


async def _alerts(factory: SessionFactory, ctx: dict[str, Any], now: datetime) -> None:
    """Compute the shop's stock alert day (Shopee; a shop with the e-mail off does nothing) and
    mark it ready. It sends nothing: ``stock-alert-daily`` at 07:00 GMT+7 is the only sender and
    computes the day itself for a shop this step did not reach."""
    if ctx["platform"] != SHOPEE:
        return
    from juli_backend.domains.stock_alert import facade as stock_alert

    shop_id = _shop(ctx)
    moment = _naive(now)
    try:  # a failed compute is logged, never a stop: market and record still run
        async with factory() as session:
            async with with_shop_scope(session, shop_id):
                day = await stock_alert.day.compute_day(session, shop_id, now=moment)
                await session.commit()
        if not day.sends:
            return
        async with factory() as session:
            if await stock_alert.day.ready_today(session, shop_id, day.day):
                return  # one mark per shop per GMT+7 day
            await stock_alert.day.mark_ready(session, shop_id, day, at=moment)
            await session.commit()
    except Exception as exc:  # type + frames only: a message can carry client values
        logger.error(
            "shop_chain_alerts_failed %s",
            failure_text(exc),
            extra={"shop_id": str(shop_id), "error_type": type(exc).__name__},
        )


# -- 9. market -------------------------------------------------------------------------------


async def _market(factory: SessionFactory, ctx: dict[str, Any], now: datetime) -> None:
    """ETL-I3: rebuild the market gold of the days the shop's kept seed keywords (Q1) have new
    listing rows, and (SCA-M1, D671 Q6) the days with new shared Cạnh Tranh facts: those run for
    every Shopee shop, with no seed or with ``market.enabled`` false too (C10). The seeds are read
    in the shop's scope; the shared gold is written as ``juli_ops`` by its one writer
    (``features/market`` ``market_gold``). Skipped: one log line."""
    if ctx["platform"] != SHOPEE:
        return
    from juli_backend.features.market.facade import market_gold
    from juli_backend.services.ingest import market as market_search

    shop_id = _shop(ctx)
    async with factory() as session:
        async with with_shop_scope(session, shop_id):
            keywords = await market_search.allowed_keywords(session, shop_id)
        run = await market_gold.run_for_keywords(
            session, keywords, platform=ctx["platform"], now=_naive(now), competitors=True
        )
        if not run.skipped:
            await session.commit()
    ctx["market"] = run.as_json()
    if run.skipped:
        logger.info(
            "shop_chain_market_skipped",
            extra={"shop_id": str(shop_id), "reason": "no_new_input", "keywords": len(keywords)},
        )
        return
    logger.info(
        "shop_chain_market_built",
        extra={
            "shop_id": str(shop_id),
            "days": len(run.days),
            "groups": run.groups,
            "no_category": run.no_category,
            "seconds": round(run.seconds, 3),
        },
    )


# -- 10. record ------------------------------------------------------------------------------


async def _record(factory: SessionFactory, ctx: dict[str, Any], now: datetime) -> None:
    from juli_backend.services.ops import audit

    shop_id = _shop(ctx)
    ctx["steps"]["record"] = _naive(now).isoformat()
    async with factory() as session:
        if await _run_recorded(session, shop_id, ctx["run_id"]):
            return  # a retried record step: the run already has its row
        await audit.record(
            session,
            audit.SYSTEM_ACTOR,
            RUN_ACTION,
            shop_id=shop_id,
            after={
                "run_id": ctx["run_id"],
                "platform": ctx["platform"],
                "mode": ctx["mode"],
                "steps": ctx["steps"],
            },
            at=_naive(now),
        )
        await session.commit()
    if ctx["platform"] == SHOPEE:
        await _ops_summary(factory, shop_id)


async def _run_recorded(session: AsyncSession, shop_id: uuid.UUID, run_id: str) -> bool:
    from juli_backend.core.ops_access import ops_role
    from juli_backend.models.ops import OpsAuditLog

    async with ops_role(session):
        found = await session.scalar(
            select(OpsAuditLog.id)
            .where(
                OpsAuditLog.shop_id == shop_id,
                OpsAuditLog.action == RUN_ACTION,
                OpsAuditLog.after["run_id"].as_string() == run_id,
            )
            .limit(1)
        )
    return found is not None


async def _ops_summary(factory: SessionFactory, shop_id: uuid.UUID) -> None:
    """D10: the shop's Ops Tổng quan row; logged, never a chain failure."""
    from juli_backend.services.ops import overview

    try:
        async with factory() as session:
            await overview.refresh_shop_summary(session, shop_id)
            await session.commit()
    except Exception as exc:
        logger.error(
            "shop_chain_ops_summary_failed %s",
            failure_text(exc),
            extra={"shop_id": str(shop_id), "error_type": type(exc).__name__},
        )


STEP_FNS: dict[str, StepFn] = {
    "facts": _facts,
    "gold": _gold,
    "windows": _windows,
    "bottleneck": _bottleneck,
    "card_sync": _card_sync,
    "signals": _signals,
    "cards": _cards,
    "measurement": _measurement,
    "alerts": _alerts,
    "market": _market,
    "record": _record,
}


async def run_step(
    name: str,
    factory: SessionFactory,
    ctx: dict[str, Any],
    *,
    now: datetime | None = None,
    step_fns: dict[str, StepFn] | None = None,
) -> dict[str, Any]:
    """Run one step on the context and return it. A skipped run (a post that changed nothing)
    passes through. Raises what the step raised, after logging its type and frames only."""
    if ctx.get("skip"):
        return ctx
    from juli_backend.services.kpi_cache import data_version

    moment = now or datetime.now(UTC)
    fns = step_fns or STEP_FNS
    try:
        await fns[name](factory, ctx, moment)
        await data_version.flush_pending()  # land this step's cache bumps before it ends
    except Exception as exc:  # type + frames only: a message can carry client values
        logger.error(
            "shop_chain_step_failed %s",
            failure_text(exc),
            extra={
                "shop_id": ctx["shop_id"],
                "platform": ctx["platform"],
                "step": name,
                "run_id": ctx["run_id"],
                "error_type": type(exc).__name__,
            },
        )
        raise
    ctx["steps"].setdefault(name, _naive(moment).isoformat())
    return ctx


async def run_inline(
    factory: SessionFactory,
    ctx: dict[str, Any],
    *,
    now_fn: Callable[[], datetime] | None = None,
    step_fns: dict[str, StepFn] | None = None,
) -> dict[str, Any]:
    """The chain's steps in order in this process (the order the Celery chain runs them)."""
    for name in STEPS:
        ctx = await run_step(
            name, factory, ctx, now=now_fn() if now_fn else None, step_fns=step_fns
        )
    return ctx


# -- shops and the catch-up ------------------------------------------------------------------


async def chain_shops(session: AsyncSession) -> list[tuple[uuid.UUID, str]]:
    """Every active Shopee / TikTok shop, through the Ops listing (a SECURITY DEFINER function:
    the worker role runs with RLS on and sees no shop outside a shop scope)."""
    from juli_backend.services.ops.overview import list_shops

    listed = await list_shops(session)
    return sorted(
        ((s.shop_id, s.platform) for s in listed if s.is_active and s.platform in PLATFORMS),
        key=lambda pair: str(pair[0]),
    )


async def _has_open_cards(session: AsyncSession, shop_id: uuid.UUID, platform: str) -> bool:
    """True when a close rule still has a card to move: a TikTok approved card with no close, a
    Shopee card waiting for an answer (expiry) or an approved / executed / measured one not yet
    closed (the sweep). Read-only, in the shop's scope."""
    async with with_shop_scope(session, shop_id):
        if platform == TIKTOK:
            from juli_backend.services.tiktok_cards import store as tiktok_store

            cards = await tiktok_store.lifecycle_cards(session, shop_id)
            return any(not _closed(tiktok_store.meta_of(c)) for c in cards)
        from juli_backend.models.shop_proposals import STATUS_SENT
        from juli_backend.services.shop_proposals.lifecycle_sweep import LIFECYCLE_STATUSES
        from juli_backend.services.shopee_recommendations import store

        rows = await store.list_cards(session, shop_id, statuses=[STATUS_SENT, *LIFECYCLE_STATUSES])
        metas = await store.card_metas(session, shop_id, [p.id for p, _ in rows])
        return any(p.status == STATUS_SENT or not _closed(metas.get(p.id)) for p, _ in rows)


def _closed(meta: dict[str, Any] | None) -> bool:
    return bool(((meta or {}).get("lifecycle") or {}).get("closed_at"))


async def catchup_plan(session: AsyncSession, *, now: datetime) -> list[tuple[uuid.UUID, str, str]]:
    """``(shop, platform, mode)`` for the nightly catch-up: the full chain, with the whole gold
    window, for EVERY active shop, whether or not it ran in the day (few shops; a run in the day
    proves nothing about an event lost after it); then, for each shop that is not active but
    still has open cards, the close rules only (``MODE_CLOSE_RULES``). ``now`` is the catch-up's
    time (kept for the callers' signature)."""
    from juli_backend.services.ops.overview import list_shops

    plan = [(shop, platform, MODE_CATCHUP) for shop, platform in await chain_shops(session)]
    inactive = sorted(
        (
            (s.shop_id, s.platform)
            for s in await list_shops(session)
            if not s.is_active and s.platform in PLATFORMS
        ),
        key=lambda pair: str(pair[0]),
    )
    for shop_id, platform in inactive:
        try:
            async with session.begin_nested():  # a failed check never poisons the session
                has_open = await _has_open_cards(session, shop_id, platform)
        except Exception as exc:  # one shop never cancels the nightly plan
            logger.error(
                "shop_chain_close_rules_check_failed %s",
                failure_text(exc),
                extra={"shop_id": str(shop_id), "error_type": type(exc).__name__},
            )
            continue
        if has_open:
            plan.append((shop_id, platform, MODE_CLOSE_RULES))
    return plan


async def run_close_rules(
    factory: SessionFactory, shop_id: uuid.UUID, platform: str, *, now: datetime
) -> None:
    """The close rules of one shop and nothing else (R1): TikTok, the sweep (quá hạn, không kết
    luận, the overdue close) and the stored API fields; Shopee, the 7-day card expiry and the
    lifecycle sweep. Committed; raises what failed (the caller logs the type and goes on)."""
    moment = _naive(now)
    async with factory() as session:
        async with with_shop_scope(session, shop_id):
            if platform == TIKTOK:
                from juli_backend.services.tiktok_cards import jobs

                await jobs.sweep(session, shop_id, now=moment)
                await jobs.refresh_fields(session, shop_id, now=moment)
            else:
                from juli_backend.services.shop_proposals import lifecycle_sweep
                from juli_backend.services.shopee_recommendations import service

                await service.expire_old(session, shop_id, now=moment)
                await lifecycle_sweep.sweep(session, shop_id, now=moment)
            await session.commit()
    await _flush_bumps()


async def _flush_bumps() -> None:
    from juli_backend.services.kpi_cache import data_version

    await data_version.flush_pending()


__all__ = [
    "CARD_SYNC_WIRED",
    "OFF_BEAT_JOBS",
    "MODE_CATCHUP",
    "MODE_CLOSE_RULES",
    "MODE_EVENT",
    "RUN_ACTION",
    "STEPS",
    "STEP_FNS",
    "StepFailed",
    "apply_facts",
    "apply_gold",
    "catchup_plan",
    "chain_shops",
    "new_context",
    "run_close_rules",
    "run_inline",
    "run_step",
    "vn_today",
]
