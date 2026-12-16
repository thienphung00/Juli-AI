"""Batch 1216 A4: the daily Ops alert also lists every shop (Shopee and TikTok) with a stored
day marked outdated (``rows_v`` = ``OUTDATED_MARK``) for more than 48 h (``built_at``)."""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta
from decimal import Decimal

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker

from juli_backend.models.ops import OpsAuditLog
from juli_backend.models.shopee_metrics import ShopeeShopMetricsDaily
from juli_backend.services.ingest import freshness
from juli_backend.services.ops.access import ops_role
from juli_backend.services.shopee_analytics import materialize
from tests.support.builders import make_tenant

NOW = datetime(2026, 12, 16, 3, 30, tzinfo=UTC)
TODAY_VN = date(2026, 12, 16)


@pytest.fixture(autouse=True)
def _env(monkeypatch):
    monkeypatch.setenv("CONNECTOR_MIN_VERSION", "0.0.0")


async def _day(
    session,
    shop,
    day: date,
    *,
    rows_v: int,
    built_hours_ago: float,
    marked_hours_ago: float | None = None,
) -> None:
    built = NOW.replace(tzinfo=None) - timedelta(hours=built_hours_ago)
    detail = {materialize.ROWS_VERSION_KEY: rows_v}
    if marked_hours_ago is not None:
        marked = NOW - timedelta(hours=marked_hours_ago)
        detail[materialize.OUTDATED_AT_KEY] = marked.isoformat()
    session.add(
        ShopeeShopMetricsDaily(
            shop_id=shop.id,
            day=day,
            order_type="confirmed",
            gmv=Decimal(1),
            complete=True,
            detail=detail,
            built_at=built,
        )
    )
    await session.flush()


async def _rows(session, shop_id):
    async with ops_role(session):
        return list(
            (
                await session.execute(
                    select(OpsAuditLog).where(
                        OpsAuditLog.action == freshness.ALERT_ACTION,
                        OpsAuditLog.shop_id == shop_id,
                    )
                )
            ).scalars()
        )


async def test_a_day_outdated_for_3_days_is_listed_and_audited(session):
    _u, shop = await make_tenant(session, platform="tiktok")
    await _day(
        session, shop, date(2026, 12, 9), rows_v=materialize.OUTDATED_MARK, built_hours_ago=72
    )
    after = await freshness.alert_shop(session, shop.id, now=NOW, connector=False)
    assert after is not None
    assert after["outdated_days"]["count"] == 1
    assert after["outdated_days"]["days"] == ["2026-12-09"]
    assert len(await _rows(session, shop.id)) == 1


async def test_a_fresh_outdated_day_is_not_listed(session):
    _u, shop = await make_tenant(session, platform="tiktok")
    await _day(
        session, shop, date(2026, 12, 15), rows_v=materialize.OUTDATED_MARK, built_hours_ago=10
    )
    assert await freshness.alert_shop(session, shop.id, now=NOW, connector=False) is None
    assert await _rows(session, shop.id) == []


async def test_a_current_day_and_an_old_version_day_are_not_listed(session):
    _u, shop = await make_tenant(session, platform="tiktok")
    await _day(
        session, shop, date(2026, 12, 8), rows_v=materialize.ROWS_VERSION, built_hours_ago=200
    )
    assert await freshness.alert_shop(session, shop.id, now=NOW, connector=False) is None


async def test_a_shopee_shop_without_connector_token_is_covered(session):
    _u, shop = await make_tenant(session, platform="shopee", tiktok_shop_id=None)
    await _day(
        session, shop, date(2026, 12, 1), rows_v=materialize.OUTDATED_MARK, built_hours_ago=500
    )
    after = await freshness.alert_shop(session, shop.id, now=NOW, connector=False)
    assert after is not None and after["outdated_days"]["count"] == 1


async def test_second_run_the_same_vn_day_writes_no_second_row(session):
    _u, shop = await make_tenant(session, platform="tiktok")
    await _day(
        session, shop, date(2026, 12, 9), rows_v=materialize.OUTDATED_MARK, built_hours_ago=72
    )
    assert await freshness.alert_shop(session, shop.id, now=NOW, connector=False) is not None
    assert await freshness.alert_shop(session, shop.id, now=NOW, connector=False) is None
    assert len(await _rows(session, shop.id)) == 1


def test_the_mail_has_its_own_section_and_no_seller_text():
    shop_id = __import__("uuid").uuid4()
    after = {
        "day": "2026-12-16",
        "outdated_days": {"count": 2, "days": ["2026-12-08"], "oldest": "2026-12-08"},
    }
    subject, body = freshness.alert_body([(shop_id, after)])
    assert "48 giờ" in body and str(shop_id) in body and "08/12/2026" in body
    assert "Ngày dữ liệu" in body
    assert "ngày sắp hết hạn đọc" not in body
    assert "1 shop" in subject


async def test_run_all_covers_both_platforms_and_one_failure_does_not_stop_the_rest(
    session, engine, monkeypatch
):
    _u, tiktok = await make_tenant(session, platform="tiktok")
    _u, bad = await make_tenant(session, platform="shopee", tiktok_shop_id=None)
    _u, shopee = await make_tenant(session, platform="shopee", tiktok_shop_id=None)
    for s in (tiktok, bad, shopee):
        await _day(
            session, s, date(2026, 12, 9), rows_v=materialize.OUTDATED_MARK, built_hours_ago=72
        )
    await session.commit()
    real = freshness.stale_outdated_days

    async def flaky(sess, shop_id, **kw):
        if shop_id == bad.id:
            raise RuntimeError("boom")
        return await real(sess, shop_id, **kw)

    monkeypatch.setattr(freshness, "stale_outdated_days", flaky)
    factory = async_sessionmaker(engine, expire_on_commit=False)
    got = await freshness.run_all(factory, now=NOW, send=False)
    assert got["shops"] == 3 and got["failed"] == 1 and got["alerts"] == 2
    again = await freshness.run_all(factory, now=NOW, send=False)
    assert again["alerts"] == 0 and again["failed"] == 1  # one row per shop per VN day


async def test_outdated_at_decides_not_built_at(session):
    _u, shop = await make_tenant(session, platform="tiktok")
    mark = materialize.OUTDATED_MARK
    await _day(
        session, shop, date(2026, 12, 1), rows_v=mark, built_hours_ago=720, marked_hours_ago=10
    )
    assert await freshness.stale_outdated_days(session, shop.id, now=NOW) == []
    await _day(
        session, shop, date(2026, 12, 2), rows_v=mark, built_hours_ago=720, marked_hours_ago=72
    )
    assert await freshness.stale_outdated_days(session, shop.id, now=NOW) == [date(2026, 12, 2)]


async def test_no_outdated_at_falls_back_to_built_at(session):
    _u, shop = await make_tenant(session, platform="tiktok")
    await _day(
        session, shop, date(2026, 12, 3), rows_v=materialize.OUTDATED_MARK, built_hours_ago=72
    )
    assert await freshness.stale_outdated_days(session, shop.id, now=NOW) == [date(2026, 12, 3)]


@pytest.mark.parametrize("junk", ["garbage", "", 123, {"a": 1}, "2026-13-45", None])
async def test_a_malformed_outdated_at_falls_back_to_built_at(session, junk):
    assert freshness._marked_at(junk) is None
    _u, shop = await make_tenant(session, platform="tiktok")
    await _day(
        session, shop, date(2026, 12, 4), rows_v=materialize.OUTDATED_MARK, built_hours_ago=72
    )
    row = (
        await session.execute(
            select(ShopeeShopMetricsDaily).where(ShopeeShopMetricsDaily.shop_id == shop.id)
        )
    ).scalar_one()
    row.detail = {**row.detail, materialize.OUTDATED_AT_KEY: junk}
    await session.flush()
    assert await freshness.stale_outdated_days(session, shop.id, now=NOW) == [date(2026, 12, 4)]
