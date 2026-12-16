"""A3 (batch 1216, t2): a failed day rebuild leaves its days marked outdated, on every path
that calls ``rebuild_days``. Synthetic ids only."""

from __future__ import annotations

from datetime import date, datetime

import pytest
from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError

from juli_backend.models import ShopeeShopMetricsDaily
from juli_backend.services.ingest import tiktok_canonical
from juli_backend.services.shopee_analytics import materialize
from tests.unit.test_w3_t1_tiktok_layer4 import D1, D3, D4, seed_tiktok_shop

DAYS = [D1, D3, D4]


async def _boom(*_a, **_k):
    raise SQLAlchemyError("permission denied for table source_metrics_daily")


async def _rows_v(session, shop_id) -> dict[date, object]:
    rows = await session.execute(
        select(ShopeeShopMetricsDaily.day, ShopeeShopMetricsDaily.detail)
        .where(ShopeeShopMetricsDaily.shop_id == shop_id)
        .execution_options(populate_existing=True)
    )
    return {d: (detail or {}).get(materialize.ROWS_VERSION_KEY) for d, detail in rows.all()}


async def _seeded(session):
    shop = await seed_tiktok_shop(session)
    await materialize.backfill_shop(session, shop.id)
    await session.commit()
    before = await _rows_v(session, shop.id)
    assert {before[d] for d in DAYS} == {materialize.ROWS_VERSION}
    return shop


async def test_a_failed_write_hook_leaves_its_days_outdated(session, monkeypatch):
    shop = await _seeded(session)
    monkeypatch.setattr(materialize, "_upsert_sources", _boom)
    await materialize.after_ingest(
        session, shop.id, platform="tiktok", dataset="analytics", start=D1, end=D4
    )
    await session.commit()
    found = await _rows_v(session, shop.id)
    assert {found[d] for d in DAYS} == {materialize.OUTDATED_MARK}


async def test_a_failed_record_touched_days_leaves_its_days_outdated(session, monkeypatch):
    shop = await _seeded(session)
    monkeypatch.setattr(materialize, "_upsert_sources", _boom)
    await tiktok_canonical.record_touched_days(session, shop.id, frozenset(DAYS))
    await session.commit()
    found = await _rows_v(session, shop.id)
    assert {found[d] for d in DAYS} == {materialize.OUTDATED_MARK}


async def test_a_failed_nightly_rebuild_recent_leaves_its_days_outdated(session, monkeypatch):
    shop = await _seeded(session)
    monkeypatch.setattr(materialize, "_upsert_sources", _boom)
    assert await materialize.rebuild_recent(session, shop.id, today=D4) == 0
    await session.commit()
    found = await _rows_v(session, shop.id)
    assert {found[d] for d in DAYS} == {materialize.OUTDATED_MARK}


async def test_a_failed_rebuild_outdated_keeps_its_days_outdated(session, monkeypatch):
    shop = await _seeded(session)
    await materialize.mark_outdated(session, shop.id, DAYS)
    await session.commit()
    monkeypatch.setattr(materialize, "_upsert_sources", _boom)
    assert await materialize.rebuild_outdated(session, shop.id) == 0
    await session.commit()
    found = await _rows_v(session, shop.id)
    assert {found[d] for d in DAYS} == {materialize.OUTDATED_MARK}


async def test_a_success_leaves_the_current_version(session):
    shop = await _seeded(session)
    assert await materialize.rebuild_recent(session, shop.id, today=D4) == 4
    await session.commit()
    found = await _rows_v(session, shop.id)
    assert {found[d] for d in DAYS} == {materialize.ROWS_VERSION}


@pytest.mark.parametrize("n", [0])
def test_marker_is_not_a_real_version(n):
    assert materialize.OUTDATED_MARK == n != materialize.ROWS_VERSION


async def test_a_failed_shopee_nightly_rebuild_shop_leaves_its_days_outdated(session, monkeypatch):
    from juli_backend.services.shopee_analytics import nightly

    shop = await _seeded(session)
    monkeypatch.setattr(materialize, "_upsert_sources", _boom)
    with pytest.raises(SQLAlchemyError):  # still raises: the walk counts and logs it
        await nightly.rebuild_shop(session, shop.id, today=D4, days=90)
    await session.rollback()  # the walk's session ends without a commit of its own
    found = await _rows_v(session, shop.id)
    assert {found[d] for d in DAYS} == {materialize.OUTDATED_MARK}


async def _details(session, shop_id) -> dict:
    rows = await session.execute(
        select(ShopeeShopMetricsDaily.day, ShopeeShopMetricsDaily.detail)
        .where(ShopeeShopMetricsDaily.shop_id == shop_id)
        .execution_options(populate_existing=True)
    )
    return {d: detail or {} for d, detail in rows.all()}


async def test_the_first_mark_stamps_outdated_at_and_a_remark_keeps_it(session):
    shop = await _seeded(session)
    assert all(
        materialize.OUTDATED_AT_KEY not in v for v in (await _details(session, shop.id)).values()
    )
    await materialize.mark_outdated(session, shop.id, [D1])
    first = (await _details(session, shop.id))[D1][materialize.OUTDATED_AT_KEY]
    assert datetime.fromisoformat(first).tzinfo is not None  # UTC ISO-8601
    await materialize.mark_outdated(session, shop.id, [D1])
    again = await _details(session, shop.id)
    assert again[D1][materialize.OUTDATED_AT_KEY] == first
    assert materialize.OUTDATED_AT_KEY not in again[D3]


async def test_a_good_rebuild_clears_outdated_at(session):
    shop = await _seeded(session)
    await materialize.mark_outdated(session, shop.id, DAYS)
    assert await materialize.rebuild_outdated(session, shop.id) == 3
    after = await _details(session, shop.id)
    assert all(materialize.OUTDATED_AT_KEY not in after[d] for d in DAYS)
    assert {after[d][materialize.ROWS_VERSION_KEY] for d in DAYS} == {materialize.ROWS_VERSION}
