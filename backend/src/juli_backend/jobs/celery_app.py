"""Celery application for Juli backend workers."""

from __future__ import annotations

import os

from celery import Celery
from celery.schedules import crontab

from juli_backend.core.config import log_runtime_env_report
from juli_backend.jobs.reviewer_mark import connect_reviewer_mark

celery_app = Celery(
    "juli_backend",
    broker=os.getenv("CELERY_BROKER_URL", "memory://"),
    backend=os.getenv("CELERY_RESULT_BACKEND", "cache+memory://"),
)

# batch-1201 (#174): work a partner reviewer's request queues keeps the reviewer mark in the
# worker, so the worker's write paths refuse every shop but Juli's sandbox. Connected wherever
# tasks are published or run.
connect_reviewer_mark()

celery_app.conf.update(
    task_track_started=True,
    task_serializer="json",
    accept_content=["json"],
    result_serializer="json",
    timezone="UTC",
    enable_utc=True,
    # ADR-074 decision 4 — dedicated queue for the two agent-run tasks
    # (`workers/tasks/agent_workflow.py`) so multi-minute runs never starve
    # beat or the analytics tasks below, which stay on the (unlisted, thus
    # default) "celery" queue unchanged.
    #
    # ADR-081 decision 6 / #1232 — dedicated `credentials` queue, same
    # precedent: a sub-second task that must never queue behind the
    # ~37-minute hourly reconcile on the shared "celery" queue. #1205's
    # trap applies here too — see infra/systemd/juli-celery-worker.service's
    # `-Q` flag, which MUST be updated in the same commit as this entry or
    # credential_refresh_beat tasks enqueue into a queue nobody consumes and
    # sit at status=queued forever, silently.
    task_routes={
        "juli_backend.run_agent_workflow": {"queue": "agent_runs"},
        "juli_backend.resume_agent_workflow": {"queue": "agent_runs"},
        # Fast track P10-B: a cover-image / promotion run continuing after the
        # seller acted -- an agent-run leg like the two above, same queue.
        "juli_backend.resume_lever_flow": {"queue": "agent_runs"},
        "juli_backend.credential_refresh_beat": {"queue": "credentials"},
        # SAPI-C1: the Shopee grant jobs, sub-second per grant, same queue (already in -Q)
        "juli_backend.shopee_credential_refresh": {"queue": "credentials"},
        "juli_backend.shopee_ams_terms_probe": {"queue": "credentials"},
        "juli_backend.shopee_grant_expiry_notice": {"queue": "credentials"},
        # SAPI-R1: the Shopee API pulls (workers/tasks/shopee_api_pull.py), same queue
        "juli_backend.shopee_orders_pull": {"queue": "credentials"},
        "juli_backend.shopee_income_pull": {"queue": "credentials"},
        "juli_backend.shopee_products_pull": {"queue": "credentials"},
        "juli_backend.shopee_promotions_pull": {"queue": "credentials"},
        "juli_backend.shopee_returns_pull": {"queue": "credentials"},
        "juli_backend.shopee_ads_pull": {"queue": "credentials"},
        # SAPI-R2 Q209: registered and routed; no beat until the source comparison (SAPI-V1)
        "juli_backend.shopee_affiliate_pull": {"queue": "credentials"},
        # Fast track P1-B (SPEC §3.1, D10): a connecting shop's fast phase must
        # never queue behind the history backfill, nor behind the fleet's
        # 15-minute cycles on the default queue. Two dedicated queues, both in
        # the worker unit's -Q (#1205's trap -- see the note above).
        "juli_backend.bootstrap_shop": {"queue": "ingest_priority"},
        "juli_backend.shop_history_backfill": {"queue": "ingest_backfill"},
        # Fast track P15: seller-uploaded video / LIVE analysis -- CPU-heavy ffmpeg
        # work and minutes-long OpenAI calls on their own queue, in the worker
        # unit's -Q (#1205's trap, see above).
        "juli_backend.analyze_content_upload": {"queue": "content_analysis"},
        "juli_backend.content_analysis_sweep": {"queue": "content_analysis"},
        # Fast track P17 (D26): the quick scan beside a connecting shop's fast
        # phase -- same priority queue, already in the worker unit's -Q.
        "juli_backend.shop_quick_scan": {"queue": "ingest_priority"},
    },
    beat_schedule={
        # `mock-analytics-hourly-reconcile` (ADR-038 §5, #533; DEMO_REFERENCE_SHOP_ID
        # only) is retired with GET /v1/demo/analytics, its only reader (fast track
        # P61-D, owner D72.5, 2026-10-21: Supabase egress). The :00 slot is left empty.
        # `analytics-backfill-topup` (P2-9-6, #791; DEMO_REFERENCE_SHOP_ID only)
        # is retired by fast track P61-D (D71.4 / D72.5): every shop's daily
        # analytics already lands through its own `poll_shop` cycle
        # (`_daily_analytics`), and the history phase walks the gaps backwards.
        # It held 02:17 because
        # at 02:00 it was the fifth beat on that minute and pushed the hourly
        # reconcile past the 2-minute statement_timeout (#1659); the slot is
        # simply left empty.
        # #1130, ADR-074 decision 4 — the reaper. Every 5 minutes, closes the
        # two run-abandonment holes through the normal EventSink path: stale
        # running/queued (no event + no live task -> worker_lost -> failed)
        # and expired waiting_approval (past approval_timeout_h ->
        # confirmation_expired -> cancelled). See
        # workers/tasks/reaper.py for the full contract.
        "reap-abandoned-workflow-runs": {
            "task": "juli_backend.reap_abandoned_workflow_runs",
            "schedule": crontab(minute="*/5"),
        },
        # ADR-081 decision 1, row 1 / #1232 — the fleet's first credential
        # refresh schedule (run_client_shop_a_poll_cycle has never appeared in
        # beat_schedule; before this entry, nothing refreshed TikTok tokens
        # on a schedule at all). Every 30 minutes, scans #1230's
        # list_expiring_within(REFRESH_BUFFER=24h) window and calls
        # refresh_credential(force=False) per row — see
        # workers/tasks/credential_refresh_beat.py for the isolation
        # contract (one needs_reauth credential never aborts the cycle).
        "credential-refresh-beat": {
            "task": "juli_backend.credential_refresh_beat",
            "schedule": crontab(minute="*/30"),
        },
        # #1949 (ONB-DATA) — the fleet's first scheduled *data* poll.
        # `run_client_shop_a_poll_cycle` (orders/products/returns/inventory +
        # analytics) has never appeared in beat_schedule either — only
        # `services/action_cards/refresh.py`'s manual hook ever called it, so
        # `orders`/`inventory_items`/`returns` never ingested on a schedule
        # while `analytics_performance_intervals` (via the hourly reconcile
        # above) did.
        #
        # Minute slot chosen against #1659's own lesson, not by inspection:
        # 7/22/37/52 are none of them multiples of 5, so this entry shares no
        # fire minute, at any hour, with reap-abandoned-workflow-runs' */5 or
        # credential-refresh-beat's */30 (both land only on multiples of 5),
        # nor with the retired hourly reconcile's :00. It also is not 17 (the
        # retired analytics-backfill-topup, hour=2 only) or 23
        # (daily-impact-reader, hour=3 only) — the two collisions #1659 was
        # filed over.
        # (The every-minute cdp-batch-staggered-reconcile entry that used to
        # collide with every beat by design is gone: CL-J1 retired it and its
        # dead tick task was deleted.)
        #
        # Fast track P18 (D27.3): the fan-out stays every 15 minutes (bootstrap
        # pickup, the daily analytics probe), but each shop's commerce steps run
        # at most once per SHOP_COMMERCE_INTERVAL_MINUTES (60) -- gated per
        # shop in `run_shop_cycle`, not here.
        #
        # Fast track P1-B (SPEC §3.2, D7/D9.4): the single-merchant
        # `client-shop-a-poll-cycle` entry is REPLACED by a fan-out that enqueues one
        # task per connected shop with a usable read credential -- the
        # production merchant and SELLER_CONNECT shops alike -- and
        # `bootstrap_shop` for any shop whose fast phase never completed. Same
        # fire minutes, for the collision reasoning above.
        # The legacy `juli_backend.client_shop_a_poll_cycle` task (shop_id=None) was
        # deleted by fast track P61-D (D71.4).
        "shop-poll-fanout": {
            "task": "juli_backend.shop_poll_fanout",
            "schedule": crontab(minute="7,22,37,52"),
        },
        # Fast track P14-E: content runs -- auto-detect the seller's new video /
        # LIVE and take the day-7 / day-14 (video) or next-3-sessions (LIVE)
        # readings. Minute 41: not a multiple of 5 and none of the slots above.
        "content-runs-poll": {
            "task": "juli_backend.content_runs_poll",
            "schedule": crontab(minute=41),
        },
        # Fast track P15: delete uploads older than 24 h (an analysis that failed
        # for good or an abandoned upload). Minute 47: not a multiple of 5, and
        # none of the slots above.
        "content-analysis-sweep": {
            "task": "juli_backend.content_analysis_sweep",
            "schedule": crontab(minute=47),
        },
        # Fast track P18 (D27.4): delete Juli Ops audit rows past retention
        # (config 365 days, view / system 90). 20:31 UTC = 03:31 UTC+7; minute
        # 31 is not a multiple of 5 and none of the slots above. Default queue.
        "ops-audit-retention": {
            "task": "juli_backend.ops_audit_retention",
            "schedule": crontab(hour=20, minute=31),
        },
        # Fast track P62-B (D72.2): delete processed_events (ETL dedup ledger) rows
        # past PROCESSED_EVENTS_RETENTION_DAYS (30) in batches. 20:34 UTC = 03:34
        # UTC+7, after ops-audit-retention; minute 34 is not a multiple of 5 and none
        # of the slots above (not shop-poll-fanout's 7/22/37/52). Default queue.
        "processed-events-retention": {
            "task": "juli_backend.processed_events_retention",
            "schedule": crontab(hour=20, minute=34),
        },
        # Fast track P20 (D28.3): the system OpenAI limit's 80 % e-mail to the
        # Admins, at most one per month (remembered in ops_system_settings).
        # Hourly at minute 19: not a multiple of 5 and none of the slots above.
        # Default queue.
        "ops-openai-system-alert": {
            "task": "juli_backend.ops_openai_system_alert",
            "schedule": crontab(minute=19),
        },
        # Fast track P50-B (D68.10): delete accounts whose 30-day export window
        # has passed, with their shops and shop data (invoices / periods kept).
        # 21:13 UTC = 04:13 UTC+7; minute 13 is not a multiple of 5 and none of
        # the slots above. Default queue.
        "privacy-account-purge": {
            "task": "juli_backend.privacy_account_purge",
            "schedule": crontab(hour=21, minute=13),
        },
        # ETL-R2 (spec v7 §6.3): the nightly catch-up of the per-shop job chain
        # (workers/shop_chain.py). 19:00 UTC = 02:00 UTC+7: the full chain (facts, gold
        # rebuild, windows, data check, signals, cards, measurement) for every shop with no
        # chain run the day before, the outdated days for the others, then the two history
        # extensions (shop_history_extend, product_history_fanout). It replaces the clock
        # beats of the KPI job, the reco refresh, the daily cards, both layer-4 rebuilds and
        # the impact reader: those run as chain steps, after the gold they read.
        "shop-chain-catchup": {
            "task": "juli_backend.shop_chain_catchup",
            "schedule": crontab(hour=19, minute=0),
        },
        # Q248 (GAP-window-post-skips-rebuild): every 10 minutes, restart the chain of a shop whose
        # pending events wait behind an expired armed lock (workers stopped mid-chain for a
        # maintenance window). Scans shop_chain:pending:* (SCAN), starts the catch-up through the
        # shop lock; a live lock or an empty list is left alone. Default queue.
        "shop-chain-restart-stranded": {
            "task": "juli_backend.shop_chain_restart_stranded",
            "schedule": crontab(minute="*/10"),
        },
        # P90 assisted execution: compare the Connector's readings with each executed card
        # change (verified / mismatch / not_seen after 48 h). Four times a day so a saved change
        # is verified within hours; minute 17 at 18/00/06/12 UTC = 01:17 / 07:17 / 13:17 / 19:17
        # UTC+7, so the first run writes `card_events` before the 02:00 catch-up reads them
        # (V4 read before write). Default queue.
        "card-change-verification": {
            "task": "juli_backend.card_change_verification",
            "schedule": crontab(hour="18,0,6,12", minute=17),
        },
        # P100 Part S: the stock e-mail of every Shopee shop whose stock_alert_status is on /
        # preview, once per local day (send log unique per shop and day). 00:00 UTC = 07:00
        # GMT+7, after the Connector's 06:30 stock read. Default queue. The ONLY sender: the
        # shop chain's `alerts` step computes the day and never sends (ETL-M8, D461).
        "stock-alert-daily": {
            "task": "juli_backend.stock_alert_daily",
            "schedule": crontab(hour=0, minute=0),
        },
        # batch-1203 K3: Ops alert for Connector days about to expire (a missing day that expires
        # within 7 days, a reader silent for 2 days). 03:30 UTC = 10:30 GMT+7, after the
        # Connector's main pass; one audit row per shop per VN day. Default queue.
        "connector-freshness-alert": {
            "task": "juli_backend.connector_freshness_alert",
            # Daily after the main pass (owner 2026-12-07). The version gate in
            # freshness.alert_shop still judges a Connector below 0.3.38 on 30-day windows.
            "schedule": crontab(hour=3, minute=30),
        },
        # P101 W2 (S-4): raw vs canonical TikTok order counts per VN day over the connect
        # window; gaps re-mapped from bronze or queued for the next poll_shop to re-fetch by
        # id. 21:39 UTC = 04:39 UTC+7, after the catch-up's history extensions;
        # minute 39 is not a multiple of 5 and none of the slots above. Default queue.
        "tiktok-canonical-reconcile": {
            "task": "juli_backend.tiktok_canonical_reconcile",
            "schedule": crontab(hour=21, minute=39),
        },
        # R1-S1 (D470): seed missing sale-calendar years, log GMV spikes on days the
        # calendar misses.
        # 23:33 UTC = 06:33 GMT+7, before `stock-alert-daily` (07:00 GMT+7) reads the calendar;
        # it shares minute 33 with the hourly `shopee-income-pull` (different task, same default
        # queue, as before the move). Default queue.
        "sale-calendar-check": {
            "task": "juli_backend.sale_calendar_check",
            "schedule": crontab(hour=23, minute=33),
        },
        # b5 (owner #335): the reviewer sample shop's window moves to end yesterday (GMT+7), no
        # CLI. 17:30 UTC = 00:30 GMT+7, after the VN day closes; hour 17 is used by no slot above.
        # Writes only THE sample shop (migration 150's owner function). Default queue.
        "sample-shop-reload": {
            "task": "juli_backend.sample_shop_reload",
            "schedule": crontab(hour=17, minute=30),
        },
        # Batch 9 (D418 / D419), Q187 (owner 2026-12-20): TikTok cards -- the start-time write at
        # the VN start and the write retries (30 min apart), hourly at :14 (24 fires a day, was
        # 96 on 14 / 28 / 44 / 58), so a due start fires with no ingest. The quá hạn / close rules
        # and the stored API fields are the full tick, the card step of the TikTok chain; the
        # full-tick task `juli_backend.tiktok_card_lifecycle` stays registered for a manual run.
        "tiktok-card-retry": {
            "task": "juli_backend.tiktok_card_retry",
            "schedule": crontab(minute=14),
        },
        # `ingest-rederive` (batch 1215 R0.B4, hourly :17) is retired by ETL-R2 (D482, spec v7
        # §6.3): every Connector is >= 0.3.43 and no stored item row is left to fill (read-only
        # check 2026-12-19); new posts are filled at ingest (mapping.item_kpis_from_aliases).
        # The task stays registered for a manual run; it emits shop.ingested.
        # R0-tiktok-ads (batch 1215): TikTok ads per campaign per day from the Business API,
        # 06:13 UTC+7 (workers/tasks/tiktok_ads_daily.py); GET calls only
        "tiktok-ads-daily": {
            "task": "juli_backend.tiktok_ads_daily",
            "schedule": crontab(hour=23, minute=13),
        },
        # SAPI-C1 (spec G-1218-shopee-api v3 §6.3): Shopee grants of every app.
        # Refresh every 30 min when the access token ends within 1 h (workers/tasks/
        # shopee_credential_refresh.py); the AMS terms probe daily 07:47 VN; the expiry notice
        # daily 08:00 VN (workers/tasks/shopee_grant_expiry_notice.py).
        "shopee-credential-refresh": {
            "task": "juli_backend.shopee_credential_refresh",
            "schedule": crontab(minute="11,41"),
        },
        "shopee-ams-terms-probe": {
            "task": "juli_backend.shopee_ams_terms_probe",
            "schedule": crontab(hour=0, minute=47),
        },
        "shopee-grant-expiry-notice": {
            "task": "juli_backend.shopee_grant_expiry_notice",
            "schedule": crontab(hour=1, minute=0),
        },
        # SAPI-R1 (spec v3 §6.3, D558): the Shopee API pulls (workers/tasks/shopee_api_pull.py),
        # credentials queue, off the refresh's :11/:41. Income every 15 min, products and returns
        # hourly, promotions daily 06:08 VN. SAPI-R2 Q204: orders every 15 min (rule B treats
        # api lines like the Connector's), off income's :03/:18/:33/:48.
        "shopee-orders-pull": {
            "task": "juli_backend.shopee_orders_pull",
            "schedule": crontab(minute="8,23,38,53"),
        },
        # SAPI-R2 D560: ads hourly at :16 (an ads post now merges extra key by key, so the
        # Connector's cpc and budget survive the API's counts and money)
        "shopee-ads-pull": {
            "task": "juli_backend.shopee_ads_pull",
            "schedule": crontab(minute=16),
        },
        "shopee-income-pull": {
            "task": "juli_backend.shopee_income_pull",
            "schedule": crontab(minute="3,18,33,48"),
        },
        "shopee-products-pull": {
            "task": "juli_backend.shopee_products_pull",
            "schedule": crontab(minute=26),
        },
        "shopee-returns-pull": {
            "task": "juli_backend.shopee_returns_pull",
            "schedule": crontab(minute=56),
        },
        "shopee-promotions-pull": {
            "task": "juli_backend.shopee_promotions_pull",
            "schedule": crontab(hour=23, minute=8),
        },
    },
)

celery_app.autodiscover_tasks(["juli_backend.workers.tasks"])

from juli_backend.jobs.agent_runtime_boot import assert_agent_runtime_config  # noqa: E402
from juli_backend.jobs.dispatch_binding import bind_celery_dispatchers  # noqa: E402

bind_celery_dispatchers()

# ADR-075 decision 3 / #1217 — the consolidated six-check boot assertion,
# called here (worker AND beat import this module) instead of the old
# standalone `run_agent_broker_startup_check` call it replaces. Check 2
# inside `assert_agent_runtime_config` absorbs that exact function
# unmodified (ADR-074 decision 4, "the trap" — agent-enabled deployments
# must not boot on the in-memory broker; message/behaviour unchanged), so
# this call is a strict superset of the old one, not a second broker check.
# No-op for checks 1/2/3/4/6 (memory:// included) unless AGENT_WORKFLOWS_ENABLED
# is set; check 5 (SUPABASE_JWT_SECRET) is unconditional — see
# agent_runtime_boot.py for the full contract.
assert_agent_runtime_config(broker_url=celery_app.conf.broker_url)

# Fast track P61-D (D71.4): the same loud boot report the API logs -- one
# `runtime_env_missing` WARNING per missing variable / off flag (names only).
log_runtime_env_report("worker")
