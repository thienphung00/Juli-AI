"""ETL-B5 t3: the chain's ``card_sync`` step and its one setting (spec G-1217 v3 §6.3, restate D1).

- the step sits right after ``bottleneck`` (it reads the end day that step just wrote);
- ``BOTTLENECK_CARD_SYNC_PLATFORMS`` is a platform kill switch (D690), read per call, default
  ``shopee``; empty = card sync off everywhere and every shop keeps today's cards step;
- the switch is per shop (D690, D853): the owner's ``bottleneck_engine`` shop rule
  (``shop_rules.bottleneck_engine_on``), NOT the ETL-R5 cut-over ``decision_read_switches``
  (which the backfill sets itself; most tests set it ON to prove it decides nothing here), read
  once per chain run before card sync; a failed read is OFF. A shop NOT switched on gets its
  engine cards hidden (shadow: off the seller list, Chat and the backfill comparison) and the
  old daily generation in full (verify F1); a switched-on shop gets visible engine cards and the
  daily generation without its bottleneck path (opportunity, listing and KOL passes go on), also
  on a day card sync failed (verify F2: the engine owns that shop's bottleneck cards);
- TikTok is not wired (the chain never calls the TikTok emission): naming it logs and changes
  nothing;
- the job reads the shop's Settings window (``engine_window``), the end day ``bottleneck`` wrote
  and the previous end day's rows;
- the log line carries counts only, never a money figure.
Synthetic shops and figures only.
"""

from __future__ import annotations

import logging
import uuid
from datetime import UTC, date, datetime, timedelta
from types import SimpleNamespace
from typing import Any

import pytest
from sqlalchemy import select

from juli_backend.core.config import card_sync as card_sync_config
from juli_backend.domains.decisions import reader as decisions_reader
from juli_backend.jobs import shop_chain
from juli_backend.models.decision_cards import DecisionCard, DecisionReadSwitch
from juli_backend.repositories.bottleneck_signals import BottleneckSignalsRepo
from juli_backend.services.ops.staff import StaffMember
from juli_backend.services.shop_rules import rules as shop_rules
from juli_backend.services.shopee_recommendations import daily_generation
from tests.support.builders import make_tenant
from tests.unit.test_b18_metric_windows import _Factory

pytestmark = pytest.mark.anyio

ENV = card_sync_config.CARD_SYNC_PLATFORMS_ENV
#: the Ops operator who turns the owner's switch (D853: only an active operator may)
OPERATOR = StaffMember(
    id=uuid.uuid4(), email="operator@example.com", role="operator", active=True, user_id=None
)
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


async def _shop(session, platform="shopee", *, switched=True, mirrored=True, **overrides):
    """``switched``: the owner's switch (``bottleneck_engine``) on; ``mirrored``: the ETL-R5
    cut-over row (``decision_read_switches``), ON by default: it must decide nothing in B5."""
    _, shop = await make_tenant(session, platform=platform, tiktok_shop_id=None, **overrides)
    if mirrored:
        session.add(
            DecisionReadSwitch(shop_id=shop.id, switched_at=NOW.replace(tzinfo=None), cards=0)
        )
    if switched:
        await shop_rules.set_bottleneck_engine(session, shop.id, on=True, by=OPERATOR, user_id=None)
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

    async def generation(factory, shop_id, trigger, *, now, bottleneck=True):
        seen.append("daily_generation" if bottleneck else "daily_generation:no_bottleneck")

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
        (None, True, False),
        ("", False, False),
        ("shopee", True, False),
        (" Shopee , tiktok ", True, True),
        ("tiktok", False, True),
        ("on", False, False),
    ],
)
def test_the_kill_switch_is_per_platform_and_shopee_by_default(monkeypatch, raw, shopee, tiktok):
    if raw is None:
        monkeypatch.delenv(ENV, raising=False)
    else:
        monkeypatch.setenv(ENV, raw)
    assert card_sync_config.card_sync_on("shopee") is shopee
    assert card_sync_config.card_sync_on("tiktok") is tiktok


# -- OFF: today's behaviour ------------------------------------------------------------------


@pytest.mark.parametrize("switched", [True, False])
async def test_kill_switch_empty_is_todays_behaviour_on_every_shop(
    session, monkeypatch, calls, switched
):
    monkeypatch.setenv(ENV, "")
    shop = await _shop(session, switched=switched)
    await _store(session, shop.id, 7, END, [_signal("item-1", "ctor", 1), _marker()])
    ctx = await _chain(session, _ctx(shop))
    assert calls == ["backfill", "daily_generation"]
    assert await _cards(session, shop.id) == []
    assert "card_sync" not in ctx and "engine_cards_visible" not in ctx


async def test_off_for_shopee_when_only_tiktok_is_named(session, monkeypatch, calls):
    monkeypatch.setenv(ENV, "tiktok")
    shop = await _shop(session)
    await _store(session, shop.id, 7, END, [_signal("item-1", "ctor", 1), _marker()])
    await _chain(session, _ctx(shop))
    assert calls == ["backfill", "daily_generation"]
    assert await _cards(session, shop.id) == []


# -- ON for Shopee, a switched-on shop --------------------------------------------------------


async def test_on_card_sync_runs_and_the_old_generation_is_skipped(
    session, monkeypatch, calls, caplog
):
    monkeypatch.delenv(ENV, raising=False)  # the default: shopee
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
    assert calls == ["backfill", "daily_generation:no_bottleneck"]
    cards = await _cards(session, shop.id)
    assert sorted((c.item_id, c.metric, c.status) for c in cards) == [
        ("item-1", "ctor", "sent"),
        ("item-2", "views", "sent"),
    ]
    assert [decisions_reader.is_shadow(c) for c in cards] == [False, False]
    assert ctx["engine_cards_visible"] is True and ctx["card_sync"]["shadow"] == 0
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
    assert calls == ["backfill", "daily_generation:no_bottleneck"]


async def test_unswitched_shop_gets_hidden_engine_cards_and_the_old_generation_f1(
    session, monkeypatch, calls
):
    """D690 / verify F1: a shop whose read switch is not set keeps today's cards (the old daily
    generation, bottleneck path included) and the engine cards are written hidden: not on the
    seller's list, not in Chat (no code), not in the decisions backfill's per-status comparison
    (the switch still sets on matching legacy counts)."""
    from juli_backend.domains.decisions import backfill

    monkeypatch.delenv(ENV, raising=False)  # the default: shopee
    shop = await _shop(session, switched=False)
    await _store(session, shop.id, 7, END, [_signal("item-1", "ctor", 1), _marker()])
    ctx = await _chain(session, _ctx(shop))
    assert calls == ["backfill", "daily_generation"]
    (card,) = await _cards(session, shop.id)
    assert (card.item_id, card.metric, card.status, card.code) == ("item-1", "ctor", "sent", None)
    assert decisions_reader.is_shadow(card) is True
    assert ctx["card_sync"]["shadow"] == 1 and ctx["card_sync"]["created"] == 1
    assert ctx["engine_cards_visible"] is False
    assert await decisions_reader.shopee_cards(session, shop.id) == []
    legacy, mirrored = await backfill._cards_per_status(session, shop.id)
    assert legacy == {} and mirrored == {}
    assert await backfill._switch(session, shop.id, None, NOW.replace(tzinfo=None)) is True


async def test_a_shadow_card_turns_visible_once_the_shop_is_switched_on(
    session, monkeypatch, calls
):
    monkeypatch.delenv(ENV, raising=False)
    shop = await _shop(session, switched=False)
    day1 = END + timedelta(1)
    await _store(session, shop.id, 7, END, [_signal("item-1", "ctor", 1), _marker()])
    await _chain(session, _ctx(shop))
    await shop_rules.set_bottleneck_engine(  # the owner, through Ops
        session, shop.id, on=True, by=OPERATOR, user_id=None
    )
    await session.flush()
    await _store(session, shop.id, 7, day1, [_signal("item-1", "ctor", 1), _marker()])
    ctx = await _chain(session, _ctx(shop, end=day1))
    (card,) = await _cards(session, shop.id)
    await session.refresh(card)
    assert decisions_reader.is_shadow(card) is False and card.status == "sent"
    assert ctx["card_sync"]["revealed"] == 1 and ctx["card_sync"]["shadow"] == 0
    assert calls[-1] == "daily_generation:no_bottleneck"


async def test_an_unswitched_shop_whose_card_sync_failed_keeps_the_old_generation(
    session, monkeypatch, calls
):
    monkeypatch.delenv(ENV, raising=False)
    shop = await _shop(session, switched=False)
    from juli_backend.jobs import card_sync as job

    async def boom(*_a, **_k):
        raise RuntimeError("synthetic")

    monkeypatch.setattr(job, "run_shop", boom)
    ctx = await _chain(session, _ctx(shop))
    assert ctx["card_sync"] == {"failed": "RuntimeError"}
    assert calls == ["backfill", "daily_generation"]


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
    # verify F2: a switched-on shop's bottleneck cards are the engine's; a failed day moves none
    # of them and the old bottleneck path stays off (the other passes run)
    assert calls == ["backfill", "daily_generation:no_bottleneck"]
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


# -- the old daily generation without its bottleneck path (D690, switched-on shop) ----------


class _Env:
    """The few reads ``generators.generate`` makes (one product, enough orders, in stock)."""

    locked: dict[str, Any] = {}
    stock_stopped: set[str] = set()
    excluded: set[str] = set()

    def item_ids(self):
        return ["item-1"]

    def orders_of(self, _item):
        return 99

    def stock(self, _item):
        return 5

    def listing_item_ids(self):
        return ["item-1"]


@pytest.fixture
def passes(monkeypatch):
    """Every generator ``generate`` calls, recorded: the bottleneck path (a critical metric's
    generator) and the passes that need no critical metric (opportunity, listing, KOL)."""
    from juli_backend.services.shopee_recommendations import generators, kol_cards
    from juli_backend.services.shopee_recommendations.model import Candidate

    seen: list[str] = []

    def spy(name, kind):
        def gen(*_a, **_k):
            seen.append(name)
            return [Candidate(kind=kind, items=("item-1",))]

        return gen

    monkeypatch.setitem(generators.GENERATORS, "price", (spy("bottleneck:price", "price"), True))
    for name, kind in (
        ("gen_flash_sale", "flash_sale"),
        ("gen_program_registration", "program_registration"),
        ("gen_ads_add_product", "ads_add_product"),
        ("gen_affiliate_target", "affiliate_target_campaign"),
        ("gen_title", "title"),
        ("gen_keyword", "keyword"),
    ):
        monkeypatch.setattr(generators, name, spy(name, kind))
    monkeypatch.setattr(kol_cards, "generate", lambda _env: seen.append("kol") or [])
    return seen


CRITICAL = {"items": [{"product_id": "item-1", "change_kinds": ["price"], "kpi": "cr"}]}


def test_generate_with_its_bottleneck_path_runs_every_pass(passes):
    from juli_backend.services.shopee_recommendations import generators

    kinds = {c.kind for c in generators.generate(_Env(), CRITICAL)}
    assert "bottleneck:price" in passes and "price" in kinds
    assert {"gen_flash_sale", "gen_title", "gen_keyword", "kol"} <= set(passes)


def test_generate_without_its_bottleneck_path_keeps_the_other_passes(passes):
    from juli_backend.services.shopee_recommendations import generators

    kinds = {c.kind for c in generators.generate(_Env(), CRITICAL, bottleneck=False)}
    assert "bottleneck:price" not in passes and "price" not in kinds
    assert {"gen_flash_sale", "gen_ads_add_product", "gen_affiliate_target"} <= set(passes)
    assert {"gen_title", "gen_keyword", "kol"} <= set(passes)
    assert {"flash_sale", "title", "keyword"} <= kinds


@pytest.mark.parametrize("bottleneck", [True, False])
async def test_daily_generation_passes_the_bottleneck_choice_down_to_the_generator(
    session, monkeypatch, bottleneck
):
    """``run_one`` -> ``run_shop`` -> ``_generate`` -> ``generate_cards`` ->
    ``build_candidates`` -> ``generate``: the choice reaches the generator; expiry and the
    lifecycle sweep run either way (D690 (C): old open cards run out under their old rules)."""
    from juli_backend.services.shop_proposals import lifecycle_sweep
    from juli_backend.services.shopee_recommendations import service

    shop = await _shop(session)
    shop.kind = "real"
    await session.flush()
    seen: dict[str, Any] = {"steps": []}

    async def expire(*_a, **_k):
        seen["steps"].append("expire")
        return 0

    async def sweep(*_a, **_k):
        seen["steps"].append("lifecycle")

    async def load_env(*_a, **_k):
        return _GenEnv()

    async def flows(*_a, **_k):
        return {}

    async def executed(*_a, **_k):
        return set()

    def generate(env, critical, *, bottleneck=True):
        seen["bottleneck"] = bottleneck
        return []

    monkeypatch.setattr(service, "expire_old", expire)
    monkeypatch.setattr(lifecycle_sweep, "sweep", sweep)
    monkeypatch.setattr(daily_generation, "load_env", load_env)
    monkeypatch.setattr(daily_generation, "_is_sample", lambda _shop: False)
    monkeypatch.setattr(daily_generation.forecast_base, "last_days", lambda *_a, **_k: None)
    monkeypatch.setattr(daily_generation.forecast_base, "stale_marker", lambda *_a, **_k: None)
    monkeypatch.setattr(service.loaders, "load_flow_series", flows)
    monkeypatch.setattr(service, "executed_days", executed)
    monkeypatch.setattr(service, "build_critical", lambda *_a, **_k: {"items": []})
    monkeypatch.setattr(service.trigger_adapter, "augment_critical", lambda _e, c: c)
    monkeypatch.setattr(service, "generate", generate)

    async def stop(*_a, **_k):  # past the candidates: nothing else matters here
        raise _Stop

    monkeypatch.setattr(service, "store_results", stop)
    await daily_generation.run_one(
        _Factory(session), shop.id, "shop_chain", now=NOW, bottleneck=bottleneck
    )
    assert seen["bottleneck"] is bottleneck
    assert seen["steps"] == ["expire", "lifecycle"]


class _Stop(Exception):
    pass


class _GenEnv:
    funnel_history: list[Any] = []
    today = None
    as_of = END

    # the attribute shape ``build_candidates`` reads: env.view.window.end
    view = SimpleNamespace(window=SimpleNamespace(end=END))

    ctx: dict[str, Any] = {}
    locked: dict[str, Any] = {}


# -- D853 gating: the owner's switch, not the R5 mirror ----------------------------------------


async def test_d853_the_r5_mirror_on_without_the_owner_switch_is_off(session, monkeypatch, calls):
    """The verifier's bug: ``decision_read_switches`` set (the backfill's R5 cut-over), owner
    switch never turned on -> hidden cards and the old bottleneck pass in full."""
    monkeypatch.delenv(ENV, raising=False)
    shop = await _shop(session, switched=False, mirrored=True)
    await _store(session, shop.id, 7, END, [_signal("item-1", "ctor", 1), _marker()])
    ctx = await _chain(session, _ctx(shop))
    assert calls == ["backfill", "daily_generation"]
    (card,) = await _cards(session, shop.id)
    assert decisions_reader.is_shadow(card) is True
    assert ctx["engine_cards_visible"] is False and ctx["card_sync"]["shadow"] == 1


async def test_d853_the_owner_switch_on_without_the_r5_mirror_is_on(session, monkeypatch, calls):
    monkeypatch.delenv(ENV, raising=False)
    shop = await _shop(session, switched=True, mirrored=False)
    await _store(session, shop.id, 7, END, [_signal("item-1", "ctor", 1), _marker()])
    ctx = await _chain(session, _ctx(shop))
    assert calls == ["backfill", "daily_generation:no_bottleneck"]  # only the bottleneck pass stops
    (card,) = await _cards(session, shop.id)
    assert decisions_reader.is_shadow(card) is False
    assert ctx["engine_cards_visible"] is True and ctx["card_sync"]["shadow"] == 0


async def test_d853_the_switch_is_read_once_per_chain_run(session, monkeypatch, calls):
    monkeypatch.delenv(ENV, raising=False)
    shop = await _shop(session, switched=True)
    reads: list[Any] = []
    real = shop_rules.bottleneck_engine_on

    async def counted(s, shop_id):
        reads.append(shop_id)
        return await real(s, shop_id)

    monkeypatch.setattr(shop_rules, "bottleneck_engine_on", counted)
    await _store(session, shop.id, 7, END, [_signal("item-1", "ctor", 1), _marker()])
    await _chain(session, _ctx(shop))
    assert reads == [shop.id]


async def test_d853_a_failed_switch_read_is_off_and_logged(session, monkeypatch, calls, caplog):
    monkeypatch.delenv(ENV, raising=False)
    shop = await _shop(session, switched=True)

    async def broken(*_a, **_k):
        raise RuntimeError("synthetic 987654321")

    monkeypatch.setattr(shop_rules, "bottleneck_engine_on", broken)
    await _store(session, shop.id, 7, END, [_signal("item-1", "ctor", 1), _marker()])
    caplog.set_level(logging.INFO)
    ctx = await _chain(session, _ctx(shop))
    assert calls == ["backfill", "daily_generation"]
    (card,) = await _cards(session, shop.id)
    assert decisions_reader.is_shadow(card) is True
    assert ctx["engine_cards_visible"] is False
    failed = [
        r for r in caplog.records if r.getMessage().startswith("card_sync_switch_read_failed")
    ]
    assert len(failed) == 1 and failed[0].error_type == "RuntimeError"
    assert all("987654321" not in r.getMessage() for r in caplog.records)


async def test_d853_the_sample_shop_is_off(session, monkeypatch, calls):
    from juli_backend.services.sample_shop.catalog import SAMPLE_SHOPEE_SHOP_ID_MIN

    monkeypatch.delenv(ENV, raising=False)
    shop = await _shop(
        session, switched=False, mirrored=True, shopee_shop_id=str(SAMPLE_SHOPEE_SHOP_ID_MIN)
    )
    assert await shop_rules.bottleneck_engine_on(session, shop.id) is False
    await _store(session, shop.id, 7, END, [_signal("item-1", "ctor", 1), _marker()])
    ctx = await _chain(session, _ctx(shop))
    assert ctx["engine_cards_visible"] is False
    assert calls == ["backfill", "daily_generation"]
    assert all(decisions_reader.is_shadow(c) for c in await _cards(session, shop.id))


# -- round 4 / verify F4: every generation entry point respects the owner switch ---------------


def _candidate_stubs(monkeypatch, seen: dict[str, Any]) -> None:
    """``build_candidates``' reads stubbed; ``generate`` records the bottleneck choice; the
    run stops right after the candidates."""
    from juli_backend.services.shopee_recommendations import service

    async def flows(*_a, **_k):
        return {}

    async def executed(*_a, **_k):
        return set()

    def generate(env, critical, *, bottleneck=True):
        seen["bottleneck"] = bottleneck
        return []

    monkeypatch.setattr(service.loaders, "load_flow_series", flows)
    monkeypatch.setattr(service, "executed_days", executed)
    monkeypatch.setattr(service, "build_critical", lambda *_a, **_k: {"items": []})
    monkeypatch.setattr(service.trigger_adapter, "augment_critical", lambda _e, c: c)
    monkeypatch.setattr(service, "generate", generate)


@pytest.mark.parametrize(("switched", "old_pass"), [(True, False), (False, True)])
async def test_f4_ops_generate_respects_the_owner_switch(session, monkeypatch, switched, old_pass):
    """Ops ``POST .../recommendations/generate`` calls ``service.generate_cards`` with no
    bottleneck choice: the switch decides (the sample seed takes the same call)."""
    from juli_backend.services.shopee_recommendations import service

    monkeypatch.delenv(ENV, raising=False)
    shop = await _shop(session, switched=switched)
    seen: dict[str, Any] = {}
    _candidate_stubs(monkeypatch, seen)

    async def load_env(*_a, **_k):
        return _GenEnv()

    async def stop(*_a, **_k):
        raise _Stop

    monkeypatch.setattr(service, "load_env", load_env)
    monkeypatch.setattr(service, "store_results", stop)
    with pytest.raises(_Stop):
        await service.generate_cards(session, shop.id, now=NOW.replace(tzinfo=None))
    assert seen["bottleneck"] is old_pass


@pytest.mark.parametrize(("switched", "old_pass"), [(True, False), (False, True)])
async def test_f4_chat_card_candidates_respect_the_owner_switch(
    session, monkeypatch, switched, old_pass
):
    from juli_backend.services.analytics_agent.cards_service import ServiceCardEngine
    from juli_backend.services.shopee_recommendations import loader

    monkeypatch.delenv(ENV, raising=False)
    shop = await _shop(session, switched=switched)
    seen: dict[str, Any] = {}
    _candidate_stubs(monkeypatch, seen)

    async def load_env(*_a, **_k):
        return _GenEnv()

    monkeypatch.setattr(loader, "load_env", load_env)
    await ServiceCardEngine(_Factory(session), shop.id)._env(END)
    assert seen["bottleneck"] is old_pass


async def test_f4_a_by_hand_daily_run_respects_the_owner_switch(session, monkeypatch):
    """``workers/tasks/shopee_daily_cards`` (off beat, by hand) calls ``run_one`` with no
    choice: on a switched-on shop its bottleneck pass stays off."""
    from juli_backend.services.shop_proposals import lifecycle_sweep
    from juli_backend.services.shopee_recommendations import service

    monkeypatch.delenv(ENV, raising=False)
    shop = await _shop(session, switched=True)
    shop.kind = "real"
    await session.flush()
    seen: dict[str, Any] = {}
    _candidate_stubs(monkeypatch, seen)

    async def nothing(*_a, **_k):
        return 0

    async def load_env(*_a, **_k):
        return _GenEnv()

    async def stop(*_a, **_k):
        raise _Stop

    async def no_sweep(*_a, **_k):
        return None

    monkeypatch.setattr(service, "expire_old", nothing)
    monkeypatch.setattr(lifecycle_sweep, "sweep", no_sweep)
    monkeypatch.setattr(daily_generation, "load_env", load_env)
    monkeypatch.setattr(daily_generation, "_is_sample", lambda _shop: False)
    monkeypatch.setattr(daily_generation.forecast_base, "last_days", lambda *_a, **_k: None)
    monkeypatch.setattr(daily_generation.forecast_base, "stale_marker", lambda *_a, **_k: None)
    monkeypatch.setattr(service, "store_results", stop)
    await daily_generation.run_one(_Factory(session), shop.id, "by_hand", now=NOW)
    assert seen["bottleneck"] is False


async def test_f4_a_failed_switch_read_at_an_entry_point_is_off(session, monkeypatch, caplog):
    from juli_backend.services.shopee_recommendations import service

    monkeypatch.delenv(ENV, raising=False)
    shop = await _shop(session, switched=True)
    seen: dict[str, Any] = {}
    _candidate_stubs(monkeypatch, seen)

    async def broken(*_a, **_k):
        raise RuntimeError("synthetic 987654321")

    monkeypatch.setattr(shop_rules, "bottleneck_engine_on", broken)
    caplog.set_level(logging.INFO)
    await service.build_candidates(session, shop.id, _GenEnv())
    assert seen["bottleneck"] is True  # off: the old pass runs in full
    failed = [
        r for r in caplog.records if r.getMessage().startswith("bottleneck_switch_read_failed")
    ]
    assert len(failed) == 1 and failed[0].error_type == "RuntimeError"
    assert all("987654321" not in r.getMessage() for r in caplog.records)


async def test_f4_the_kill_switch_empty_keeps_the_old_pass_at_every_entry_point(
    session, monkeypatch
):
    from juli_backend.services.shopee_recommendations import service

    monkeypatch.setenv(ENV, "")
    shop = await _shop(session, switched=True)
    seen: dict[str, Any] = {}
    _candidate_stubs(monkeypatch, seen)
    await service.build_candidates(session, shop.id, _GenEnv())
    assert seen["bottleneck"] is True
