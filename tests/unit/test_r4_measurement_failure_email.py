"""R4 round 2 (batch-1227 t1): a measurement failure and the 07:00 stock e-mail.

``measurement`` now runs right before ``alerts``; a step that raises ends the shop's chain, so a
night whose measurement fails also skips ``alerts``. The claim: nothing the seller sees depends
on ``alerts`` having run, because the 07:00 sender reads the chain's ready row only to label the
source ("chain" or "catchup") and computes the day itself.

Real ``run_step`` over the real ``STEPS`` tail, real ``measure_shop_proposals``, real
``job.run_shop``; only the mailer is doubled and ONE failure is injected (the function the
measurement step calls raises). Every night gets its own in-memory SQLite database (the unit
``session`` fixture is SQLite, not Postgres) built from the same synthetic fixture.
"""

from __future__ import annotations

import logging
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import timedelta

from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from juli_backend.database.database import Base
from juli_backend.domains.stock_alert.email import job, links, recipients
from juli_backend.domains.stock_alert.email.mail import StockMail
from juli_backend.domains.stock_alert.facade import ShopeeStockAlertSend
from juli_backend.models.shop_proposals import STATUS_EXECUTED, STATUS_MEASURED
from juli_backend.services.shop_proposals import measurement
from juli_backend.workers import shop_chain
from tests.domains.stock_alert.test_stock_alert_job import FakeMailer
from tests.unit import test_proposal_measurement as pm
from tests.unit.test_r2_shop_chain import _SessionFactory
from tests.unit.test_r4_chain_order_spec import (
    DAY_NOW,
    _ready_rows,
    _seed_shop_with_a_running_card,
    _store_running_card,
)

TAIL = shop_chain.STEPS[shop_chain.STEPS.index("measurement") :]


@asynccontextmanager
async def _own_session():
    """One fresh in-memory SQLite database and session (the unit ``engine`` fixture's recipe)."""
    engine = create_async_engine(
        "sqlite+aiosqlite:///:memory:",
        execution_options={
            "schema_translate_map": {"ops": None, "bronze": None, "gold": None, "silver": None}
        },
    )
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    try:
        async with async_sessionmaker(engine, expire_on_commit=False)() as session:
            yield session
            await session.rollback()
    finally:
        await engine.dispose()


@dataclass
class Night:
    """What one night left behind: the chain's run, the ready row, the card and the mail."""

    ran: list[str]
    stopped_at: str | None
    card_status: str
    ready_rows: list[dict]
    source: str | None
    mails: list[StockMail]
    send_rows: list[dict]


def _seller_view(mail: StockMail, unsubscribe: str) -> dict:
    """Everything the seller sees of one message; the per-recipient link is the same link."""
    return {
        "to": mail.to,
        "bcc": mail.bcc,
        "subject": mail.subject,
        "text": mail.text.replace(unsubscribe, "<unsubscribe>"),
        "html": mail.html.replace(unsubscribe, "<unsubscribe>"),
    }


async def _night(
    monkeypatch, *, fail_measurement: bool, alerts_anyway: bool = False
) -> tuple[Night, list[dict]]:
    """Seed the shop, run the chain's tail in STEPS order (a raising step ends it), then the
    07:00 sender. ``alerts_anyway`` runs ``alerts`` after the failure: the pre-swap night, where
    ``alerts`` had already run when ``measurement`` failed."""
    if not fail_measurement:
        return await _run_night(alerts_anyway)

    async def _boom(*_args, **_kwargs):
        raise RuntimeError("synthetic measurement failure")

    with monkeypatch.context() as patch:  # the injected failure lasts one night
        patch.setattr(measurement, "measure_shop_proposals", _boom)
        return await _run_night(alerts_anyway)


async def _run_night(alerts_anyway: bool) -> tuple[Night, list[dict]]:
    async with _own_session() as session:
        shop, proposal = await _seed_shop_with_a_running_card(session)
        await _store_running_card(session, shop.id, proposal)
        await session.commit()
        assert proposal.status == STATUS_EXECUTED  # running before the chain's measurement step
        factory = _SessionFactory(session)
        ctx = shop_chain.new_context(shop.id, "shopee")
        stopped_at = None
        for name in TAIL:
            try:
                ctx = await shop_chain.run_step(name, factory, ctx, now=DAY_NOW)
            except RuntimeError:
                stopped_at = name
                break
        if alerts_anyway:
            ctx = await shop_chain.run_step("alerts", factory, ctx, now=DAY_NOW)
        await session.refresh(proposal)
        ready = await _ready_rows(session, shop.id)
        mailer = FakeMailer()
        run = await job.run_shop(session, shop.id, now=pm.NOW + timedelta(hours=1), mailer=mailer)
        member = (await recipients.members(session, shop.id))[0]
        unsubscribe = links.unsubscribe_url(shop.id, member.user_id)
        sends = list(await session.scalars(select(ShopeeStockAlertSend)))
        night = Night(
            ran=list(ctx["steps"]),
            stopped_at=stopped_at,
            card_status=proposal.status,
            ready_rows=[r.after for r in ready],
            source=run.source,
            mails=mailer.sent,
            send_rows=[{"kind": s.kind, "rows": s.rows, "recipients": s.recipients} for s in sends],
        )
        return night, [_seller_view(m, unsubscribe) for m in mailer.sent]


async def test_a_measurement_failure_stops_the_chain_before_alerts_and_the_sender_still_sends(
    monkeypatch, caplog
):
    caplog.set_level(logging.INFO)

    night, views = await _night(monkeypatch, fail_measurement=True)

    assert night.stopped_at == "measurement"
    assert night.ran == []  # the chain stopped there: no later step recorded
    assert night.card_status == STATUS_EXECUTED  # the failed measurement flipped nothing
    assert night.ready_rows == []  # alerts did not run: no ready row for the day
    assert night.source == "catchup"
    assert len(night.mails) == 1 and night.mails[0].to == "chu@shop.vn"
    assert night.send_rows[0]["kind"] == "alert" and len(night.send_rows[0]["rows"]) == 1
    assert "catchup" not in views[0]["text"] + views[0]["html"]  # the label is not in the mail
    logged = [r for r in caplog.records if r.getMessage() == "stock_alert_shop_run"]
    assert [r.source for r in logged] == ["catchup"]  # the label goes to the log line only


async def test_the_control_night_runs_through_alerts_and_the_sender_sends(monkeypatch):
    night, _views = await _night(monkeypatch, fail_measurement=False)

    assert night.stopped_at is None
    assert night.ran == list(TAIL)
    assert night.card_status == STATUS_MEASURED  # measurement flipped the card
    assert len(night.ready_rows) == 1
    assert night.source == "chain"
    assert len(night.mails) == 1


async def test_alerts_having_run_or_not_changes_nothing_the_seller_sees(monkeypatch):
    """Same failed-measurement database state, with and without the alerts step in front of the
    07:00 sender: the stored send row and every seller-visible mail field are equal; only the
    internal source label differs."""
    without, views_without = await _night(monkeypatch, fail_measurement=True)
    with_alerts, views_with = await _night(monkeypatch, fail_measurement=True, alerts_anyway=True)

    assert without.ready_rows == [] and len(with_alerts.ready_rows) == 1
    assert (without.source, with_alerts.source) == ("catchup", "chain")
    assert views_without == views_with
    assert without.send_rows == with_alerts.send_rows


async def test_measurement_changes_the_mail_only_through_the_card_it_flips(monkeypatch):
    """The failed night and the control night differ because the card is still running in one
    and measured in the other (its window feeds the alert), not because alerts did not run."""
    failed, views_failed = await _night(monkeypatch, fail_measurement=True)
    control, views_control = await _night(monkeypatch, fail_measurement=False)

    assert (failed.card_status, control.card_status) == (STATUS_EXECUTED, STATUS_MEASURED)
    # failed night: the card still runs, its sales lift lists the variation (4 days left);
    # control night: the card is measured, the variation has 10 days left and nothing is listed
    assert [r["key"] for r in failed.send_rows[0]["rows"]] == ["1:11"]
    assert (failed.send_rows[0]["kind"], control.send_rows[0]["kind"]) == ("alert", "empty")
    assert control.send_rows[0]["rows"] == []
    assert "còn 4 ngày" in views_failed[0]["text"]
    assert "Tất cả SKU còn đủ hàng" in views_control[0]["text"]
    assert views_failed[0]["to"] == views_control[0]["to"]
    assert views_failed[0]["bcc"] == views_control[0]["bcc"]
