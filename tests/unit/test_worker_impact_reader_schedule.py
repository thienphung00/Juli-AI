"""Daily impact-reader beat schedule registration — ADR-077 decision 5 (#1044).

`celery_app.autodiscover_tasks(["juli_backend.workers.tasks"])` imports the
*package*, not each module inside it (see #791/test_beat_schedule_registration.py's
own module docstring for the failure mode this guards against). This module
pins two additional, feature-specific invariants that generic test does not:
the entry's name/schedule, and that the task name it points at is actually
claimed by a worker. (ADR-077 decision 5 ordered it after the reference-shop
`analytics-backfill-topup`; fast track P61-D retired that beat -- every shop's
daily analytics now lands through its own `poll_shop` cycle.)
"""

from __future__ import annotations

import pytest


@pytest.fixture(scope="module")
def registered_task_names() -> set[str]:
    from juli_backend.workers.celery_app import celery_app

    celery_app.loader.import_default_modules()
    return set(celery_app.tasks)


def test_the_impact_reader_is_a_chain_step_not_a_beat():
    """ETL-R2 (spec v7 §6.3): the readings are part of each shop's ``measurement`` step,
    after the gold rebuild; the fleet task stays registered for a manual run."""
    from juli_backend.workers import shop_chain
    from juli_backend.workers.celery_app import celery_app

    assert "daily-impact-reader" not in celery_app.conf.beat_schedule
    assert shop_chain.STEPS.index("measurement") > shop_chain.STEPS.index("gold")


def test_the_reference_shop_topup_beat_is_gone():
    """P61-D (D71.4): no beat reads DEMO_REFERENCE_SHOP_ID any more."""
    from juli_backend.workers.celery_app import celery_app

    assert "analytics-backfill-topup" not in celery_app.conf.beat_schedule


async def test_the_chain_reads_only_its_own_shops_executions(monkeypatch):
    """The measurement step passes its shop: executions of other shops are not read."""
    import uuid
    from datetime import date
    from types import SimpleNamespace

    from juli_backend.workers.impact_reader import pipeline

    mine, other = uuid.uuid4(), uuid.uuid4()
    rows = [
        SimpleNamespace(shop_id=mine, execution_id=uuid.uuid4()),
        SimpleNamespace(shop_id=other, execution_id=uuid.uuid4()),
    ]
    seen: list[uuid.UUID] = []

    async def enumerate_all(session):
        return rows

    class _Scope:
        def __init__(self, session, shop_id):
            seen.append(shop_id)

        async def __aenter__(self):
            return None

        async def __aexit__(self, *exc):
            return False

    class _Result:
        def scalar_one_or_none(self):
            return None

    class _Session:
        async def execute(self, *args, **kwargs):
            return _Result()

    monkeypatch.setattr(pipeline, "load_measurable_executions", enumerate_all)
    monkeypatch.setattr(pipeline, "with_shop_scope", _Scope)
    await pipeline.run_daily_impact_reader(_Session(), date(2026, 11, 20), shop_id=mine)
    assert seen == [mine]


def test_daily_impact_reader_task_is_registered_on_worker(registered_task_names: set[str]):
    """The guard #791 was missing: a beat entry pointing at a task name no
    worker actually claims dispatches into nothing, silently."""
    assert "juli_backend.daily_impact_reader" in registered_task_names
