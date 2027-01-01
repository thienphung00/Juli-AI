"""t6a A7 (S1 ruling 2026-12-30 point 5): the extra re-derive is TRIGGERED, never a manual step: the
nightly catch-up's gold step runs it for a Shopee shop before the shop's 14-day gold rebuild, so the
rebuild reads the restored silver; an event run (a post) does not run it."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime

from juli_backend.jobs import shop_chain
from juli_backend.services.ingest import extra_rederive

NOW = datetime(2026, 12, 30, 19, 0, tzinfo=UTC)


def _patch(monkeypatch, *, on: bool = True) -> list[str]:
    """``on``: the owner's switch (S1, D684); off unless set."""
    calls: list[str] = []
    if on:
        monkeypatch.setenv(extra_rederive.ENV_FLAG, "true")
    else:
        monkeypatch.delenv(extra_rederive.ENV_FLAG, raising=False)

    async def rederive(factory, shop_id, *, now):
        calls.append("rederive")
        return extra_rederive.RederiveResult()

    async def catchup(factory, shop_id, *, now):
        calls.append("catchup_gold")

    monkeypatch.setattr(extra_rederive, "run_shop", rederive)
    monkeypatch.setattr(shop_chain, "_shopee_catchup_gold", catchup)
    return calls


async def test_catchup_gold_runs_rederive_before_the_window_rebuild(monkeypatch):
    calls = _patch(monkeypatch)
    ctx = shop_chain.new_context(uuid.uuid4(), shop_chain.SHOPEE, mode=shop_chain.MODE_CATCHUP)
    await shop_chain._gold(None, ctx, NOW)
    assert calls == ["rederive", "catchup_gold"]


async def test_an_event_run_does_not_rederive(monkeypatch):
    calls = _patch(monkeypatch)
    ctx = shop_chain.new_context(uuid.uuid4(), shop_chain.SHOPEE)
    await shop_chain._gold(None, ctx, NOW)
    assert calls == []


async def test_restored_days_are_rebuilt_before_the_window_and_reach_the_windows_step(
    monkeypatch,
):
    """A restored day can lie before the 14-day window: the step rebuilds it itself and hands it
    on in ``gold_days`` (the windows step's changed days)."""
    from datetime import date

    calls: list[object] = []
    restored_day = date(2026, 12, 17)

    async def rederive(factory, shop_id, *, now):
        calls.append("rederive")
        return extra_rederive.RederiveResult(rows=1, days={restored_day})

    async def rebuild(factory, shop_id, days):
        calls.append(("rebuild", tuple(days)))

    async def catchup(factory, shop_id, *, now):
        calls.append("catchup_gold")

    monkeypatch.setenv(extra_rederive.ENV_FLAG, "true")
    monkeypatch.setattr(extra_rederive, "run_shop", rederive)
    monkeypatch.setattr(shop_chain, "_rebuild_restored", rebuild)
    monkeypatch.setattr(shop_chain, "_shopee_catchup_gold", catchup)
    ctx = shop_chain.new_context(uuid.uuid4(), shop_chain.SHOPEE, mode=shop_chain.MODE_CATCHUP)
    await shop_chain._gold(None, ctx, NOW)
    assert calls == ["rederive", ("rebuild", (restored_day,)), "catchup_gold"]
    assert ctx["gold_days"] == ["2026-12-17"]


async def test_switch_off_by_default_runs_no_rederive_and_logs_one_line(monkeypatch, caplog):
    """S1 (D684): the first real heal writes to prod, so it waits for the owner. Unset, the
    catch-up does exactly what base did (no re-derive call, so no write) and logs one line."""
    import logging

    calls = _patch(monkeypatch, on=False)
    ctx = shop_chain.new_context(uuid.uuid4(), shop_chain.SHOPEE, mode=shop_chain.MODE_CATCHUP)
    with caplog.at_level(logging.INFO, logger=shop_chain.logger.name):
        await shop_chain._gold(None, ctx, NOW)
    assert calls == ["catchup_gold"]
    assert "gold_days" not in ctx
    assert [r.getMessage() for r in caplog.records if "rederive" in r.getMessage()] == [
        "rederive: off (awaiting owner approval)"
    ]


def test_the_switch_reads_the_env_and_defaults_off(monkeypatch):
    monkeypatch.delenv(extra_rederive.ENV_FLAG, raising=False)
    assert extra_rederive.ENV_FLAG == "EXTRA_REDERIVE_ENABLED"
    assert extra_rederive.enabled() is False
    for value, want in (("true", True), ("1", True), ("0", False), ("false", False), ("", False)):
        monkeypatch.setenv(extra_rederive.ENV_FLAG, value)
        assert extra_rederive.enabled() is want
