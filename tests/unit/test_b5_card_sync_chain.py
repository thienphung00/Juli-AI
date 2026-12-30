"""ETL-B5 t3: the chain's ``card_sync`` step and its one setting (spec G-1217 v3 §6.3, restate D1).

- the step sits right after ``bottleneck`` (it reads the end day that step just wrote);
- ``BOTTLENECK_CARD_SYNC_PLATFORMS`` (default empty: OFF for both platforms), read per call:
  OFF = the old Shopee daily generation runs in the ``cards`` step and card sync does nothing;
  ON for Shopee = the reverse (the expiry and lifecycle close rules still run); per platform;
- TikTok is not wired (the chain never calls the TikTok emission): naming it logs and changes
  nothing;
- the job reads the shop's Settings window (``engine_window``), the end day ``bottleneck`` wrote
  and the previous end day's rows, and only runs for a shop whose read switch is set;
- the log line carries counts only, never a money figure.
Synthetic shops and figures only.
"""

from __future__ import annotations

import logging
from datetime import UTC, date, datetime, timedelta
from typing import Any

import pytest
from sqlalchemy import select

from juli_backend.core.config import card_sync as card_sync_config
from juli_backend.jobs import shop_chain
from juli_backend.models.decision_cards import DecisionCard, DecisionReadSwitch
from juli_backend.repositories.bottleneck_signals import BottleneckSignalsRepo
from juli_backend.services.shop_rules import rules as shop_rules
from juli_backend.services.shopee_recommendations import daily_generation
from tests.support.builders import make_tenant
from tests.unit.test_b18_metric_windows import _Factory

pytestmark = pytest.mark.anyio

ENV = card_sync_config.CARD_SYNC_PLATFORMS_ENV
END = date(2026, 12, 20)
NOW = datetime(2026, 12, 21, 3, tzinfo=UTC)


def _signal(item: str, metric: str, rank: int, gmv: str = "987654321") -> dict[str, Any]:
    return {
        "platform": "shopee", "level": "product", "item_id": item, "metric": metric,
        "status": "signal", "rank": rank, "kind": "funnel", "path": "a", "current": "0.05",
        "reference": "0.1", "bound": "0.08", "sigma": "0.01", "drop_pct": 50.0,
        "delta_gmv": gmv, "delta_profit": None, "share_of_period_gmv": 0.05,
        "explained_share": None, "strategies": [], "hidden_strategies": [], "notes": [],
        "engine_version": "test", "stale": False,
    }  # fmt: skip


def _marker(stale: bool | None = False) -> dict[str, Any]:
    return {
        "platform": "shopee", "level": "shop", "item_id": "", "metric": "__judged__",
        "status": "judged", "engine_version": "test", "stale": stale,
    }  # fmt: skip


async def _shop(session, platform="shopee", *, switched=True):
    _, shop = await make_tenant(session, platform=platform, tiktok_shop_id=None)
    if switched:
        session.add(
            DecisionReadSwitch(shop_id=shop.id, switched_at=NOW.replace(tzinfo=None), cards=0)
        )
    await session.flush()
    return shop


async def _store(session, shop_id, n, end, rows) -> None:
    from decimal import Decimal

    def fix(r):
        out = dict(r)
        for k in ("current", "reference", "bound", "sigma", "delta_gmv"):
            if isinstance(out.get(k), str):
                out[k] = Decimal(out[k])
        return out

    await BottleneckSignalsRepo(session).replace(shop_id, n, end, [fix(r) for r in rows])
    await session.flush()


def _ctx(shop, platform="shopee", end=END, windows=(7, 30, 90)):
    ctx = shop_chain.new_context(shop.id, platform)
    ctx["bottleneck"] = {str(n): {"end_day": end.isoformat()} for n in windows}
    return ctx


async def _cards(session, shop_id):
    return list(
        (await session.scalars(select(DecisionCard).where(DecisionCard.shop_id == shop_id))).all()
    )


@pytest.fixture
def calls(monkeypatch):
    """The ``cards`` step's collaborators, recorded (the old generation, the close rules, the
    decisions backfill, the TikTok tick)."""
    seen: list[str] = []

    async def generation(factory, shop_id, trigger, *, now):
        seen.append("daily_generation")

    async def close_rules(factory, shop_id, platform, *, now):
        seen.append(f"close_rules:{platform}")

    async def backfill(factory, shop_id):
        seen.append("backfill")

    async def tick(factory, shop_id, *, now):
        seen.append("tiktok_tick")

    from juli_backend.domains.decisions import facade as decisions
    from juli_backend.workers.tasks import tiktok_card_lifecycle

    monkeypatch.setattr(daily_generation, "run_one", generation)
    monkeypatch.setattr(shop_chain, "run_close_rules", close_rules)
    monkeypatch.setattr(decisions.jobs, "run_shop", backfill)
    monkeypatch.setattr(tiktok_card_lifecycle, "run_shop", tick)
    return seen


async def _chain(session, ctx):
    for name in ("card_sync", "cards"):
        ctx = await shop_chain.run_step(name, _Factory(session), ctx, now=NOW)
    return ctx


# -- order -----------------------------------------------------------------------------------


def test_the_step_sits_right_after_bottleneck_and_before_the_reco_signals():
    steps = shop_chain.STEPS
    assert steps.index("card_sync") == steps.index("bottleneck") + 1
    assert steps.index("signals") == steps.index("card_sync") + 1
    assert shop_chain.STEP_FNS["card_sync"].__name__ == "_card_sync"


# -- the setting -----------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("raw", "shopee", "tiktok"),
    [
        (None, False, False),
        ("", False, False),
        ("shopee", True, False),
        (" Shopee , tiktok ", True, True),
        ("tiktok", False, True),
        ("on", False, False),
    ],
)
def test_the_setting_is_per_platform_and_off_by_default(monkeypatch, raw, shopee, tiktok):
    if raw is None:
        monkeypatch.delenv(ENV, raising=False)
    else:
        monkeypatch.setenv(ENV, raw)
    assert card_sync_config.card_sync_on("shopee") is shopee
    assert card_sync_config.card_sync_on("tiktok") is tiktok


# -- OFF: today's behaviour ------------------------------------------------------------------


async def test_off_the_old_generation_runs_and_card_sync_does_nothing(session, monkeypatch, calls):
    monkeypatch.delenv(ENV, raising=False)
    shop = await _shop(session)
    await _store(session, shop.id, 7, END, [_signal("item-1", "ctor", 1), _marker()])
    ctx = await _chain(session, _ctx(shop))
    assert calls == ["backfill", "daily_generation"]
    assert await _cards(session, shop.id) == []
    assert "card_sync" not in ctx and not ctx.get("card_sync_on")


async def test_off_for_shopee_when_only_tiktok_is_named(session, monkeypatch, calls):
    monkeypatch.setenv(ENV, "tiktok")
    shop = await _shop(session)
    await _store(session, shop.id, 7, END, [_signal("item-1", "ctor", 1), _marker()])
    await _chain(session, _ctx(shop))
    assert calls == ["backfill", "daily_generation"]
    assert await _cards(session, shop.id) == []


# -- ON for Shopee -----------------------------------------------------------------------------


async def test_on_card_sync_runs_and_the_old_generation_is_skipped(
    session, monkeypatch, calls, caplog
):
    monkeypatch.setenv(ENV, "shopee")
    shop = await _shop(session)
    await _store(
        session,
        shop.id,
        7,
        END,
        [_signal("item-1", "ctor", 1), _signal("item-2", "views", 2), _marker()],
    )
    caplog.set_level(logging.INFO)
    ctx = await _chain(session, _ctx(shop))
    assert calls == ["backfill", "close_rules:shopee"]
    cards = await _cards(session, shop.id)
    assert sorted((c.item_id, c.metric, c.status) for c in cards) == [
        ("item-1", "ctor", "sent"),
        ("item-2", "views", "sent"),
    ]
    assert ctx["card_sync"]["created"] == 2 and ctx["card_sync"]["window_days"] == 7
    done = [r for r in caplog.records if r.getMessage() == "card_sync_done"]
    assert len(done) == 1 and done[0].card_sync_created == 2
    assert all("987654321" not in repr(r.__dict__) for r in caplog.records)


async def test_on_the_card_sync_step_reads_the_settings_window(session, monkeypatch, calls):
    monkeypatch.setenv(ENV, "shopee")
    shop = await _shop(session)
    await shop_rules.set_rule(
        session,
        shop.id,
        rule_key=shop_rules.ENGINE_WINDOW,
        scope_ref=None,
        value=30,
        set_by="seller",
        set_by_user_id=None,
    )
    await _store(session, shop.id, 7, END, [_signal("item-1", "ctor", 1), _marker()])
    await _store(session, shop.id, 30, END, [_signal("item-9", "views", 1), _marker()])
    ctx = await _chain(session, _ctx(shop))
    assert [(c.item_id, c.metric) for c in await _cards(session, shop.id)] == [("item-9", "views")]
    assert ctx["card_sync"]["window_days"] == 30


async def test_on_the_previous_end_day_closes_after_two_clear_days(session, monkeypatch, calls):
    monkeypatch.setenv(ENV, "shopee")
    shop = await _shop(session)
    day0, day1, day2 = END, END + timedelta(1), END + timedelta(2)
    await _store(session, shop.id, 7, day0, [_signal("item-1", "ctor", 1), _marker()])
    await _chain(session, _ctx(shop, end=day0))
    await _store(session, shop.id, 7, day1, [_marker()])
    await _chain(session, _ctx(shop, end=day1))
    assert [c.status for c in await _cards(session, shop.id)] == ["sent"]
    await _store(session, shop.id, 7, day2, [_marker()])
    ctx = await _chain(session, _ctx(shop, end=day2))
    assert ctx["card_sync"]["resolved"] == 1
    assert [(c.status, c.withdrawn_reason) for c in await _cards(session, shop.id)] == [
        ("withdrawn", "resolved")
    ]


async def test_on_a_stale_marker_creates_nothing(session, monkeypatch, calls):
    monkeypatch.setenv(ENV, "shopee")
    shop = await _shop(session)
    await _store(session, shop.id, 7, END, [_signal("item-1", "ctor", 1), _marker(stale=True)])
    ctx = await _chain(session, _ctx(shop))
    assert await _cards(session, shop.id) == []
    assert ctx["card_sync"]["skipped_stale"] == 1


async def test_on_tiktok_null_stale_counts_as_not_stale(session, monkeypatch, calls):
    """TikTok's marker ``stale`` is NULL (not checked): read as not stale (restate, report)."""
    from juli_backend.jobs import card_sync as job

    shop = await _shop(session)
    await _store(session, shop.id, 7, END, [_signal("item-1", "ctor", 1), _marker(stale=None)])
    day = await job.judged_day(BottleneckSignalsRepo(session), shop.id, 7, END)
    assert day is not None and day.stale is False


async def test_on_but_the_bottleneck_step_wrote_nothing_moves_nothing(session, monkeypatch, calls):
    monkeypatch.setenv(ENV, "shopee")
    shop = await _shop(session)
    await _store(session, shop.id, 7, END, [_signal("item-1", "ctor", 1), _marker()])
    ctx = shop_chain.new_context(shop.id, "shopee")
    ctx["bottleneck"] = {"7": None, "30": None, "90": {"failed": "RuntimeError"}}
    ctx = await _chain(session, ctx)
    assert await _cards(session, shop.id) == []
    assert ctx["card_sync"]["not_judged"] == 1
    assert calls == ["backfill", "close_rules:shopee"]


async def test_on_a_shop_whose_read_switch_is_not_set_is_skipped(session, monkeypatch, calls):
    """A card-sync card has no legacy row: on an unswitched shop it would keep the decisions
    backfill's per-status counts apart forever, so the shop is skipped until it is switched."""
    monkeypatch.setenv(ENV, "shopee")
    shop = await _shop(session, switched=False)
    await _store(session, shop.id, 7, END, [_signal("item-1", "ctor", 1), _marker()])
    ctx = await _chain(session, _ctx(shop))
    assert await _cards(session, shop.id) == []
    assert ctx["card_sync"]["skipped_not_switched"] == 1


async def test_on_a_failure_is_logged_and_never_stops_the_chain(
    session, monkeypatch, calls, caplog
):
    monkeypatch.setenv(ENV, "shopee")
    shop = await _shop(session)
    from juli_backend.jobs import card_sync as job

    async def boom(*_a, **_k):
        raise RuntimeError("synthetic 987654321")

    monkeypatch.setattr(job, "run_shop", boom)
    caplog.set_level(logging.INFO)
    ctx = await _chain(session, _ctx(shop))
    assert ctx["card_sync"] == {"failed": "RuntimeError"}
    assert calls == ["backfill", "close_rules:shopee"]  # still ON: no old generation
    assert all("987654321" not in r.getMessage() for r in caplog.records)


# -- TikTok ----------------------------------------------------------------------------------


@pytest.mark.parametrize("raw", [None, "tiktok", "shopee,tiktok"])
async def test_tiktok_keeps_todays_card_step_and_card_sync_is_not_wired(
    session, monkeypatch, calls, caplog, raw
):
    if raw is None:
        monkeypatch.delenv(ENV, raising=False)
    else:
        monkeypatch.setenv(ENV, raw)
    shop = await _shop(session, "tiktok")
    await _store(session, shop.id, 7, END, [_signal("item-1", "ctor", 1), _marker(None)])
    caplog.set_level(logging.INFO)
    await _chain(session, _ctx(shop, "tiktok"))
    assert calls == ["tiktok_tick"]
    assert await _cards(session, shop.id) == []
    wired = [r for r in caplog.records if r.getMessage() == "card_sync_platform_not_wired"]
    assert len(wired) == (0 if raw is None else 1)
