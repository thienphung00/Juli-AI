"""SAPI-R1 (spec G-1218-shopee-api v3 §6.3, G-NOBLOCK, G-AUTO): the Shopee API pull tasks.

One task per job, queue ``credentials``; each cycle pulls every shop holding an active grant of
the job's app, each under its own shop scope with its own commit. A shop with no usable client
is skipped, one shop's failure never stops the next.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest

from juli_backend.core.security.shopee_credential_refresh import ActiveGrant
from juli_backend.ingest.adapters.shopee_api import JOBS, PullOutcome
from juli_backend.workers import celery_app as celery_module
from juli_backend.workers import tasks as task_registry
from juli_backend.workers.tasks import shopee_api_pull as task

NOW = datetime(2026, 12, 21, 3, 0, tzinfo=UTC)


def _grant(app: str = "erp") -> ActiveGrant:
    return ActiveGrant(
        grant_id=uuid.uuid4(),
        shop_id=uuid.uuid4(),
        app=app,
        environment="sandbox",
        access_expires_at=datetime(2026, 12, 21, 4, 0),
        grant_expires_at=datetime(2027, 12, 21),
        terms_pending=False,
    )


class _Session:
    def __init__(self) -> None:
        self.commits = 0
        self.rollbacks = 0

    async def commit(self) -> None:
        self.commits += 1

    async def rollback(self) -> None:
        self.rollbacks += 1


@pytest.fixture
def no_scope(monkeypatch):
    """The shop scope is ``with_shop_scope``'s own subject; here it only records the shop."""
    from contextlib import asynccontextmanager

    scoped: list[uuid.UUID] = []

    @asynccontextmanager
    async def scope(_session, shop_id, **_kw):
        scoped.append(shop_id)
        yield

    monkeypatch.setattr(task, "with_shop_scope", scope)
    return scoped


def test_one_task_per_job_on_the_credentials_queue():
    assert set(task.TASK_NAMES) == set(JOBS)
    routes = celery_module.celery_app.conf.task_routes
    registered = set(celery_module.celery_app.tasks)
    for name in task.TASK_NAMES.values():
        assert routes[name] == {"queue": "credentials"}
        assert name in registered
    assert "shopee_api_pull" in task_registry.__all__


async def test_every_shop_of_the_job_app_is_pulled_under_its_own_scope(no_scope):
    grants = [_grant(), _grant(), _grant("ads")]
    pulled: list[tuple[uuid.UUID, str]] = []

    async def opener(_session, shop_id, app, environment):
        assert (app, environment) == ("erp", "sandbox")
        return object()

    async def pull(_session, shop_id, job, *, client, now):
        pulled.append((shop_id, job))
        return PullOutcome(shop_id, job, "ok", calls=2, posts=1, rows=3)

    session = _Session()
    summary = await task.run_shopee_api_pull_cycle(
        session, "income", now=NOW, grants=lambda _s: _async(grants), opener=opener, pull_fn=pull
    )
    assert pulled == [(grants[0].shop_id, "income"), (grants[1].shop_id, "income")]
    assert no_scope == [grants[0].shop_id, grants[1].shop_id]
    assert (summary.scanned, summary.by_state) == (2, {"ok": 2})
    assert session.commits == 3  # after the enumeration, then once per shop


async def test_a_shop_with_no_client_is_skipped_and_a_failure_never_stops_the_next(no_scope):
    grants = [_grant(), _grant(), _grant()]

    async def opener(_session, shop_id, app, environment):
        return None if shop_id == grants[0].shop_id else object()

    async def pull(_session, shop_id, job, *, client, now):
        if shop_id == grants[1].shop_id:
            raise RuntimeError("database went away")
        return PullOutcome(shop_id, job, "shopee_error", error="error_busy")

    session = _Session()
    summary = await task.run_shopee_api_pull_cycle(
        session, "orders", now=NOW, grants=lambda _s: _async(grants), opener=opener, pull_fn=pull
    )
    assert summary.by_state == {"no_client": 1, "failed": 1, "shopee_error": 1}
    assert session.rollbacks == 1


async def test_a_grant_still_pending_the_ams_terms_is_never_pulled_for_affiliate(no_scope):
    """Q209: an ``ams`` grant whose seller has not accepted the AMS terms is skipped."""
    pending = ActiveGrant(**{**_grant("ams").__dict__, "terms_pending": True})
    ready = _grant("ams")
    opened: list[uuid.UUID] = []

    async def opener(_session, shop_id, app, environment):
        assert app == "ams"
        opened.append(shop_id)
        return object()

    async def pull(_session, shop_id, job, *, client, now):
        return PullOutcome(shop_id, job, "ok")

    summary = await task.run_shopee_api_pull_cycle(
        _Session(),
        "affiliate",
        now=NOW,
        grants=lambda _s: _async([pending, ready]),
        opener=opener,
        pull_fn=pull,
    )
    assert opened == [ready.shop_id]
    assert summary.by_state == {"terms_pending": 1, "ok": 1}


def test_the_affiliate_pull_has_no_beat_until_the_source_comparison_exists():
    """Owner condition on Q209: the API becomes the affiliate source only after a saved
    API-vs-Connector shop-total comparison on one shop (SAPI-V1, after Go Live). Until then the
    task is registered (routable, runnable by hand) but nothing schedules it."""
    scheduled = {entry["task"] for entry in celery_module.celery_app.conf.beat_schedule.values()}
    assert task.TASK_NAMES["affiliate"] == "juli_backend.shopee_affiliate_pull"
    assert task.TASK_NAMES["affiliate"] not in scheduled


async def test_an_unknown_job_is_refused_before_any_read():
    with pytest.raises(KeyError):
        await task.run_shopee_api_pull_cycle(_Session(), "flash_sale", now=NOW)


async def _async(value: Any) -> Any:
    return value


def test_now_defaults_to_an_aware_utc_time():
    assert abs(task.utc_now() - datetime.now(UTC)) < timedelta(seconds=5)
