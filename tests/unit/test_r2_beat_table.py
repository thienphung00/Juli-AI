"""ETL-R2 (CL-J1, CL-J2; spec v7 §6.3): the beat table after the per-shop chain.

The jobs that read gold run as steps of the shop's chain, not on the clock: the KPI forecast,
the reco refresh, the daily cards, both layer-4 rebuilds and the impact reader. The dormant
reconcile tick (flag off, 1440 fires a day) and the finished businesses backfill retire; the two
history extensions run from the nightly catch-up.
"""

from __future__ import annotations

from celery.schedules import crontab

from juli_backend.workers.celery_app import celery_app

#: §6.3 "Kept beats", plus the beats §6.3 does not name (kept unchanged, coordinator 2026-12-19),
#: plus the TikTok card retry beat (Q187: hourly, start-time writes and write retries only) and
#: the stock alert's 07:00 send: the only sender; its compute is the chain's `alerts` step
KEPT = {
    # §6.3 kept
    "shop-chain-catchup",
    # Q248: every 10 minutes, restarts a shop chain stranded behind an expired armed lock
    "shop-chain-restart-stranded",
    "shop-poll-fanout",
    "card-change-verification",
    "ops-audit-retention",
    "processed-events-retention",
    "privacy-account-purge",
    "sample-shop-reload",
    "connector-freshness-alert",
    # not named by §6.3: unchanged
    "reap-abandoned-workflow-runs",
    "credential-refresh-beat",
    "content-runs-poll",
    "content-analysis-sweep",
    "ops-openai-system-alert",
    "tiktok-canonical-reconcile",
    "sale-calendar-check",
    "tiktok-ads-daily",
    # Q187 (owner 2026-12-20): the 15-minute lifecycle tick becomes an hourly retry-only beat
    "tiktok-card-retry",
    # kept until its own item
    "stock-alert-daily",
    # SAPI-C1 (on the deploy tip): the Shopee grant refresh (:11 and :41), the AMS terms probe
    # and the grant expiry notice, all on the credentials queue
    "shopee-credential-refresh",
    "shopee-ams-terms-probe",
    "shopee-grant-expiry-notice",
    # SAPI-R1 (D558): the Shopee API pulls (income 15 min, products and returns hourly,
    # promotions daily), credentials queue
    "shopee-income-pull",
    "shopee-products-pull",
    "shopee-returns-pull",
    "shopee-promotions-pull",
    # SAPI-R2 Q204: the orders pull, every 15 min, once rule B treats api lines like extension
    "shopee-orders-pull",
    # SAPI-R2 D560: the ads pull, hourly, once an ads post merges extra key by key
    "shopee-ads-pull",
}

#: CL-J1 + CL-J2: retired, or now chain steps / catch-up work
GONE = {
    "cdp-batch-staggered-reconcile",
    "businesses-backfill",
    "shopee-kpi-daily",
    "shopee-reco-refresh",
    "shopee-daily-cards",
    "tiktok-layer4-rebuild",
    "shopee-layer4-rebuild",
    "daily-impact-reader",
    "shop-history-extend",
    "product-history-fanout",
    # D482: every Connector >= 0.3.43, nothing left to fill (R2-rederive-break-upward)
    "ingest-rederive",
    # Q187: the full lifecycle tick (close rules, stored fields) runs as the chain's card step
    "tiktok-card-lifecycle",
}


def _fires_per_day(schedule: crontab) -> int:
    return len(schedule.minute) * len(schedule.hour)


def test_the_beat_table_is_exactly_the_kept_beats():
    assert set(celery_app.conf.beat_schedule) == KEPT


def test_the_stock_alert_beat_is_the_only_sender_at_07_00_vietnam_time():
    """A4: the chain computes, this beat sends (00:00 UTC = 07:00 GMT+7); no other beat sends."""
    entry = celery_app.conf.beat_schedule["stock-alert-daily"]
    assert entry["task"] == "juli_backend.stock_alert_daily"
    assert entry["schedule"] == crontab(hour=0, minute=0)
    senders = [k for k, e in celery_app.conf.beat_schedule.items() if "stock_alert" in e["task"]]
    assert senders == ["stock-alert-daily"]


def test_no_retired_or_chained_job_is_on_the_clock():
    assert set(celery_app.conf.beat_schedule) & GONE == set()


def test_the_catchup_runs_at_02_00_vietnam_time():
    entry = celery_app.conf.beat_schedule["shop-chain-catchup"]
    assert entry["task"] == "juli_backend.shop_chain_catchup"
    assert entry["schedule"] == crontab(hour=19, minute=0)  # UTC; 02:00 UTC+7


def test_the_tiktok_card_beat_is_hourly_and_retry_only():
    """Q187: 24 fires a day (was 96, minutes 14/28/44/58) of the retry-only task."""
    entry = celery_app.conf.beat_schedule["tiktok-card-retry"]
    assert entry["task"] == "juli_backend.tiktok_card_retry"
    assert entry["schedule"] == crontab(minute=14)
    assert _fires_per_day(entry["schedule"]) == 24


def test_beat_fires_per_day_drop_by_the_retired_and_chained_jobs():
    """G-SPEED: 2,229 fires a day before (28 entries), 614 after the chain (18 entries); CL-J1
    alone removes 1,440. Q187 takes the TikTok card beat from 96 to 24: 542. SAPI-C1's three
    Shopee credential beats (merged from the deploy tip) add 48 + 1 + 1: 592. SAPI-R1's four
    Shopee API pulls add 96 + 24 + 24 + 1: 737. SAPI-R2's orders pull (Q204) adds 96: 833; its
    ads pull (D560) adds 24: 857. Q248's stranded-chain restart (every 10 minutes) adds 144:
    1001."""
    total = sum(_fires_per_day(e["schedule"]) for e in celery_app.conf.beat_schedule.values())
    assert total == 1001
