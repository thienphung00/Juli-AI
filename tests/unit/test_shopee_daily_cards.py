"""New Shopee cards every day: one shop gets cards sent to the seller, a same-day rerun adds
none, a stale shop and a sample / sandbox shop are skipped, every run leaves one audit record and
expires the unanswered cards first, the Connector's daily run arms the shop chain (stock and skip
ticks do not), and the 02:03 UTC beat entry exists. SQLite; synthetic."""

from __future__ import annotations

from datetime import datetime, timedelta
from types import SimpleNamespace
from typing import Any

import pytest
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import async_sessionmaker

from juli_backend.models.ops import OpsAuditLog
from juli_backend.models.shop_proposals import ShopProposal
from juli_backend.services.shopee_recommendations import daily_generation as daily
from juli_backend.services.shopee_recommendations import ranking, service
from juli_backend.workers.celery_app import celery_app
from juli_backend.workers.tasks import shopee_daily_cards as task_module
from tests.support.api import client_for
from tests.support.shopee_reco import AS_OF, seed_reco_shop
from tests.unit.test_ingest_connector_ticks import TICK, _token_headers
from tests.unit.test_ingest_gateway import _paired_client, _shopee_tenant


@pytest.fixture(autouse=True)
def no_minimum_version(monkeypatch):
    """These tests post made-up older versions; the minimum-version gate has its own tests."""
    monkeypatch.setenv("CONNECTOR_MIN_VERSION", "0.0.0")


NOW = datetime(AS_OF.year, AS_OF.month, AS_OF.day, 3, 0) + timedelta(days=1)


@pytest.fixture(autouse=True)
def band_off(monkeypatch):
    monkeypatch.setattr("juli_backend.services.forecast.triggers.clears_band", lambda *a: True)


async def _count(session, shop_id, **where):
    stmt = select(func.count()).select_from(ShopProposal).where(ShopProposal.shop_id == shop_id)
    for k, v in where.items():
        stmt = stmt.where(getattr(ShopProposal, k) == v)
    return await session.scalar(stmt)


async def test_a_shop_gets_cards_sent_and_a_same_day_rerun_adds_none(session):
    seeded = await seed_reco_shop(session)
    await session.commit()
    first = await daily.run_shop(session, seeded.shop_id, now=NOW)
    await session.commit()
    assert first.status == "done"
    assert first.generated >= 1 and first.sent == first.generated
    cycle = daily.cycle_key(daily.local_day(NOW))
    total = await _count(session, seeded.shop_id, cycle=cycle)
    assert total == first.generated
    assert await _count(session, seeded.shop_id, cycle=cycle, status="sent") == total
    again = await daily.run_shop(session, seeded.shop_id, now=NOW)
    assert again.status == "already_done"
    assert await _count(session, seeded.shop_id) == total


async def test_a_stale_shop_gets_no_cards_and_a_skip_reason(session):
    seeded = await seed_reco_shop(session)
    await session.commit()
    result = await daily.run_shop(session, seeded.shop_id, now=NOW + timedelta(days=30))
    assert result.status == "stale"
    assert result.reason is not None and result.reason.startswith("orders_through_")
    assert await _count(session, seeded.shop_id) == 0


@pytest.mark.parametrize("kind", ["sample", "sandbox"])
async def test_sample_and_sandbox_shops_are_skipped(session, kind):
    seeded = await seed_reco_shop(session)
    seeded.shop.kind = kind
    await session.commit()
    result = await daily.run_shop(session, seeded.shop_id, now=NOW)
    assert result.status == "not_real"
    assert await _count(session, seeded.shop_id) == 0


async def test_the_reserved_sample_id_is_skipped_even_when_kind_is_real(session):
    seeded = await seed_reco_shop(session)
    seeded.shop.shopee_shop_id = "990000000001"
    await session.commit()
    assert (await daily.run_shop(session, seeded.shop_id, now=NOW)).status == "not_real"


async def test_the_daily_run_tick_arms_the_chain_and_stock_and_skip_ticks_do_not(
    session, monkeypatch
):
    """ETL-R2: the daily-run tick hands the shop's chain an input event (its cards step runs
    after gold); it never sends the card task straight to a worker."""
    from juli_backend.services.ingest import events

    sent: list[Any] = []
    monkeypatch.setattr(celery_app, "send_task", lambda *a, **k: sent.append(a))
    got: list[Any] = []
    monkeypatch.setattr(events, "_dispatcher", got.extend)
    user, shop = await _shopee_tenant(session)
    app, code = await _paired_client(session, shop, user)
    async with client_for(app) as ext:
        auth = await _token_headers(ext, code)
        stock = await ext.post(
            "/v1/ingest/connector-ticks", json={**TICK, "trigger": "stock"}, headers=auth
        )
        skip = await ext.post(
            "/v1/ingest/connector-ticks",
            json={**TICK, "kind": "skip", "result": "backfill_busy", "outcomes": {}},
            headers=auth,
        )
        assert stock.status_code == 202 and skip.status_code == 202
        assert [e for e in got if e.dataset == events.SHOP_INPUTS] == []
        daily_run = await ext.post("/v1/ingest/connector-ticks", json=TICK, headers=auth)
    assert daily_run.status_code == 202
    assert sent == []
    assert [(e.shop_id, e.platform) for e in got if e.dataset == events.SHOP_INPUTS] == [
        (shop.id, "shopee")
    ]


async def test_a_broker_failure_never_fails_the_tick(session, monkeypatch):
    from juli_backend.services.ingest import events

    def boom(*_a, **_k):
        raise ConnectionError("broker down")

    monkeypatch.setattr(events, "_dispatcher", boom)
    user, shop = await _shopee_tenant(session)
    app, code = await _paired_client(session, shop, user)
    async with client_for(app) as ext:
        auth = await _token_headers(ext, code)
        r = await ext.post("/v1/ingest/connector-ticks", json=TICK, headers=auth)
    assert r.status_code == 202


# ------------------------------------------------------------- one record per run (F6a)


async def _records(session, shop_id) -> list[dict]:
    rows = await session.scalars(
        select(OpsAuditLog)
        .where(OpsAuditLog.shop_id == shop_id, OpsAuditLog.action == daily.ACTION_DAILY_CARDS)
        .order_by(OpsAuditLog.at)
    )
    return [row.after for row in rows]


async def test_every_run_leaves_one_record_with_its_counts(session):
    seeded = await seed_reco_shop(session)
    await session.commit()
    sid = seeded.shop_id
    first = await daily.run_shop(session, sid, now=NOW, trigger="connector_daily_run")
    await session.commit()
    [record] = await _records(session, sid)
    assert record == {
        "day": daily.local_day(NOW).isoformat(),
        "trigger": "connector_daily_run",
        "status": "done",
        "generated": first.generated,
        "sent": first.sent,
        "expired": 0,
        "skipped": first.skipped,
        "held_products": 0,
        "reason": None,
        "overdue": 0,  # D375: the lifecycle step's counts
        "closed": 0,
    }
    assert first.generated >= 1 and all(n > 0 for n in first.skipped.values())
    await daily.run_shop(session, sid, now=NOW + timedelta(minutes=5))
    await session.commit()
    _, again = await _records(session, sid)
    assert (again["status"], again["generated"], again["sent"]) == ("already_done", 0, 0)


async def test_a_run_that_makes_no_card_still_leaves_a_record(session, monkeypatch):
    seeded = await seed_reco_shop(session)
    await session.commit()
    sid = seeded.shop_id
    await daily.run_shop(session, sid, now=NOW + timedelta(days=30))
    await session.commit()
    [stale] = await _records(session, sid)
    assert (stale["status"], stale["generated"], stale["sent"]) == ("stale", 0, 0)
    assert stale["reason"].startswith("orders_through_")
    # the next day the cards already out are open twins (duplicate rule): 0 new cards, and the
    # record says why; D375 (batch 9): no card holds its product any more
    first = await daily.run_shop(session, sid, now=NOW)
    monkeypatch.setattr(daily.forecast_base, "stale_marker", lambda *a: None)
    second = await daily.run_shop(session, sid, now=NOW + timedelta(days=1))
    await session.commit()
    assert first.generated >= 1 and (second.status, second.generated) == ("done", 0)
    day = daily.local_day(NOW + timedelta(days=1)).isoformat()
    [last] = [r for r in await _records(session, sid) if r["day"] == day]
    assert (last["status"], last["generated"]) == ("done", 0)
    assert last["held_products"] == second.held_products == 0
    assert second.skipped.get("duplicate_open", 0) >= 1


def test_the_skip_counts_name_each_reason_once_and_leave_out_zeros():
    report = service.GenerationReport(as_of=AS_OF)
    report.skipped_refusals.update({"price": 2, "below_band:flash_sale": 1, "below_band:title": 2})
    report.rank = ranking.RankResult([], [], {"locked_by_plan": 4, "out_of_stock": 0}, {}, "x")
    report.skipped_duplicates, report.over_limit = 1, 3
    assert report.skip_counts() == {
        "below_band": 3,
        "duplicate_open": 1,
        "locked_by_plan": 4,
        "over_daily_limit": 3,
        "refused": 2,
    }


async def test_a_sample_shop_leaves_no_record(session):
    seeded = await seed_reco_shop(session)
    seeded.shop.kind = "sample"
    await session.commit()
    await daily.run_shop(session, seeded.shop_id, now=NOW)
    await session.commit()
    assert await _records(session, seeded.shop_id) == []


# ----------------------------------------------------- unanswered cards expire in the run (F6b)


async def test_the_daily_run_expires_unanswered_cards_even_with_stale_data(session):
    seeded = await seed_reco_shop(session)
    await session.commit()
    sid = seeded.shop_id
    first = await daily.run_shop(session, sid, now=NOW)
    await session.commit()
    day6 = await daily.run_shop(session, sid, now=NOW + timedelta(days=6, hours=23))
    assert day6.expired == 0
    day7 = await daily.run_shop(session, sid, now=NOW + timedelta(days=7))
    await session.commit()
    assert (day7.status, day7.expired) == ("stale", first.sent)
    assert await _count(session, sid, status="sent") == 0
    assert (await _records(session, sid))[-1]["expired"] == first.sent


async def test_the_run_expires_first_and_then_makes_the_next_cards(session, monkeypatch):
    seeded = await seed_reco_shop(session)
    await session.commit()
    sid = seeded.shop_id
    first = await daily.run_shop(session, sid, now=NOW)
    await session.commit()
    monkeypatch.setattr(daily.forecast_base, "stale_marker", lambda *a: None)
    week = await daily.run_shop(session, sid, now=NOW + timedelta(days=7))
    await session.commit()
    assert week.expired == first.sent
    # owner #276 (changed by b1201d-fix1 D5; this test used to expect them back the same day):
    # the same changes are held for 7 days after they expired ...
    assert week.skipped.get("expired_recently") == first.sent
    assert week.sent == week.generated
    later = await daily.run_shop(session, sid, now=NOW + timedelta(days=14, hours=1))
    await session.commit()
    # ... then no lock and no open duplicate is left, so they can be proposed again
    assert later.generated >= 1 and later.sent == later.generated
    assert await _count(session, sid, status="sent") == later.sent


async def test_a_failed_generation_keeps_the_expiry_and_records_the_failure(engine, monkeypatch):
    factory = async_sessionmaker(engine, expire_on_commit=False)
    async with factory() as session:
        seeded = await seed_reco_shop(session)
        sid = seeded.shop_id
        await session.commit()
    first = await daily.run_one(factory, sid, "daily_beat", now=NOW)

    async def broken(*_a, **_k):
        raise RuntimeError("a value that must not be logged")

    monkeypatch.setattr(daily.service, "generate_cards", broken)
    monkeypatch.setattr(daily.forecast_base, "stale_marker", lambda *a: None)
    result = await daily.run_one(factory, sid, "daily_beat", now=NOW + timedelta(days=7))
    assert (result.status, result.reason, result.expired) == ("failed", "RuntimeError", first.sent)
    async with factory() as session:
        assert await _count(session, sid, status="sent") == 0
        last = (await _records(session, sid))[-1]
    assert (last["status"], last["reason"], last["generated"]) == ("failed", "RuntimeError", 0)
    assert last["expired"] == first.sent


async def test_a_failed_expiry_still_makes_the_days_cards_and_records_the_failure(
    session, monkeypatch
):
    seeded = await seed_reco_shop(session)
    await session.commit()

    async def broken(*_a, **_k):
        raise RuntimeError("boom")

    monkeypatch.setattr(daily.service, "expire_old", broken)
    result = await daily.run_shop(session, seeded.shop_id, now=NOW)
    await session.commit()
    assert (result.status, result.reason, result.expired) == ("failed", "RuntimeError", 0)
    assert result.sent == await _count(session, seeded.shop_id, status="sent") >= 1
    [record] = await _records(session, seeded.shop_id)
    assert (record["status"], record["sent"]) == ("failed", result.sent)


async def test_the_fleet_run_counts_a_failed_shop(engine, monkeypatch):
    factory = async_sessionmaker(engine, expire_on_commit=False)
    async with factory() as session:
        seeded = await seed_reco_shop(session)
        sid = seeded.shop_id
        await session.commit()

    async def broken(*_a, **_k):
        raise RuntimeError("boom")

    async def one_shop(_session):
        return [SimpleNamespace(shop_id=sid, platform="shopee")]

    monkeypatch.setattr(daily.service, "generate_cards", broken)
    monkeypatch.setattr(daily, "list_shops", one_shop)
    summary = await daily.run_all(factory, now=NOW)
    assert (summary.shops, summary.done, summary.failed) == (1, 0, 1)


def test_the_daily_cards_are_a_chain_step_after_the_gold_rebuild():
    """ETL-R2 (spec v7 §6.3): no 02:03 UTC beat; the cards run as the ``cards`` step of each
    shop's chain, after its gold rebuild (the W2 gate). The task stays for the Connector-run
    trigger (ticks route)."""
    from juli_backend.workers import shop_chain

    assert "shopee-daily-cards" not in celery_app.conf.beat_schedule
    assert task_module.SHOPEE_DAILY_CARDS_TASK in celery_app.tasks
    assert shop_chain.STEPS.index("cards") > shop_chain.STEPS.index("gold")
