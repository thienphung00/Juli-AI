"""CDP batch scheduler wiring after the dead staggered-reconcile tick was removed (t1-cleanup).

The tick's only job was ``send_task("juli_backend.cdp_batch_reconcile_orchestrator_task")``, a
name no worker registers; its beat row went in CL-J1. What stays: the retired-beat assertions, a
guard that no sender or beat row of that name returns, and the live planner / defer constants.
"""

from __future__ import annotations

import pathlib

from freezegun import freeze_time

from juli_backend.workers.celery_app import celery_app

DEAD_TASK = "cdp_batch_reconcile_orchestrator_task"
_SRC = pathlib.Path(__file__).resolve().parents[2] / "backend" / "src" / "juli_backend"


def test_no_sender_or_beat_row_of_the_unregistered_orchestrator_task():
    """A1: nothing sends the unregistered task name, and no beat row targets it."""
    senders = [
        str(p.relative_to(_SRC))
        for p in _SRC.rglob("*.py")
        if DEAD_TASK in p.read_text(encoding="utf-8")
    ]
    assert senders == []
    assert DEAD_TASK not in {v.get("task", "") for v in celery_app.conf.beat_schedule.values()}
    assert not any("cdp_batch_staggered" in k for k in celery_app.tasks)
    assert "juli_backend.cdp_batch_reconcile_orchestrator_task" not in celery_app.tasks


@freeze_time("2025-01-15 00:00:00", tz_offset=0)
def test_a1_hourly_exception_retired(monkeypatch):
    """The A1 hourly reconcile is retired (fast track P61-D, owner D72.5): its only
    reader, GET /v1/demo/analytics, is gone. ETL-R2 (CL-J1, D460): the A2 staggered tick
    retired too -- its flag is off and it fired 1440 times a day doing nothing."""
    beat_schedule = celery_app.conf.beat_schedule

    assert "mock-analytics-hourly-reconcile" not in beat_schedule
    assert "cdp-batch-staggered-reconcile" not in beat_schedule


def test_batch_fetch_trigger_allowed_rejects_forbidden(monkeypatch):
    """The is_batch_fetch_trigger_allowed guard rejects forbidden sources."""
    from juli_backend.services.cdp_batch.batch_fetch_planner import (
        is_batch_fetch_trigger_allowed,
    )

    # Allowed: None (internal), "batch_reconcile", etc.
    assert is_batch_fetch_trigger_allowed(None) is True
    assert is_batch_fetch_trigger_allowed("batch_reconcile") is True

    # Rejected: fake_refresh, demo_public, visitor_refresh, public_demo
    assert is_batch_fetch_trigger_allowed("fake_refresh") is False
    assert is_batch_fetch_trigger_allowed("demo_public") is False
    assert is_batch_fetch_trigger_allowed("visitor_refresh") is False
    assert is_batch_fetch_trigger_allowed("public_demo") is False


def test_defer_reason_codes_preserved(monkeypatch):
    """Defer reason codes from orchestrator survive unchanged."""
    # These are constants in the respective modules
    from juli_backend.services.cdp_batch.batch_fetch_planner import (
        DEFER_REASON as GAP_DEFER,
    )
    from juli_backend.services.cdp_batch.partner_budget import (
        DEFER_REASON as PARTNER_BUDGET_DEFER,
    )
    from juli_backend.services.cdp_batch.postgres_io_budget import (
        DEFER_REASON as POSTGRES_IO_DEFER,
    )
    from juli_backend.services.cdp_batch.shop_compute_mutex import (
        DEFER_REASON as SPEED_MUTEX_DEFER,
    )

    assert PARTNER_BUDGET_DEFER == "partner_budget_exhausted"
    assert POSTGRES_IO_DEFER == "postgres_io_throttled"
    assert SPEED_MUTEX_DEFER == "speed_mutex_active"
    assert GAP_DEFER == "gap_not_detected"
