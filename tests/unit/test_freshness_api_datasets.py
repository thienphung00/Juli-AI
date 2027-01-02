"""GAP-freshness-alert-api-tiktok-r1 (t6a): the Ops freshness alert names a TikTok API endpoint
with no successful poll for 48 h while the shop's TikTok connection is active, and a TikTok
connection that is not active. Synthetic values only.

The ``session`` fixture is SQLite, not Postgres: plain selects, so what is proved is the
judgment, not the row-level security.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta

import pytest

from juli_backend.models.tiktok import TikTokCredential, TikTokSyncState
from juli_backend.services.ingest import freshness
from tests.support.builders import make_tenant

NOW = datetime(2027, 1, 2, 4, 0, tzinfo=UTC)
NAIVE_NOW = NOW.replace(tzinfo=None)


@pytest.fixture(autouse=True)
def only_the_api_judgment(monkeypatch):
    """No per-day dataset and no outdated day: an alert can only come from the API half."""
    monkeypatch.setattr(freshness, "DAILY_DATASETS", ())


async def _shop(session):
    _user, shop = await make_tenant(session)
    return shop


async def _tiktok(
    session, shop_id, *, status="active", age=timedelta(days=30), capability="production_read"
):
    session.add(
        TikTokCredential(
            shop_id=shop_id,
            access_token="synthetic",
            refresh_token="synthetic",
            token_expires_at=NAIVE_NOW + timedelta(hours=4),
            status=status,
            capability=capability,
            merchant_authorization_id="synthetic-merchant",
            created_at=NAIVE_NOW - age,
        )
    )
    await session.flush()


async def _poll(session, shop_id, endpoint, *, success_age, outcome="ok"):
    session.add(
        TikTokSyncState(
            shop_id=shop_id,
            endpoint=endpoint,
            last_update_time=0,
            last_outcome=outcome,
            last_outcome_at=NAIVE_NOW - timedelta(hours=1),
            last_success_at=None if success_age is None else NAIVE_NOW - success_age,
        )
    )
    await session.flush()


async def test_an_endpoint_with_no_success_for_48_hours_is_listed(session):
    shop = await _shop(session)
    await _tiktok(session, shop.id)
    await _poll(session, shop.id, "orders", success_age=timedelta(hours=60), outcome="failed")
    await _poll(session, shop.id, "products", success_age=timedelta(hours=2))
    api = await freshness.stale_api(session, shop.id, now=NOW)
    assert api == {
        "tiktok": [
            {
                "endpoint": "orders",
                "last_success": (NAIVE_NOW - timedelta(hours=60)).isoformat(),
                "last_outcome": "failed",
            }
        ],
        "connections": [],
    }


async def test_a_quiet_shop_whose_polls_succeed_empty_is_not_listed(session):
    """last_success_at moves on an empty but successful poll: no data is not a stale source."""
    shop = await _shop(session)
    await _tiktok(session, shop.id)
    await _poll(session, shop.id, "returns", success_age=timedelta(hours=1))
    assert await freshness.stale_api(session, shop.id, now=NOW) is None


async def test_an_endpoint_that_never_succeeded_is_listed(session):
    shop = await _shop(session)
    await _tiktok(session, shop.id)
    await _poll(session, shop.id, "analytics", success_age=None, outcome="skipped")
    api = await freshness.stale_api(session, shop.id, now=NOW)
    assert api["tiktok"] == [
        {"endpoint": "analytics", "last_success": None, "last_outcome": "skipped"}
    ]


async def test_an_active_connection_with_no_poll_row_is_one_entry(session):
    shop = await _shop(session)
    await _tiktok(session, shop.id)
    api = await freshness.stale_api(session, shop.id, now=NOW)
    assert api["tiktok"] == [{"endpoint": None, "last_success": None, "last_outcome": None}]


async def test_a_connection_made_within_48_hours_is_not_judged_yet(session):
    shop = await _shop(session)
    await _tiktok(session, shop.id, age=timedelta(hours=20))
    await _poll(session, shop.id, "orders", success_age=None, outcome="failed")
    assert await freshness.stale_api(session, shop.id, now=NOW) is None


async def test_an_inactive_tiktok_connection_is_named_and_its_endpoints_are_not(session):
    shop = await _shop(session)
    await _tiktok(session, shop.id, status="needs_reauth")
    await _poll(session, shop.id, "orders", success_age=timedelta(days=5))
    api = await freshness.stale_api(session, shop.id, now=NOW)
    assert api == {
        "tiktok": [],
        "connections": [{"platform": "tiktok", "app": None, "status": "needs_reauth"}],
    }


async def test_a_shop_without_any_api_connection_is_not_listed(session):
    shop = await _shop(session)
    assert await freshness.stale_api(session, shop.id, now=NOW) is None


async def test_the_api_half_raises_the_alert_row_and_the_mail_names_it(session):
    shop = await _shop(session)
    await _tiktok(session, shop.id)
    await _poll(session, shop.id, "orders", success_age=timedelta(days=3), outcome="failed")
    await _tiktok(session, shop.id, status="needs_reauth")
    after = await freshness.alert_shop(session, shop.id, now=NOW, connector=False)
    assert after is not None and after["api_stale"]["tiktok"][0]["endpoint"] == "orders"
    _subject, body = freshness.alert_body([(shop.id, after)])
    assert "Nguồn API (TikTok, Shopee Open Platform)" in body
    assert "TikTok orders: đọc thành công lần cuối 30/12 (kết quả gần nhất: failed)" in body
    assert "kết nối TikTok cần đăng nhập lại, API ngừng đọc" in body
    assert await freshness.alert_shop(session, shop.id, now=NOW, connector=False) is None


async def test_the_mail_words_for_a_never_read_endpoint_and_a_missing_poll():
    after = {
        "api_stale": {
            "tiktok": [
                {"endpoint": "analytics", "last_success": None, "last_outcome": "skipped"},
                {"endpoint": None, "last_success": None, "last_outcome": None},
            ],
            "connections": [{"platform": "tiktok", "app": None, "status": "needs_reauth"}],
        }
    }
    _subject, body = freshness.alert_body([(uuid.UUID(int=1), after)])
    assert "TikTok analytics: chưa từng đọc thành công (kết quả gần nhất: skipped)" in body
    assert "TikTok API: chưa ghi nhận lần đọc nào" in body
    assert "kết nối TikTok cần đăng nhập lại" in body


async def test_a_paused_or_disconnected_shop_is_not_listed(session):
    """Ops disconnect sets the credentials to needs_reauth and the shop inactive; a deauthorized
    shop is only inactive: the poller skips both on purpose."""
    shop = await _shop(session)
    await _tiktok(session, shop.id, status="needs_reauth")
    await _poll(session, shop.id, "orders", success_age=timedelta(days=5))
    shop.is_active = False
    await session.flush()
    assert await freshness.stale_api(session, shop.id, now=NOW) is None


async def test_a_shop_whose_owner_is_pending_deletion_is_not_listed(session):
    from juli_backend.models.platform_kernel import User

    shop = await _shop(session)
    await _tiktok(session, shop.id)
    await _poll(session, shop.id, "orders", success_age=timedelta(days=5))
    owner = await session.get(User, shop.user_id)
    owner.deletion_scheduled_for = NAIVE_NOW + timedelta(days=20)
    await session.flush()
    assert await freshness.stale_api(session, shop.id, now=NOW) is None


async def test_a_credential_that_cannot_read_is_not_judged(session):
    """A write-only credential never polls: no 'no poll row' entry and no connection line."""
    shop = await _shop(session)
    await _tiktok(session, shop.id, capability="sandbox_write")
    await _tiktok(session, shop.id, capability="sandbox_write", status="needs_reauth")
    assert await freshness.stale_api(session, shop.id, now=NOW) is None


async def test_the_postgres_path_asks_the_pollers_own_function(session, monkeypatch):
    """On Postgres the polled check is the SECURITY DEFINER enumeration (users is unreadable in
    a shop scope); a shop the function does not list gets no endpoint judgment."""
    shop = await _shop(session)
    await _tiktok(session, shop.id)
    await _poll(session, shop.id, "orders", success_age=timedelta(days=5))
    asked = []

    async def not_listed(_session, shop_id, reads):
        asked.append((shop_id, sorted(reads)))
        return False

    monkeypatch.setattr(freshness, "_polled", not_listed)
    assert await freshness.stale_api(session, shop.id, now=NOW) is None
    assert asked == [(shop.id, ["production_read", "seller_connect"])]


async def _cursor_row(session, shop_id, endpoint):
    """A cursor-only row another job writes (``save``): no outcome, no success time."""
    session.add(TikTokSyncState(shop_id=shop_id, endpoint=endpoint, last_update_time=123))
    await session.flush()


async def test_cursor_only_rows_of_other_jobs_are_never_judged(session):
    """The prod shape (owner probe 2027-01-02): a healthy shop's poll endpoints are fresh, and
    its cursor-only rows carry no outcome; nothing is named."""
    shop = await _shop(session)
    await _tiktok(session, shop.id)
    for endpoint in ("analytics", "inventory", "orders", "products", "returns"):
        await _poll(session, shop.id, endpoint, success_age=timedelta(hours=3))
    for endpoint in (
        "shop_product_blocks_reread",
        "bestselling_products",
        "bestselling_videos",
        "shop_performance",
        "shop_performance_per_hour",
        "shop_product_performance",
        "shop_sku_performance",
    ):
        await _cursor_row(session, shop.id, endpoint)
    assert await freshness.stale_api(session, shop.id, now=NOW) is None


async def test_a_shop_with_only_cursor_rows_reads_as_no_poll_recorded(session):
    shop = await _shop(session)
    await _tiktok(session, shop.id)
    await _cursor_row(session, shop.id, "shop_product_blocks_reread")
    api = await freshness.stale_api(session, shop.id, now=NOW)
    assert api["tiktok"] == [{"endpoint": None, "last_success": None, "last_outcome": None}]


async def test_the_needs_reauth_shop_of_the_probe_is_still_named(session):
    """Polls stopped 15 days ago after TikTok rejected the refresh token: the connection line."""
    shop = await _shop(session)
    await _tiktok(session, shop.id, status="needs_reauth")
    for endpoint in ("analytics", "orders"):
        await _poll(session, shop.id, endpoint, success_age=timedelta(hours=364))
    await _cursor_row(session, shop.id, "shop_product_blocks_reread")
    api = await freshness.stale_api(session, shop.id, now=NOW)
    assert api == {
        "tiktok": [],
        "connections": [{"platform": "tiktok", "app": None, "status": "needs_reauth"}],
    }


def test_the_judged_endpoints_are_the_writers_own():
    from juli_backend.repositories import tiktok_credentials as repo

    written = {e for endpoints in repo._OUTCOME_ENDPOINTS.values() for e in endpoints}
    assert repo.OUTCOME_ENDPOINTS == written
    assert freshness.OUTCOME_ENDPOINTS is repo.OUTCOME_ENDPOINTS
