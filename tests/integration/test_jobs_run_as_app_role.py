"""Every registered job and backfill reaches both seeded tenants as `juli_app` (W49 A3, G2).

The 2026-11-25 outage (#2367, reverted): a backfill listed shops with a plain
`select(Shop.id)` outside any shop scope. Under RLS, as the runtime role, that query sees no
rows. The backfill finished "green" with `shops: 0` and nothing was ever rebuilt. The suite
ran it as the table owner, which RLS exempts, so nothing failed before the deploy.

This module runs each job's own entry point (or, for the vendor-bound fan-outs, its shop
enumeration step) as `juli_app` with RLS on, against 2 Shopee + 2 TikTok tenants, and fails
when the job does not reach both tenants of the platform it serves.

THE LIST COMES FROM CODE. `discover_jobs()` reads the Celery beat schedule, the `worker_ready`
receivers and every registered task whose name contains "backfill". A discovered job that has
neither an adapter in `ADAPTERS` nor a reason in `EXEMPT` fails `test_every_registered_job_is_
classified`, so a new beat entry or backfill cannot ship unchecked. That test needs no database.

"REACHED" is measured, not reported. A job reaches a tenant when it enters that shop's scope
(every `set_config('app.current_shop_id', ...)` on the app-role factory is recorded, see
`tests/integration/conftest.py::AppRoleFactory`), or, for the enumeration-only fan-outs, when
the enumeration returns that shop. A job's returned counters are not trusted.
"""

from __future__ import annotations

import importlib
import os
import uuid
import weakref
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from typing import Any

import pytest
from sqlalchemy import select, text

requires_postgres = pytest.mark.skipif(
    not os.environ.get("DATABASE_URL", "").strip().startswith("postgresql"),
    reason="DATABASE_URL is not set to a Postgres instance",
)

# The first test pays the module's isolated migrate-to-head (about 30-60 s locally).
pytestmark = pytest.mark.timeout(300)

BOTH = ("tiktok", "shopee")


@dataclass(frozen=True)
class Ctx:
    factory: Any  # tests.integration.conftest.AppRoleFactory
    owner_engine: Any
    tenants: dict[str, tuple[Any, Any]]


Adapter = Callable[[Ctx], Awaitable[set[uuid.UUID]]]


# --------------------------------------------------------------------------------------
# Discovery (from code)
# --------------------------------------------------------------------------------------
def discover_jobs() -> set[str]:
    """Beat tasks, `worker_ready` receivers and `*backfill*` tasks, by name."""
    from celery.signals import worker_ready

    from juli_backend.workers.celery_app import celery_app

    importlib.import_module("juli_backend.workers.tasks")  # registers every task module
    from juli_backend.workers.shop_chain import OFF_BEAT_JOBS

    names = {entry["task"] for entry in celery_app.conf.beat_schedule.values()}
    # ETL-R2: jobs off the beat whose work the shop chain runs (still registered, still guarded)
    names |= {name for name in OFF_BEAT_JOBS if name in celery_app.tasks}
    names |= {
        name for name in celery_app.tasks if name.startswith("juli_backend.") and "backfill" in name
    }
    for _key, receiver in worker_ready.receivers:
        fn = receiver() if isinstance(receiver, weakref.ReferenceType) else receiver
        module = getattr(fn, "__module__", "") or ""
        if fn is not None and module.startswith("juli_backend."):
            names.add(f"worker_ready:{module}.{fn.__name__}")
    return names


# --------------------------------------------------------------------------------------
# Adapters: the job's own entry point (run) or its enumeration step (enumerate)
# --------------------------------------------------------------------------------------
def _now() -> datetime:
    return datetime.now(UTC).replace(tzinfo=None)


async def _pollable(ctx: Ctx) -> set[uuid.UUID]:
    """Enumeration step of the TikTok fan-outs (vendor-bound after it): the default
    `enumerate_fn` of `shop_ingestion.run_*_fanout` and `product_history.run_fanout`."""
    from juli_backend.workers.services.polling.ingestion import enumerate_pollable_shops

    async with ctx.factory() as session:
        return {shop.shop_id for shop in await enumerate_pollable_shops(session)}


async def _card_events_fanout(ctx: Ctx) -> set[uuid.UUID]:
    from juli_backend.workers.tasks import card_events_backfill

    queued: list[str] = []
    async with ctx.factory() as session:
        await card_events_backfill.run_fanout(session, enqueue=queued.append)
    return {uuid.UUID(s) for s in queued}


async def _reaper(ctx: Ctx) -> set[uuid.UUID]:
    from juli_backend.workers.tasks import reaper

    async with ctx.factory() as session:
        await reaper.reap_workflow_runs(
            session, now=datetime.now(UTC), has_live_task=lambda _r: False
        )
        await session.commit()
    return ctx.factory.scoped


async def _impact_reader(ctx: Ctx) -> set[uuid.UUID]:
    from juli_backend.workers.impact_reader.pipeline import run_daily_impact_reader

    async with ctx.factory() as session:
        await run_daily_impact_reader(session, datetime.now(UTC).date())
        await session.commit()
    return ctx.factory.scoped


async def _credential_refresh(ctx: Ctx) -> set[uuid.UUID]:
    from juli_backend.workers.tasks import credential_refresh_beat

    async def _no_vendor(*_a: Any, **_k: Any) -> Any:
        raise RuntimeError("A3 never calls TikTok")  # counted as failed; the scope is recorded

    async with ctx.factory() as session:
        await credential_refresh_beat.run_credential_refresh_cycle(
            session, auth=None, now=_now(), refresh_fn=_no_vendor
        )
    return ctx.factory.scoped


async def _content_runs(ctx: Ctx) -> set[uuid.UUID]:
    from juli_backend.workers.tasks import content_runs

    async def _no_resources(*_a: Any, **_k: Any) -> Any:
        raise RuntimeError("A3 never builds vendor resources")

    await content_runs.run_content_runs_poll(
        ctx.factory, enqueue=lambda _r: None, resources_for=_no_resources
    )
    return ctx.factory.scoped


async def _card_change_verification(ctx: Ctx) -> set[uuid.UUID]:
    from juli_backend.services import card_change_verification

    await card_change_verification.run_verification(ctx.factory)
    return ctx.factory.scoped


async def _stock_alert(ctx: Ctx) -> set[uuid.UUID]:
    from juli_backend.services.stock_alert import job

    await job.run_all(ctx.factory)
    return ctx.factory.scoped


async def _sale_calendar_check(ctx: Ctx) -> set[uuid.UUID]:
    from juli_backend.services import sale_calendar_check

    await sale_calendar_check.run_all(ctx.factory)
    return ctx.factory.scoped


async def _connector_freshness(ctx: Ctx) -> set[uuid.UUID]:
    from juli_backend.services.ingest import freshness

    await freshness.run_all(ctx.factory, send=False)
    return ctx.factory.scoped


async def _ingest_rederive(ctx: Ctx) -> set[uuid.UUID]:
    from juli_backend.workers.tasks import ingest_rederive

    await ingest_rederive.run_all(ctx.factory)
    return ctx.factory.scoped


async def _reco_refresh(ctx: Ctx) -> set[uuid.UUID]:
    from juli_backend.services import shopee_reco_refresh

    await shopee_reco_refresh.run_refresh_all(ctx.factory, "a3_app_role")
    return ctx.factory.scoped


async def _daily_cards(ctx: Ctx) -> set[uuid.UUID]:
    from juli_backend.services.shopee_recommendations import daily_generation

    await daily_generation.run_all(ctx.factory, "a3_app_role")
    return ctx.factory.scoped


async def _tiktok_cards(ctx: Ctx, *, retry_only: bool) -> set[uuid.UUID]:
    """Lists the TikTok shops like the Shopee daily cards (ops.overview.list_shops), then one
    lifecycle tick per shop; the read-back and the enqueue are no-ops (no vendor, no queue)."""
    from juli_backend.services.tiktok_cards import fleet
    from juli_backend.services.tiktok_cards.compare import UNDECIDABLE

    class _NoReadBack:
        async def verdict(self, *args: object, **kwargs: object) -> str:
            return UNDECIDABLE

    await fleet.run_all(
        ctx.factory,
        now=datetime.now(UTC).replace(tzinfo=None),
        read_back=_NoReadBack(),
        enqueue=lambda _run_id: None,
        retry_only=retry_only,
    )
    return ctx.factory.scoped


async def _tiktok_card_lifecycle(ctx: Ctx) -> set[uuid.UUID]:
    return await _tiktok_cards(ctx, retry_only=False)


async def _tiktok_card_retry(ctx: Ctx) -> set[uuid.UUID]:
    """Q187: the hourly beat, start-time writes and write retries only."""
    return await _tiktok_cards(ctx, retry_only=True)


async def _shop_chain_catchup(ctx: Ctx) -> set[uuid.UUID]:
    """ETL-R2: the catch-up's plan (the Ops shop list: every active shop), then the gold step
    of each Shopee shop (keyword roles + the 14-day window, in its shop scope). The TikTok gold
    step re-reads A-34 from the vendor: its list is the one checked here."""
    from juli_backend.workers import shop_chain

    async with ctx.factory() as session:
        plan = await shop_chain.catchup_plan(session, now=datetime.now(UTC))
    for shop_id, platform, mode in plan:
        if platform == "shopee":
            run = shop_chain.new_context(shop_id, platform, mode=mode)
            await shop_chain.run_step("gold", ctx.factory, run, now=datetime.now(UTC))
    listed_tiktok = {shop_id for shop_id, platform, _mode in plan if platform == "tiktok"}
    return ctx.factory.scoped | listed_tiktok


async def _shopee_layer4(ctx: Ctx) -> set[uuid.UUID]:
    from juli_backend.services.shopee_analytics import nightly

    await nightly.run_shopee_rebuild(ctx.factory, today=datetime.now(UTC).date())
    return ctx.factory.scoped


async def _kpi_daily(ctx: Ctx) -> set[uuid.UUID]:
    from juli_backend.workers.tasks import shopee_kpi_daily

    await shopee_kpi_daily._run(ctx.factory)
    return ctx.factory.scoped


async def _businesses(ctx: Ctx) -> set[uuid.UUID]:
    """Fleet-wide SQL batch (no per-shop scope): reached = the shop now has a business."""
    from juli_backend.services.businesses import run_backfill

    ids = [str(t.shop_id) for pair in ctx.tenants.values() for t in pair]
    await run_backfill(ctx.factory)
    with ctx.owner_engine.connect() as conn:
        rows = conn.execute(
            text(
                "SELECT id FROM public.shops "
                "WHERE business_id IS NOT NULL AND id = ANY(CAST(:ids AS uuid[]))"
            ),
            {"ids": ids},
        )
        return {uuid.UUID(str(row[0])) for row in rows}


async def _decisions_backfill(ctx: Ctx) -> set[uuid.UUID]:
    """ETL-R5: the fleet run (not a dry run) lists the mirrored shops through the Ops listing
    and backfills each one in its own scope; no shop fails."""
    from juli_backend.domains.decisions import jobs

    summary = await jobs.run_all(ctx.factory)
    assert summary.failed == 0, jobs.summary_json(summary)
    return ctx.factory.scoped


async def _tiktok_order_ref_rekey(ctx: Ctx) -> set[uuid.UUID]:
    """Batch 6 B6-6b: the re-key fan-out scopes every pollable TikTok shop (needs the key)."""
    from juli_backend.services.ingest import order_ref
    from juli_backend.services.ingest.tiktok_order_ref_rekey import run_rekey_fanout

    before = os.environ.get(order_ref.ENV_MASTER)
    os.environ[order_ref.ENV_MASTER] = "a3-app-role-test-master-key-0123456789"
    try:
        await run_rekey_fanout(ctx.factory)
    finally:
        if before is None:
            os.environ.pop(order_ref.ENV_MASTER, None)
        else:
            os.environ[order_ref.ENV_MASTER] = before
    return ctx.factory.scoped


async def _bottleneck_signals_backfill(ctx: Ctx) -> set[uuid.UUID]:
    """ETL-B4: the deploy backfill lists the active shops (Ops listing) and reads each one's
    stored end days in its scope (nothing to write without windows: the reach is the scope)."""
    from juli_backend.jobs.bottleneck_signals import run_backfill

    await run_backfill(ctx.factory, yesterday=date.today() - timedelta(days=1))
    return ctx.factory.scoped


SAPI_C1_GRANTS: tuple[tuple[str, bool], ...] = (("erp", False), ("ams", True))


def _seed_shopee_grants(ctx: Ctx, grants: tuple[tuple[str, bool], ...] = SAPI_C1_GRANTS) -> None:
    """SAPI-C1: per Shopee tenant, an ``erp`` grant due for refresh and ending within 7 days,
    and an ``ams`` grant with ``terms_pending``; owner-side set-up, idempotent per tenant."""
    with ctx.owner_engine.begin() as conn:
        for tenant in ctx.tenants["shopee"]:
            for app, pending in grants:
                conn.execute(
                    text(
                        "INSERT INTO public.shopee_credentials (id, shop_id, app, terms_pending, "
                        " shopee_shop_id, access_token, refresh_token, access_expires_at, "
                        " grant_expires_at, status, environment) "
                        "VALUES (:id, :shop, :app, :pending, 2000002, 'a3-acc', 'a3-ref', "
                        " now() AT TIME ZONE 'utc' + interval '10 minutes', "
                        " now() AT TIME ZONE 'utc' + interval '3 days', 'active', 'sandbox') "
                        "ON CONFLICT ON CONSTRAINT uq_shopee_credentials_grant DO UPDATE SET "
                        " status = 'active', terms_pending = EXCLUDED.terms_pending, "
                        " access_expires_at = EXCLUDED.access_expires_at, "
                        " grant_expires_at = EXCLUDED.grant_expires_at"
                    ),
                    {
                        "id": str(uuid.uuid4()),
                        "shop": str(tenant.shop_id),
                        "app": app,
                        "pending": pending,
                    },
                )


async def _shopee_credential_refresh(ctx: Ctx) -> set[uuid.UUID]:
    from juli_backend.workers.tasks import shopee_credential_refresh

    _seed_shopee_grants(ctx)

    async def _no_vendor(*_a: Any, **_k: Any) -> Any:
        raise RuntimeError("A3 never calls Shopee")  # counted as failed; the scope is recorded

    async with ctx.factory() as session:
        await shopee_credential_refresh.run_shopee_refresh_cycle(
            session, auth_for_app=lambda _app, _env: None, now=_now(), refresh_fn=_no_vendor
        )
    return ctx.factory.scoped


async def _shopee_ams_terms(ctx: Ctx) -> set[uuid.UUID]:
    from juli_backend.workers.tasks import shopee_credential_refresh

    _seed_shopee_grants(ctx)

    async def _no_vendor(*_a: Any, **_k: Any) -> Any:
        raise RuntimeError("A3 never calls Shopee")  # counted as unknown; the scope is recorded

    async with ctx.factory() as session:
        await shopee_credential_refresh.run_ams_terms_cycle(session, probe=_no_vendor)
    return ctx.factory.scoped


async def _shopee_expiry_notice(ctx: Ctx) -> set[uuid.UUID]:
    """Enumeration-only (no shop scope, no vendor): reached = a notice names the shop."""
    from juli_backend.workers.tasks import shopee_grant_expiry_notice as notice

    _seed_shopee_grants(ctx)
    async with ctx.factory() as session:
        notices = await notice.run_expiry_notice_cycle(
            session, ledger=notice.InMemoryNoticeLedger(), now=_now()
        )
    return {n.shop_id for n in notices}


def _shopee_api_pull(job: str) -> Adapter:
    """SAPI-R1/R2: the pull cycle's own grant list (``list_active_grants``, SECURITY DEFINER)
    and per-shop scope; the opener returns no client, so no Shopee call is made."""

    async def _run(ctx: Ctx) -> set[uuid.UUID]:
        from juli_backend.ingest.adapters import shopee_api
        from juli_backend.workers.tasks import shopee_api_pull

        app = shopee_api.JOB_ENDPOINTS[job][0]
        _seed_shopee_grants(ctx, ((app, False),))

        async def _no_client(*_a: Any, **_k: Any) -> None:
            return None  # A3 never calls Shopee; the scope is recorded

        async with ctx.factory() as session:
            await shopee_api_pull.run_shopee_api_pull_cycle(session, job, opener=_no_client)
        return ctx.factory.scoped

    return _run


# job name -> (adapter, platforms whose two tenants it must reach)
ADAPTERS: dict[str, tuple[Adapter, tuple[str, ...]]] = {
    "juli_backend.shop_poll_fanout": (_pollable, ("tiktok",)),
    "juli_backend.shop_history_extend": (_pollable, ("tiktok",)),
    "juli_backend.tiktok_canonical_reconcile": (_pollable, ("tiktok",)),
    "juli_backend.tiktok_layer4_rebuild": (_pollable, ("tiktok",)),
    "juli_backend.product_history_fanout": (_pollable, ("tiktok",)),
    "juli_backend.card_events_backfill_fanout": (_card_events_fanout, ("tiktok",)),
    "juli_backend.reap_abandoned_workflow_runs": (_reaper, BOTH),
    "juli_backend.daily_impact_reader": (_impact_reader, BOTH),
    "juli_backend.credential_refresh_beat": (_credential_refresh, BOTH),
    "juli_backend.content_runs_poll": (_content_runs, ("tiktok",)),
    "juli_backend.card_change_verification": (_card_change_verification, ("shopee",)),
    "juli_backend.stock_alert_daily": (_stock_alert, ("shopee",)),
    "juli_backend.sale_calendar_check": (_sale_calendar_check, BOTH),
    "juli_backend.connector_freshness_alert": (_connector_freshness, ("shopee",)),
    "juli_backend.ingest_rederive": (_ingest_rederive, ("shopee",)),
    "juli_backend.shopee_reco_refresh": (_reco_refresh, ("shopee",)),
    "juli_backend.shopee_daily_cards": (_daily_cards, ("shopee",)),
    "juli_backend.shopee_kpi_daily": (_kpi_daily, ("shopee",)),
    "juli_backend.shopee_layer4_rebuild": (_shopee_layer4, ("shopee",)),
    "juli_backend.shopee_credential_refresh": (_shopee_credential_refresh, ("shopee",)),
    "juli_backend.shopee_ams_terms_probe": (_shopee_ams_terms, ("shopee",)),
    "juli_backend.shopee_grant_expiry_notice": (_shopee_expiry_notice, ("shopee",)),
    **{
        f"juli_backend.shopee_{job}_pull": (_shopee_api_pull(job), ("shopee",))
        for job in ("orders", "income", "products", "promotions", "returns", "ads")
    },
    "juli_backend.tiktok_card_lifecycle": (_tiktok_card_lifecycle, ("tiktok",)),
    "juli_backend.tiktok_card_retry": (_tiktok_card_retry, ("tiktok",)),
    "juli_backend.businesses_backfill": (_businesses, BOTH),
    "juli_backend.decisions_backfill": (_decisions_backfill, ("shopee",)),
    "juli_backend.shop_chain_catchup": (_shop_chain_catchup, BOTH),
    "juli_backend.tiktok_order_ref_rekey_backfill": (_tiktok_order_ref_rekey, ("tiktok",)),
    "worker_ready:juli_backend.workers.tasks.tiktok_order_ref_rekey._rekey_at_worker_start": (
        _tiktok_order_ref_rekey,
        ("tiktok",),
    ),
    "worker_ready:juli_backend.workers.tasks.businesses_backfill._backfill_at_worker_start": (
        _businesses,
        BOTH,
    ),
    "juli_backend.bottleneck_signals_backfill": (_bottleneck_signals_backfill, BOTH),
    (
        "worker_ready:juli_backend.workers.tasks.bottleneck_signals_backfill."
        "_backfill_at_worker_start"
    ): (_bottleneck_signals_backfill, BOTH),
}

# job name -> why it is not run here (each reason names what covers it instead, if anything)
EXEMPT: dict[str, str] = {
    "juli_backend.tiktok_ads_daily": (
        "R0-tiktok-ads: every step after the shop list calls the TikTok Business API (no live "
        "call in tests); the list, reads and writes run in with_shop_scope per shop "
        "(test_r0_tiktok_ads_daily.py, tests/integration/test_r0_tiktok_ads_daily_db.py)"
    ),
    "juli_backend.tiktok_ads_backfill": (
        "R0-tiktok-ads: per-shop task given its shop id by the advertiser OAuth callback; "
        "vendor-bound like the daily job above"
    ),
    "juli_backend.content_analysis_sweep": "deletes upload files from storage; no database",
    "juli_backend.ops_audit_retention": "Ops table, not tenant data; runs as juli_ops",
    "juli_backend.processed_events_retention": "ETL dedup ledger, no shop rows; owner function",
    "juli_backend.privacy_account_purge": "accounts past export window via juli_ops function",
    "juli_backend.ops_openai_system_alert": "system-wide OpenAI spend alert; no shop rows",
    "juli_backend.card_events_backfill": (
        "per-shop task, given its shop id by card_events_backfill_fanout (covered above)"
    ),
    "juli_backend.sample_shop_reload": (
        "writes only the one kind='sample' shop, found by migration 150's owner function (no "
        "fleet enumeration, no tenant to reach); covered by test_sample_shop_reload_job.py and "
        "test_sample_shop_reload_migration.py"
    ),
    "juli_backend.shop_history_backfill": (
        "per-shop task, given its shop id by bootstrap / shop_poll_fanout (covered above)"
    ),
    "juli_backend.shop_chain_restart_stranded": (
        "Redis only (SCAN of shop_chain pending lists, armed-lock check); no database read. It "
        "enqueues the shop's chain through start_or_queue, whose steps run as the catch-up "
        "chain covered by shop_chain_catchup above (test_shop_chain_stranded_restart.py)"
    ),
}


# --------------------------------------------------------------------------------------
# The reach check, and the #2367 control it must reject
# --------------------------------------------------------------------------------------
def check_reach(name: str, reached: set[uuid.UUID], platforms: tuple[str, ...], tenants) -> None:
    missing = [
        f"{platform}:{tenant.shop_id}"
        for platform in platforms
        for tenant in tenants[platform]
        if tenant.shop_id not in reached
    ]
    assert not missing, (
        f"{name} ran as juli_app (RLS on) and did not reach {len(missing)} seeded tenant(s): "
        f"{missing}. A shop list read outside a shop scope sees 0 rows under RLS (#2367); "
        "enumerate through a SECURITY DEFINER enumerate_* / ops_* function."
    )


async def _unscoped_2367_copy(ctx: Ctx) -> set[uuid.UUID]:
    """#2367's `facts_backfill.real_shopee_shops` + per-shop loop, copied as the red control."""
    from juli_backend.database.tenant_context import with_shop_scope
    from juli_backend.models.models import Shop

    async with ctx.factory() as session:
        found = await session.execute(select(Shop.id).where(Shop.platform == "shopee"))
        shops = list(found.scalars().all())
    for shop_id in shops:
        async with ctx.factory() as session:
            async with with_shop_scope(session, shop_id):
                await session.execute(text("SELECT 1"))
    return ctx.factory.scoped


def test_every_registered_job_is_classified():
    """Fail-closed: a new beat entry / worker_ready hook / backfill needs an adapter or a reason."""
    discovered = discover_jobs()
    unclassified = sorted(discovered - ADAPTERS.keys() - EXEMPT.keys())
    assert not unclassified, (
        f"registered job(s) with no app-role adapter and no exemption: {unclassified}. "
        "Add an adapter to ADAPTERS (run it as juli_app) or a reason to EXEMPT."
    )
    stale = sorted((ADAPTERS.keys() | EXEMPT.keys()) - discovered)
    assert not stale, f"adapter / exemption for a job no longer registered: {stale}"
    assert all(reason.strip() for reason in EXEMPT.values())


@requires_postgres
@pytest.mark.migration_heavy
@pytest.mark.parametrize("name", sorted(ADAPTERS))
async def test_job_reaches_both_tenants_as_app_role(
    name, app_role_factory, owner_engine, tenants_by_platform
):
    adapter, platforms = ADAPTERS[name]
    ctx = Ctx(app_role_factory, owner_engine, tenants_by_platform)
    reached = await adapter(ctx)
    check_reach(name, reached, platforms, tenants_by_platform)


@requires_postgres
@pytest.mark.migration_heavy
async def test_reach_check_rejects_the_2367_unscoped_copy(
    app_role_factory, owner_engine, tenants_by_platform
):
    ctx = Ctx(app_role_factory, owner_engine, tenants_by_platform)
    reached = await _unscoped_2367_copy(ctx)
    with pytest.raises(AssertionError) as excinfo:
        check_reach("unscoped_2367_copy", reached, ("shopee",), tenants_by_platform)
    assert "did not reach 2 seeded tenant(s)" in str(excinfo.value)


@requires_postgres
@pytest.mark.migration_heavy
async def test_app_role_factory_is_under_rls(app_role_factory, tenants_by_platform):
    """The fixture really is juli_app: without a scope it sees no shop at all."""
    async with app_role_factory() as session:
        user = (await session.execute(text("SELECT current_user"))).scalar()
        shops = (await session.execute(text("SELECT count(*) FROM public.shops"))).scalar()
    assert (user, shops) == ("juli_app", 0)


@requires_postgres
@pytest.mark.migration_heavy
async def test_the_decisions_backfill_runs_as_app_role_and_sets_the_switch(
    app_role_factory, owner_engine, tenants_by_platform, monkeypatch
):
    """ETL-R5: every shop session the job opens is ``juli_app`` (RLS on); each Shopee tenant gets
    its read switch (0 cards = 0 proposals), no TikTok tenant does."""
    from juli_backend.domains.decisions import backfill, jobs

    roles: list[str] = []
    real = backfill.backfill_shop

    async def spy(session: Any, shop_id: uuid.UUID, **kwargs: Any) -> Any:
        roles.append((await session.execute(text("SELECT current_user"))).scalar())
        return await real(session, shop_id, **kwargs)

    monkeypatch.setattr(backfill, "backfill_shop", spy)
    summary = await jobs.run_all(app_role_factory)
    shopee = {t.shop_id for t in tenants_by_platform["shopee"]}
    tiktok = {t.shop_id for t in tenants_by_platform["tiktok"]}
    assert (summary.failed, summary.done) == (0, summary.shops) and summary.shops >= 2
    assert roles == ["juli_app"] * summary.shops
    assert shopee <= app_role_factory.scoped and not tiktok & app_role_factory.scoped
    with owner_engine.connect() as conn:
        switched = {
            uuid.UUID(str(r[0]))
            for r in conn.execute(text("SELECT shop_id FROM public.decision_read_switches"))
        }
    assert shopee <= switched and not tiktok & switched


@requires_postgres
@pytest.mark.migration_heavy
async def test_the_nightly_stores_the_missing_keyword_roles_as_app_role(
    app_role_factory, owner_engine, tenants_by_platform
):
    """batch-1201-c M2: the job's own entry point, under RLS: each Shopee shop's enabled keywords
    with no role get one; disabled ones and set roles stay; a second run writes no role."""
    from sqlalchemy.orm import Session

    from juli_backend.models.shop_keywords import ShopKeywordSeed
    from juli_backend.workers.tasks import shopee_layer4_rebuild

    before = datetime(2026, 11, 1, 3, 0)
    seeds = (  # keyword, enabled, stored role, expected role
        ("găng tay cao su", True, None, "chinh"),
        ("găng tay dày", True, None, "chinh"),
        ("găng tay tắt", False, None, None),
        ("găng tay sẵn", True, "phu", "phu"),
    )
    shops = [t.shop_id for t in tenants_by_platform["shopee"]]
    other = tenants_by_platform["tiktok"][0].shop_id
    with Session(owner_engine) as owner:
        for shop_id, platform in [(s, "shopee") for s in shops] + [(other, "tiktok")]:
            owner.add_all(
                ShopKeywordSeed(
                    id=uuid.uuid4(),
                    shop_id=shop_id,
                    platform=platform,
                    keyword=keyword,
                    pattern="type_material",
                    item_ids=["1"],
                    enabled=enabled,
                    role=role,
                    created_at=before,
                    updated_at=before,
                )
                for keyword, enabled, role, _expected in seeds
            )
        owner.commit()

    def stored(shop_id: uuid.UUID) -> dict[str, tuple[str | None, datetime]]:
        with Session(owner_engine) as owner:
            rows = owner.scalars(
                select(ShopKeywordSeed).where(ShopKeywordSeed.shop_id == shop_id)
            ).all()
            return {r.keyword: (r.role, r.updated_at) for r in rows}

    first = await shopee_layer4_rebuild._run(app_role_factory)
    assert (first["keyword_roles_set"], first["keyword_role_shops_failed"]) == (4, 0)
    assert set(shops) <= app_role_factory.scoped
    after = {shop_id: stored(shop_id) for shop_id in shops}
    for shop_id in shops:
        assert {k: v[0] for k, v in after[shop_id].items()} == {s[0]: s[3] for s in seeds}
        assert after[shop_id]["găng tay tắt"][1] == before
        assert after[shop_id]["găng tay sẵn"][1] == before
        assert after[shop_id]["găng tay cao su"][1] > before
    # another platform's shop is outside this job: its rows are untouched
    assert {v for v in stored(other).values()} == {(None, before), ("phu", before)}

    second = await shopee_layer4_rebuild._run(app_role_factory)
    assert (second["keyword_roles_set"], second["keyword_role_shops_failed"]) == (0, 0)
    assert {shop_id: stored(shop_id) for shop_id in shops} == after
