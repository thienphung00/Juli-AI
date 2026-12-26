"""ETL-R5 A5: the backfill is triggered, never manual (D684 rule 4).

- the per-shop chain's Shopee ``cards`` step backfills the shop before it generates, and a
  failed backfill never stops the generation;
- a TikTok chain never runs it (D395 fence);
- ``juli_backend.decisions_backfill`` is a registered task, off the beat, with a dry-run read
  path in ``fasttrack/bin/dryrun_job.py``;
- ``jobs.run_shop`` commits one shop; a dry run commits nothing.
"""

from __future__ import annotations

import importlib.util
import sys
import uuid
from contextlib import asynccontextmanager
from datetime import datetime
from pathlib import Path

import pytest
from sqlalchemy import func, select

from juli_backend.jobs import shop_chain

pytestmark = pytest.mark.anyio
REPO = Path(__file__).resolve().parents[3]
NOW = datetime(2026, 12, 20, 3, 0, 0)


def _ctx(platform: str) -> dict:
    return shop_chain.new_context(uuid.uuid4(), platform)


async def test_the_shopee_cards_step_backfills_then_generates(monkeypatch):
    from juli_backend.domains.decisions import jobs
    from juli_backend.services.shopee_recommendations import daily_generation

    calls: list[str] = []

    async def fake_backfill(factory, shop_id, **kw):
        calls.append("backfill")

    async def fake_generate(factory, shop_id, trigger, **kw):
        calls.append("generate")

    monkeypatch.setattr(jobs, "run_shop", fake_backfill)
    monkeypatch.setattr(daily_generation, "run_one", fake_generate)
    await shop_chain.STEP_FNS["cards"](None, _ctx("shopee"), NOW)
    assert calls == ["backfill", "generate"]


async def test_a_failed_backfill_never_stops_the_generation(monkeypatch, caplog):
    from juli_backend.domains.decisions import jobs
    from juli_backend.services.shopee_recommendations import daily_generation

    calls: list[str] = []

    async def failing(factory, shop_id, **kw):
        raise RuntimeError("one shop failed")

    async def fake_generate(factory, shop_id, trigger, **kw):
        calls.append("generate")

    monkeypatch.setattr(jobs, "run_shop", failing)
    monkeypatch.setattr(daily_generation, "run_one", fake_generate)
    await shop_chain.STEP_FNS["cards"](None, _ctx("shopee"), NOW)
    assert calls == ["generate"]
    assert "shop_chain_decisions_backfill_failed" in caplog.text
    assert "1 key" not in caplog.text  # type and frames only


async def test_a_tiktok_chain_never_backfills(monkeypatch):
    from juli_backend.domains.decisions import jobs
    from juli_backend.workers.tasks import tiktok_card_lifecycle

    async def boom(*a, **k):
        raise AssertionError("TikTok must not backfill (D395)")

    ran: list[object] = []

    async def fake_run_shop(factory, shop_id, **kw):
        ran.append(shop_id)

    monkeypatch.setattr(jobs, "run_shop", boom)
    monkeypatch.setattr(tiktok_card_lifecycle, "run_shop", fake_run_shop)
    await shop_chain.STEP_FNS["cards"](None, _ctx("tiktok"), NOW)
    assert len(ran) == 1  # the TikTok lifecycle ran; the decisions backfill did not


def test_the_task_is_registered_off_the_beat_and_dry_runnable():
    from juli_backend.workers.celery_app import celery_app
    from juli_backend.workers.tasks.decisions_backfill import DECISIONS_BACKFILL_TASK

    assert DECISIONS_BACKFILL_TASK in celery_app.tasks
    beat = {e["task"] for e in (celery_app.conf.beat_schedule or {}).values()}
    assert DECISIONS_BACKFILL_TASK not in beat
    assert DECISIONS_BACKFILL_TASK in shop_chain.OFF_BEAT_JOBS
    spec = importlib.util.spec_from_file_location("dryrun_t2", REPO / "fasttrack/bin/dryrun_job.py")
    assert spec is not None and spec.loader is not None
    dryrun = importlib.util.module_from_spec(spec)
    sys.modules["dryrun_t2"] = dryrun  # dataclasses resolve the module by name
    spec.loader.exec_module(dryrun)
    assert DECISIONS_BACKFILL_TASK in dryrun.JOBS


async def test_run_shop_commits_and_a_dry_run_does_not(session, shop):
    from juli_backend.domains.decisions import jobs
    from juli_backend.models.decision_cards import DecisionCard
    from tests.domains.decisions.test_backfill import _legacy

    shop_id = shop.id  # the dry run's rollback expires the fixture's objects
    await _legacy(session, shop_id)
    await session.commit()

    @asynccontextmanager
    async def factory():
        yield session

    dry = await jobs.run_shop(factory, shop_id, dry_run=True)
    n = select(func.count()).select_from(DecisionCard).where(DecisionCard.shop_id == shop_id)
    assert dry.cards == 1 and await session.scalar(n) == 0
    got = await jobs.run_shop(factory, shop_id)
    assert got.cards == 1 and await session.scalar(n) == 1
