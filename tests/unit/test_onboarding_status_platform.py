"""Owner #135: the onboarding strip follows the API poll (``shop_ingestion_state``). A Shopee
shop (read by the Connector) has no steps, so it never sits at "bước 1/3". Synthetic data."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from juli_backend.models.ingestion import QUICK_SCAN_RUNNING, ShopIngestionState
from juli_backend.services.onboarding.status import has_onboarding, onboarding_status
from tests.support.builders import make_tenant

NOW = datetime(2026, 11, 30, 9, 0)


async def test_a_shopee_shop_has_no_onboarding_steps(session):
    _, shop = await make_tenant(session, platform="shopee", tiktok_shop_id=None)
    body = await onboarding_status(session, shop.id, now=NOW.replace(tzinfo=UTC))
    assert body["active"] is False and body["label"] is None
    assert body["steps"] == [] and body["current_step"] is None
    assert body["poll_interval_seconds"] is None and body["shop_id"] == str(shop.id)


async def test_a_shopee_shop_with_a_stray_state_row_still_has_no_steps(session):
    _, shop = await make_tenant(session, platform="shopee", tiktok_shop_id=None)
    session.add(
        ShopIngestionState(
            shop_id=shop.id, status="fast_running", history_chunks_done=0,
            history_empty_chunks=0, quick_scan_status=QUICK_SCAN_RUNNING,
            quick_scan_started_at=NOW - timedelta(minutes=1),
        )
    )  # fmt: skip
    await session.flush()
    body = await onboarding_status(session, shop.id, now=NOW.replace(tzinfo=UTC))
    assert body["active"] is False and body["steps"] == []


async def test_a_tiktok_shop_keeps_its_three_steps(session):
    _, shop = await make_tenant(session)  # TikTok (the default platform)
    no_state = await onboarding_status(session, shop.id, now=NOW.replace(tzinfo=UTC))
    assert no_state["active"] is True and len(no_state["steps"]) == 3
    assert no_state["label"] == "Juli đang đọc dữ liệu shop · bước 1/3"
    session.add(
        ShopIngestionState(
            shop_id=shop.id, status="fast_running", history_chunks_done=0,
            history_empty_chunks=0, quick_scan_status=QUICK_SCAN_RUNNING,
            quick_scan_started_at=NOW - timedelta(minutes=1),
            fast_started_at=NOW - timedelta(minutes=1),
        )
    )  # fmt: skip
    await session.flush()
    body = await onboarding_status(session, shop.id, now=NOW.replace(tzinfo=UTC))
    assert body["active"] is True and body["current_step"] == 1
    assert {s["key"]: s["status"] for s in body["steps"]}["quick_scan"] == "running"


def test_the_steps_follow_the_api_read_route():
    assert has_onboarding("tiktok") and not has_onboarding("shopee")
    assert has_onboarding(None)  # the shop row is not visible: the old read
