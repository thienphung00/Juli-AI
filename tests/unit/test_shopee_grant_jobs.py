"""SAPI-C1 A2 / S3 / §6.6 AMS terms: the three Shopee grant jobs, against the real repository.

- ``shopee_credential_refresh`` (beat */30): every ACTIVE grant whose access token ends within
  1 h is refreshed with its own app's auth; one bad grant never stops the cycle;
- ``shopee_ams_terms_probe`` (daily): only ``ams`` grants with ``terms_pending`` are probed;
- ``shopee_grant_expiry_notice`` (daily 01:00 UTC = 08:00 VN): one notice per grant ending
  within 7 days, naming the app, the date as dd/mm/yyyy VN, once per grant per VN day.
- the beat entries exist and route to the ``credentials`` queue.
"""

from __future__ import annotations

import logging
from datetime import datetime, timedelta

import pytest

from juli_backend.core.security.credential_refresh import RefreshStatus
from juli_backend.integrations.shopee.errors import ShopeeAuthError
from juli_backend.repositories._base import utc_now_naive
from juli_backend.repositories.shopee_credentials import ShopeeCredentialRepo
from juli_backend.workers.tasks import shopee_credential_refresh as refresh_task
from juli_backend.workers.tasks import shopee_grant_expiry_notice as notice_task
from tests.support.builders import make_tenant


@pytest.fixture(autouse=True)
def _token_key(monkeypatch):
    monkeypatch.setenv("TIKTOK_TOKEN_ENCRYPTION_KEY", "unit-test-token-key")


async def _grant(session, shop, app, *, access_in, grant_end=None, status="active"):
    repo = ShopeeCredentialRepo(session)
    grant = await repo.save_grant(
        shop.id,
        app=app,
        environment="sandbox",
        shopee_shop_id=2000002,
        access_token=f"ACC-{app}",
        refresh_token=f"REF-{app}",
        access_expires_at=utc_now_naive() + access_in,
    )
    if grant_end is not None:
        await repo.set_grant_expires_at(grant.id, grant_end)
    if status == "revoked":
        await repo.revoke(shop.id, app, "sandbox")
    elif status == "needs_reauth":
        await repo.mark_needs_reauth(grant.id, "x")
    await session.commit()
    return grant


class Refresher:
    def __init__(self, fail_for: str | None = None, error: Exception | None = None):
        self.calls: list[str] = []
        self._fail_for = fail_for
        self._error = error or RuntimeError("boom")

    def refresh_access_token(self, refresh_token: str, shopee_shop_id: int) -> dict:
        self.calls.append(refresh_token)
        if refresh_token == self._fail_for:
            raise self._error
        return {
            "access_token": "N-" + refresh_token,
            "refresh_token": "NR-" + refresh_token,
            "expire_in": 14400,
        }


@pytest.mark.asyncio
async def test_refresh_cycle_refreshes_only_due_active_grants_each_with_its_app(session):
    _, shop = await make_tenant(session)
    _, other = await make_tenant(session)
    await _grant(session, shop, "erp", access_in=timedelta(minutes=20))
    await _grant(session, shop, "ads", access_in=timedelta(hours=3))  # not due
    await _grant(session, other, "ams", access_in=timedelta(minutes=5))
    await _grant(session, other, "erp", access_in=timedelta(minutes=5), status="revoked")
    refresher, seen = Refresher(), []

    def auth_for_app(app: str, environment: str):
        seen.append(app)
        return refresher

    summary = await refresh_task.run_shopee_refresh_cycle(session, auth_for_app=auth_for_app)
    assert (summary.scanned, summary.refreshed, summary.failed) == (2, 2, 0)
    assert sorted(refresher.calls) == ["REF-ams", "REF-erp"] and sorted(seen) == ["ams", "erp"]


@pytest.mark.asyncio
async def test_refresh_cycle_survives_a_bad_grant(session):
    _, shop = await make_tenant(session)
    _, other = await make_tenant(session)
    await _grant(session, shop, "erp", access_in=timedelta(minutes=20))
    await _grant(session, other, "erp", access_in=timedelta(minutes=20))
    refresher = Refresher(fail_for="REF-erp")  # both carry REF-erp: both raise RuntimeError
    summary = await refresh_task.run_shopee_refresh_cycle(
        session, auth_for_app=lambda a, e: refresher
    )
    assert summary.scanned == 2 and summary.failed == 2
    # a non-auth failure keeps both grants active: the next beat retries them
    for s in (shop, other):
        (row,) = await ShopeeCredentialRepo(session).list_for_shop(s.id)
        assert row.status == "active"


@pytest.mark.asyncio
async def test_refresh_cycle_ends_only_a_grant_shopee_refused(session):
    _, shop = await make_tenant(session)
    await _grant(session, shop, "erp", access_in=timedelta(minutes=20))
    refused = ShopeeAuthError("error_auth", "Invalid refresh_token", "r")
    refresher = Refresher(fail_for="REF-erp", error=refused)
    summary = await refresh_task.run_shopee_refresh_cycle(
        session, auth_for_app=lambda a, e: refresher
    )
    assert summary.failed == 1
    (row,) = await ShopeeCredentialRepo(session).list_for_shop(shop.id)
    assert row.status == "needs_reauth"


@pytest.mark.asyncio
async def test_refresh_cycle_counts_a_raising_row_and_continues(session):
    _, shop = await make_tenant(session)
    _, other = await make_tenant(session)
    await _grant(session, shop, "erp", access_in=timedelta(minutes=20))
    await _grant(session, other, "ads", access_in=timedelta(minutes=20))
    calls = []

    async def refresh_fn(session, grant_id, *, auth_for_app, force=False):
        calls.append(grant_id)
        if len(calls) == 1:
            raise RuntimeError("db hiccup")

        class _O:
            status = RefreshStatus.REFRESHED

        return _O()

    summary = await refresh_task.run_shopee_refresh_cycle(
        session, auth_for_app=lambda a, e: None, refresh_fn=refresh_fn
    )
    assert len(calls) == 2 and summary.failed == 1 and summary.refreshed == 1


@pytest.mark.asyncio
async def test_ams_probe_runs_only_for_pending_ams_grants(session):
    _, shop = await make_tenant(session)
    _, other = await make_tenant(session)
    pending = await _grant(session, shop, "ams", access_in=timedelta(hours=3))
    await ShopeeCredentialRepo(session).set_terms_pending(pending.id, True)
    await _grant(session, other, "ams", access_in=timedelta(hours=3))  # not pending
    await _grant(session, other, "erp", access_in=timedelta(hours=3))
    await session.commit()
    probed = []

    async def probe(session, shop_id, environment="sandbox", *, http=None):
        probed.append(shop_id)
        return False

    summary = await refresh_task.run_ams_terms_cycle(session, probe=probe)
    assert probed == [shop.id]
    assert (summary.scanned, summary.cleared, summary.still_pending) == (1, 1, 0)


NOW = datetime(2026, 12, 19, 1, 0, 0)  # 08:00 VN


@pytest.mark.asyncio
async def test_s3_one_notice_per_grant_ending_within_7_days_naming_the_app(session, caplog):
    caplog.set_level(logging.INFO)
    _, shop = await make_tenant(session)
    _, other = await make_tenant(session)
    # 2026-12-24 20:00 UTC = 25/12/2026 03:00 VN
    await _grant(
        session, shop, "ads", access_in=timedelta(hours=3), grant_end=datetime(2026, 12, 24, 20, 0)
    )
    await _grant(
        session, shop, "erp", access_in=timedelta(hours=3), grant_end=NOW + timedelta(days=30)
    )
    await _grant(
        session,
        other,
        "erp",
        access_in=timedelta(hours=3),
        grant_end=NOW + timedelta(days=2),
        status="revoked",
    )
    await _grant(session, other, "ams", access_in=timedelta(hours=3))  # end unknown
    ledger = notice_task.InMemoryNoticeLedger()
    notices = await notice_task.run_expiry_notice_cycle(session, ledger=ledger, now=NOW)
    assert len(notices) == 1
    (n,) = notices
    assert n.app == "ads" and n.shop_id == shop.id and n.expires_on == "25/12/2026"
    assert "Quảng cáo" in n.text and "25/12/2026" in n.text
    assert "shopee_grant_expiry_notice" in caplog.text
    # once per grant per VN day
    again = await notice_task.run_expiry_notice_cycle(session, ledger=ledger, now=NOW)
    assert again == []
    next_day = await notice_task.run_expiry_notice_cycle(
        session, ledger=ledger, now=NOW + timedelta(days=1)
    )
    assert [x.app for x in next_day] == ["ads"]


@pytest.mark.asyncio
async def test_a_grant_already_ended_is_not_noticed(session):
    _, shop = await make_tenant(session)
    await _grant(
        session, shop, "erp", access_in=timedelta(hours=3), grant_end=NOW - timedelta(hours=1)
    )
    notices = await notice_task.run_expiry_notice_cycle(
        session, ledger=notice_task.InMemoryNoticeLedger(), now=NOW
    )
    assert notices == []


def test_beat_entries_and_queue():
    from juli_backend.workers.celery_app import celery_app

    beat = {v["task"]: v for v in celery_app.conf.beat_schedule.values()}
    routes = celery_app.conf.task_routes
    for task in (
        refresh_task.SHOPEE_REFRESH_TASK,
        refresh_task.SHOPEE_AMS_TERMS_TASK,
        notice_task.SHOPEE_EXPIRY_NOTICE_TASK,
    ):
        assert task in beat, task
        assert routes[task] == {"queue": "credentials"}
    expiry = beat[notice_task.SHOPEE_EXPIRY_NOTICE_TASK]["schedule"]
    assert expiry.hour == {1} and expiry.minute == {0}
    refresh = beat[refresh_task.SHOPEE_REFRESH_TASK]["schedule"]
    assert len(refresh.minute) == 2  # every 30 min
