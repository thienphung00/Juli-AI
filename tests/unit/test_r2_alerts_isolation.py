"""t2 verifier F1 / F2: the chain's ``alerts`` step never stops the chain, and marks a shop's day
ready at most once per GMT+7 day. Synthetic shops only (SQLite)."""

from __future__ import annotations

import logging
from datetime import UTC, datetime, timedelta

from sqlalchemy import func, select

from juli_backend.domains.stock_alert import facade
from juli_backend.models.ops import OpsAuditLog
from juli_backend.workers import shop_chain
from tests.domains.stock_alert.test_stock_alert_job import _seed_selling, _shop
from tests.unit.test_r2_shop_chain import _fns, _SessionFactory

CHAIN_NOW = datetime(2026, 11, 14, 23, 0, tzinfo=UTC)  # 06:00 GMT+7


async def _marks(session, shop_id) -> int:
    return await session.scalar(
        select(func.count())
        .select_from(OpsAuditLog)
        .where(OpsAuditLog.action == facade.day.READY_ACTION, OpsAuditLog.shop_id == shop_id)
    )


async def test_a_failing_stock_compute_still_lets_market_and_record_run(
    session, monkeypatch, caplog
):
    async def boom(*args, **kwargs):
        raise ValueError("a client value that must never reach the log")

    monkeypatch.setattr(facade.day, "compute_day", boom)
    _, shop = await _shop(session)
    ran: list[tuple[str, str]] = []
    fns = _fns(ran)
    fns["alerts"] = shop_chain.STEP_FNS["alerts"]
    ctx = shop_chain.new_context(shop.id, "shopee")
    with caplog.at_level(logging.ERROR):
        await shop_chain.run_inline(
            _SessionFactory(session),
            ctx,
            now_fn=lambda: CHAIN_NOW,
            step_fns=fns,
        )
    names = [n for _, n in ran]
    # the real alerts step is not in ``ran``: the steps after it are the last two
    assert names[-2:] == ["market", "record"]
    assert names.index("measurement") < len(names) - 2
    text = " ".join(r.getMessage() + str(r.__dict__) for r in caplog.records)
    assert "ValueError" in text and str(shop.id) in text
    assert "client value" not in text


async def test_two_runs_on_one_day_leave_one_ready_mark(session):
    _, shop = await _shop(session)
    await _seed_selling(session, shop.id, stock=10)
    for minutes in (0, 90):
        ctx = shop_chain.new_context(shop.id, "shopee")
        await shop_chain.run_step(
            "alerts", _SessionFactory(session), ctx, now=CHAIN_NOW + timedelta(minutes=minutes)
        )
    assert await _marks(session, shop.id) == 1
