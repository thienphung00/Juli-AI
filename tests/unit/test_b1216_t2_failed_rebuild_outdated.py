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
    """ETL-R2: the hook emits ``shop.ingested``; the chain's gold step rebuilds (and fails)."""
    from juli_backend.services.ingest import events
    from juli_backend.workers import shop_chain

    shop = await _seeded(session)
    monkeypatch.setattr(materialize, "_upsert_sources", _boom)
    await tiktok_canonical.record_touched_days(session, shop.id, frozenset(DAYS))
    await shop_chain.apply_gold(session, shop.id, events.take_pending(session))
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
    await session.commit()  # the walk commits the mark (next test goes through the walk)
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


class _Walk:
    """A session factory over the test's one session; leaving it without a commit rolls back."""

    def __init__(self, session) -> None:
        self.session = session

    def __call__(self) -> _Walk:
        return self

    async def __aenter__(self):
        return self.session

    async def __aexit__(self, *exc: object) -> None:
        await self.session.rollback()


async def test_the_shopee_walk_commits_a_failed_shops_mark_and_goes_on(session, monkeypatch):
    from juli_backend.database.tenant_context import with_shop_scope
    from juli_backend.services.shopee_analytics import nightly

    bad, good = await _seeded(session), await _seeded(session)
    real = materialize._upsert_sources

    async def only_bad_fails(sess, shop_id, *args, **kwargs):
        if shop_id == bad.id:
            raise SQLAlchemyError("permission denied for table source_metrics_daily")
        return await real(sess, shop_id, *args, **kwargs)

    async def shops(_session):
        return [bad.id, good.id]

    monkeypatch.setattr(materialize, "_upsert_sources", only_bad_fails)
    for shop in (bad, good):  # make the good shop's days stale so a rebuild is visible
        await materialize.mark_outdated(session, shop.id, DAYS)
    await session.commit()
    report = await nightly.run_shopee_rebuild(
        _Walk(session), today=D4, enumerate_fn=shops, scope=with_shop_scope
    )
    assert report.failed == 1 and report.shops == 2
    marks = await _rows_v(session, bad.id)
    assert {marks[d] for d in DAYS} == {materialize.OUTDATED_MARK}
    details = await _details(session, bad.id)
    assert all(materialize.OUTDATED_AT_KEY in details[d] for d in DAYS)
    rebuilt = await _rows_v(session, good.id)
    assert {rebuilt[d] for d in DAYS} == {materialize.ROWS_VERSION}
