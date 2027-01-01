"""R4 (batch-1227 t1): the chain's ``measurement`` step runs right before ``alerts`` (spec §6.3).

A card that flips executed -> measured in ``measurement`` must already be out of the alert's card
windows when ``alerts`` computes the day, so the chain's ready row says what the 07:00 sender
computes. The order is read from the real ``STEPS`` and from the chain the worker really builds.
Synthetic shop only (the ``session`` fixture is SQLite, not Postgres).
"""

from __future__ import annotations

import uuid
from datetime import UTC, date, timedelta

from sqlalchemy import select

from juli_backend.domains.stock_alert import facade
from juli_backend.domains.stock_alert.email import job
from juli_backend.models.ops import OpsAuditLog
from juli_backend.models.shop_proposals import STATUS_EXECUTED, STATUS_MEASURED
from juli_backend.models.stock_alert import ShopeeStockHistory
from juli_backend.services.shopee_recommendations import store
from juli_backend.workers import shop_chain
from juli_backend.workers.tasks import shop_chain as chain_tasks
from tests.domains.stock_alert.test_stock_alert_job import FakeMailer, _item, _line, _shop
from tests.unit import test_proposal_measurement as pm
from tests.unit.test_r2_shop_chain import _SessionFactory

#: spec G-1217-etl-two-platform v7 §6.3, stated once for this file (less its ``data_check`` step,
#: removed by rule A, S1 D684: ``stale`` now comes from the engine's own days)
SPEC_ORDER = (
    "facts",
    "gold",
    "windows",
    "bottleneck",
    "card_sync",  # ETL-B5 (spec G-1217-bottleneck-engine v3 §6.3)
    "signals",
    "cards",
    "measurement",
    "alerts",
    "market",
    "record",
)


def test_the_real_steps_are_in_the_spec_order_with_measurement_right_before_alerts():
    steps = shop_chain.STEPS

    assert steps == SPEC_ORDER
    assert steps.index("alerts") == steps.index("measurement") + 1


def test_the_chain_the_worker_builds_runs_the_spec_order():
    ctx = shop_chain.new_context(uuid.uuid4(), "shopee")

    built = [t.kwargs["step"] for t in chain_tasks.build_chain(ctx).tasks]

    assert built == list(SPEC_ORDER)
    assert built.index("alerts") == built.index("measurement") + 1


# -- the chain's ready row equals the 07:00 sender's day ----------------------------------------

DAY_NOW = pm.NOW.replace(tzinfo=UTC)  # 2026-03-25 10:00 GMT+7
TODAY = date(2026, 3, 25)


async def _seed_shop_with_a_running_card(session):
    """One variation selling 2 a day with 20 in stock (10 days left, over the 7-day line) and an
    executed, verified card on its product whose result window runs through today and beyond."""
    _, shop = await _shop(session)
    red = _item(shop.id, "1", "11", "Áo thun", "Đỏ")
    red.seller_sku = "AT-DO"
    session.add_all([_item(shop.id, "1", "", "Áo thun"), red])
    for n in range(30):
        session.add(_line(shop.id, n, TODAY - timedelta(days=n + 1)))
    session.add(
        ShopeeStockHistory(
            shop_id=shop.id,
            item_id="1",
            variation_id="11",
            read_at=pm.NOW - timedelta(hours=2),
            sellable=20,
            available=20,
        )
    )
    proposal = await pm._executed(session, shop, kind="voucher", item_id="1")
    for index, clicks in enumerate(pm.WEEKLY):  # 8 weeks before day 0, then 7 days after it
        for offset in range(7):
            day = pm.DAY0 - timedelta(7 * (8 - index)) + timedelta(offset)
            session.add(pm._metric(shop.id, day, clicks, item_id="1"))
    for offset in range(1, 8):
        session.add(pm._metric(shop.id, pm.DAY0 + timedelta(offset), 120, item_id="1"))
    await session.flush()
    return shop, proposal


async def test_the_chain_ready_row_equals_what_the_sender_computes_after_a_card_flips(session):
    shop, proposal = await _seed_shop_with_a_running_card(session)
    await _store_running_card(session, shop.id, proposal)
    await session.commit()
    assert proposal.status == STATUS_EXECUTED  # running before the chain's measurement step
    factory = _SessionFactory(session)
    ctx = shop_chain.new_context(shop.id, "shopee")

    for name in sorted(("alerts", "measurement"), key=shop_chain.STEPS.index):
        ctx = await shop_chain.run_step(name, factory, ctx, now=DAY_NOW)

    await session.refresh(proposal)
    assert proposal.status == STATUS_MEASURED  # measurement flipped the card inside the chain
    ready = await _ready_rows(session, shop.id)
    assert len(ready) == 1
    sent = await job.run_shop(
        session, shop.id, now=pm.NOW + timedelta(hours=1), mailer=FakeMailer()
    )
    assert sent.source == "chain"
    assert (ready[0].after["kind"], ready[0].after["rows"]) == (sent.kind, sent.rows)


async def _ready_rows(session, shop_id):
    return list(
        await session.scalars(
            select(OpsAuditLog).where(
                OpsAuditLog.action == facade.day.READY_ACTION, OpsAuditLog.shop_id == shop_id
            )
        )
    )


async def _store_running_card(session, shop_id, proposal):
    """The proposal's reco card: product 1, result window day 0 .. day 0 + 20 (still running
    today), +2 orders a day (4 units a day on this variation)."""
    card = {
        "title": "Synthetic voucher",
        "reason": "Synthetic reason.",
        "change_kind": "flash_sale",
        "family": "promo",
        "scope": {"product_ids": ["1"], "level": "product"},
        "change": {"change_kind": "flash_sale", "before": {}, "after": {}},
        "inputs": {},
        "measurement_plan": {"planned_days": 21},
        "result": {
            "own": {
                "dates": {
                    "from": pm.DAY0.isoformat(),
                    "to": (pm.DAY0 + timedelta(20)).isoformat(),
                    "days": 21,
                },
                "days": 21,
                "delta": {"orders": {"p50": 42}},
            }
        },
    }
    await store.save_card(
        session, shop_id, card, cycle=proposal.cycle, position=1, now=pm.NOW, existing=proposal
    )
