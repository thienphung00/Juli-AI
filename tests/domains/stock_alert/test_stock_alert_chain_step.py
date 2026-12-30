"""Stock alert as a chain step (ETL v7 §6.3, A4): compute in the chain, send at 07:00 VN.

The chain's ``alerts`` step (after facts, gold and measurement) computes the day per shop and
marks it ready.
The 07:00 beat ``stock-alert-daily`` stays the ONLY sender: it sends for the shops whose compute
ran today and computes first for a shop that has none. One send row per (shop, day) means a shop
is never mailed twice.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from sqlalchemy import func, select

from juli_backend.domains.stock_alert.email import job
from juli_backend.domains.stock_alert.models.stock_alert import ShopeeStockAlertSend
from juli_backend.workers import shop_chain
from juli_backend.workers.celery_app import celery_app
from tests.domains.stock_alert.test_stock_alert_job import NOW, FakeMailer, _seed_selling, _shop
from tests.support.builders import make_tenant

CHAIN_NOW = datetime(2026, 11, 14, 23, 0, tzinfo=UTC)  # 06:00 GMT+7, before the 07:00 send


class _Factory:
    def __init__(self, session):
        self.session = session

    def __call__(self):
        return self

    async def __aenter__(self):
        return self.session

    async def __aexit__(self, *exc):
        return False


async def _alerts(session, shop_id, platform="shopee"):
    ctx = shop_chain.new_context(shop_id, platform)
    await shop_chain.run_step("alerts", _Factory(session), ctx, now=CHAIN_NOW)
    return ctx


def test_alerts_run_after_facts_gold_and_measurement_and_before_the_record():
    steps = shop_chain.STEPS

    assert steps.index("facts") < steps.index("gold") < steps.index("alerts")
    assert steps.index("cards") < steps.index("measurement") < steps.index("alerts")
    assert steps.index("alerts") < steps.index("record")
    assert "alerts" in shop_chain.STEP_FNS


def test_stock_alert_daily_is_the_only_sender_on_the_clock():
    beat = celery_app.conf.beat_schedule
    senders = [k for k, e in beat.items() if e["task"] == "juli_backend.stock_alert_daily"]

    assert senders == ["stock-alert-daily"]
    assert beat["stock-alert-daily"]["schedule"].hour == {0}  # 00:00 UTC = 07:00 GMT+7
    assert "alerts" not in {e["task"] for e in beat.values()}


async def test_the_alerts_step_computes_and_marks_the_day_ready_but_sends_nothing(
    session, monkeypatch
):
    from juli_backend.domains.stock_alert import facade
    from juli_backend.domains.stock_alert.email import mail

    def _no_mail():
        raise AssertionError("the chain must never send")

    monkeypatch.setattr(mail, "get_stock_mailer", _no_mail)
    _, shop = await _shop(session)
    await _seed_selling(session, shop.id, stock=10)

    await _alerts(session, shop.id)

    assert await facade.day.ready_today(session, shop.id, facade.day.day_of(CHAIN_NOW))
    assert await session.scalar(select(func.count()).select_from(ShopeeStockAlertSend)) == 0


async def test_a_shop_with_alerts_off_gets_no_mark(session):
    from juli_backend.domains.stock_alert import facade

    _, shop = await _shop(session, status=None)

    await _alerts(session, shop.id)

    marked = await facade.day.ready_today(session, shop.id, facade.day.day_of(CHAIN_NOW))
    assert marked is False


async def test_a_tiktok_shop_has_no_alerts_step_work(session):
    from juli_backend.domains.stock_alert import facade

    _, tiktok = await make_tenant(session, platform="tiktok")

    await _alerts(session, tiktok.id, platform="tiktok")

    marked = await facade.day.ready_today(session, tiktok.id, facade.day.day_of(CHAIN_NOW))
    assert marked is False


async def test_the_sender_uses_the_chains_compute_and_sends_once(session):
    """No double send: chain compute (twice) then the 07:00 send (twice) is one mail batch."""
    _, shop = await _shop(session)
    await _seed_selling(session, shop.id, stock=10)
    await _alerts(session, shop.id)
    await _alerts(session, shop.id)
    mailer = FakeMailer()

    first = await job.run_shop(session, shop.id, now=NOW, mailer=mailer)
    again = await job.run_shop(session, shop.id, now=NOW + timedelta(minutes=5), mailer=mailer)

    assert (first.status, first.source, first.sent) == ("done", "chain", 1)
    assert again.status == "already_sent" and len(mailer.sent) == 1
    count = await session.scalar(select(func.count()).select_from(ShopeeStockAlertSend))
    assert count == 1


async def test_a_shop_with_no_compute_that_day_is_still_checked_at_07_00(session):
    _, shop = await _shop(session)
    await _seed_selling(session, shop.id, stock=10)
    mailer = FakeMailer()

    run = await job.run_shop(session, shop.id, now=NOW, mailer=mailer)

    assert (run.status, run.source, run.kind, run.sent) == ("done", "catchup", "alert", 1)


async def test_the_chain_compute_of_yesterday_does_not_count_today(session):
    _, shop = await _shop(session)
    await _seed_selling(session, shop.id, stock=10)
    ctx = shop_chain.new_context(shop.id, "shopee")
    await shop_chain.run_step("alerts", _Factory(session), ctx, now=CHAIN_NOW - timedelta(days=1))

    run = await job.run_shop(session, shop.id, now=NOW, mailer=FakeMailer())

    assert run.source == "catchup"


def test_every_chain_run_lists_the_alerts_step():
    """No light mode since the R2 verifier fixes: event and catch-up runs both run every step."""
    assert "alerts" in shop_chain.STEPS
    assert not hasattr(shop_chain, "steps_for")
