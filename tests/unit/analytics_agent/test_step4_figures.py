"""T1 (cards-chat, owner #128): step 4 hands every figure a frame shows, in the field names of
`frames.contract`; the frames compute nothing. D1 ads, D2 voucher plan, D3 voucher analysis.

Synthetic figures only (the bank's seeded shop for the engine-backed ones); no paid call."""

from __future__ import annotations

import json
import typing
from datetime import date
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest

from juli_backend.services.analytics_agent import advisor, routing, step4, summary
from juli_backend.services.analytics_agent.data_service import (
    _idle_of,
    _own_orders,
    merge_campaigns,
)
from juli_backend.services.analytics_agent.frames import contract
from tests.unit.analytics_agent.fakes import FakeCardEngine, version
from tests.unit.analytics_agent.test_advisor import _ctx


class _W:
    cur = (date(2026, 10, 1), date(2026, 10, 7))

    def label(self) -> str:
        return "7 ngày qua"


def _keys(td: Any) -> set[str]:
    return set(typing.get_type_hints(td))


def _camp(**kw: Any) -> dict[str, Any]:
    base = {
        "key": "c1",
        "name": "Chiến dịch A",
        "spend": Decimal(100_000),
        "gmv": Decimal(400_000),
        "before_ads": Decimal(160_000),
        "items": {"p1": Decimal(100_000)},
        "own_orders": Decimal(10),
        "gmv_all": Decimal(580_000),
        "profit_per_order": Decimal(16_000),
        "running": True,
        "under_budget_days": [],
        "known_cost_vi": "trên 12 đơn có chi phí, 80 % GMV",
    }
    return {**base, **kw}


# ------------------------------------------------------------------ D1 ads


def test_ads_campaign_figures_use_the_contract_names_and_owner_121() -> None:
    row = merge_campaigns([_camp()])[0]
    c = step4.ads_campaign(row)
    assert set(c) == _keys(contract.AdsCampaign)
    assert c["roas_own"] == pytest.approx(4.0)  # own products' GMV ÷ spend
    assert c["roas_shopee"] == pytest.approx(5.8)  # Shopee's all-credited GMV ÷ spend
    assert c["own_orders"] == 10  # Shopee's direct_order, never GMV ÷ AOV
    assert c["cpa"] == pytest.approx(10_000)
    assert c["break_even_cpa"] == c["profit_per_order"] == pytest.approx(16_000)
    # #121: own orders × (profit / order − CPA)
    assert c["ads_profit"] == pytest.approx(10 * (16_000 - 10_000))
    assert c["break_even_roas"] == pytest.approx(400_000 / 160_000)


def test_unknown_own_orders_stay_unknown_and_zero_orders_lose_the_spend() -> None:
    c = step4.ads_campaign(merge_campaigns([_camp(own_orders=None)])[0])
    assert c["own_orders"] is None and c["cpa"] is None and c["ads_profit"] is None
    assert c["profit_per_order"] == pytest.approx(16_000)  # still known (break-even CPA)
    z = step4.ads_campaign(merge_campaigns([_camp(own_orders=Decimal(0))])[0])
    assert z["cpa"] is None and z["ads_profit"] == pytest.approx(-100_000)


def test_a_campaign_split_over_segments_sums_its_own_figures() -> None:
    a = _camp(own_orders=Decimal(6), profit_per_order=Decimal(10_000))
    b = _camp(key="c1b", own_orders=Decimal(4), profit_per_order=Decimal(20_000))
    row = merge_campaigns([a, b])[0]
    assert row["own_orders"] == 10
    assert row["profit_per_order"] == pytest.approx((6 * 10_000 + 4 * 20_000) / 10)
    assert row["roas_shopee"] == pytest.approx(1_160_000 / 200_000)
    unknown = merge_campaigns([a, _camp(key="c1b", own_orders=None)])[0]
    assert unknown["own_orders"] is None  # one unknown part: unknown, never a partial sum


def test_own_orders_are_the_load_campaign_days_figure_or_unknown() -> None:
    from juli_backend.services.shopee_recommendations.measure import DayAgg

    d1, d2 = date(2026, 10, 1), date(2026, 10, 2)

    def agg(orders: float) -> DayAgg:
        a = DayAgg()
        a.orders = orders
        return a

    measured = {"c1": {d1: agg(2.7), d2: agg(1.8)}, "h": {d1: agg(0.9)}}
    stated = {"c1": {d1: 3, d2: 2}, "h": {d1: 1}}
    # the measure basis as given (direct_order x (1 - cancel rate)), never recomputed
    assert float(_own_orders(measured, stated, {"c1", "h"})) == pytest.approx(5.4)
    # a day without direct_order reads 0 in that function: here it is unknown
    assert _own_orders(measured, {"c1": {d1: 3, d2: None}}, {"c1"}) is None
    assert _own_orders({}, {}, {"c1"}) is None


def test_under_budget_days_follow_the_idle_rule() -> None:
    d1, d2, d3 = date(2026, 10, 1), date(2026, 10, 2), date(2026, 10, 3)
    rows = {"c1": [(d1, 5_000, 30_000, 0), (d2, 5_000, 30_000, 1), (d3, 20_000, 30_000, 0)]}
    assert _idle_of(rows, {"c1"}) == [{"day": d1, "spend": 5_000.0, "budget": 30_000.0}]


def test_ads_figures_carry_the_window_and_the_known_cost() -> None:
    f = step4.ads_figures([_camp()], _W())
    assert set(f) <= _keys(contract.AdsFigures)
    assert f["frame"] == "ads"
    assert f["window"] == {"start": "2026-10-01", "end": "2026-10-07", "phrase_vi": "7 ngày qua"}
    assert f["known_cost_vi"].startswith("đã biết chi phí trên 12 đơn")


def _ads_card(profit_now: float, profit_after: float, days: int = 14) -> dict[str, Any]:
    return {
        "title": "Đổi ngân sách ngày — Chiến dịch A",
        "versions": [
            {
                "label": "Mặc định của Juli",
                "result": {
                    "estimable": True,
                    "_spec": {"campaign_key": "c1"},
                    "option": {
                        "ads": {
                            "days": days,
                            "profit_after_ads": {"now": profit_now, "after": profit_after},
                        }
                    },
                },
            }
        ],
    }


def test_an_ads_change_is_f6s_profit_after_ads_per_day() -> None:
    ch = step4.ads_change("ads_budget", _ads_card(70_000, 140_000), None, step4.STATUS_DRAFT_VI)
    assert set(ch) == _keys(contract.AdsChange)
    assert ch["delta_profit_per_day"] == pytest.approx(5_000)
    assert ch["campaign_key"] == "c1" and ch["reason_vi"] is None
    no = step4.ads_change(
        "ads_budget",
        {
            "versions": [
                {
                    "label": "x",
                    "result": {
                        "estimable": False,
                        "forecast": {"reason_text": "Chưa đủ số liệu của shop."},
                    },
                }
            ]
        },
        None,
        step4.STATUS_DRAFT_VI,
    )
    assert no["delta_profit_per_day"] is None and no["reason_vi"] == "Chưa đủ số liệu của shop."


# ------------------------------------------------------------------ advisor carriers


async def test_the_campaigns_tool_carries_ads_figures_the_model_never_reads() -> None:
    ctx = await _ctx()
    ctx.data.entity["campaigns"] = [merge_campaigns([_camp()])[0]]
    res = await advisor.run_tool(ctx, "campaigns", {})
    assert res[contract.FIGURES_KEY]["frame"] == "ads"
    assert res[contract.FIGURES_KEY]["campaigns"][0]["own_orders"] == 10
    seen = step4.without_figures(res)
    assert contract.FIGURES_KEY not in seen and "chiến_dịch" in seen
    # the fact set the guard reads is the model's view (no raw step-4 floats)
    facts = summary.given_facts({"answers": [step4.without_figures(r) for r in ctx.results]})
    assert facts is not None


def _voucher_card(*profits: float | None) -> dict[str, Any]:
    return {
        "title": "Mã Giảm Giá · đơn tối thiểu",
        "versions": [version(f"V{i}", 10_000.0, p) for i, p in enumerate(profits)],
    }


async def _draft(ctx: advisor.Ctx, kind: str, card: dict[str, Any]) -> dict[str, Any]:
    ctx.engine = FakeCardEngine(per_kind={kind: {"ok": True, "card": card}})
    ctx.see("p1", "Găng tay")
    return await advisor.run_tool(ctx, "draft_card", {"kind": kind, "item": "p1"})


async def test_an_ads_draft_carries_its_change_and_a_voucher_draft_its_plan() -> None:
    ctx = await _ctx()
    got = await _draft(ctx, "ads_budget", _ads_card(0, 28_000))
    figs = got[contract.FIGURES_KEY]
    assert figs["frame"] == "ads"
    assert figs["changes"][0]["delta_profit_per_day"] == pytest.approx(2_000)
    assert figs["changes"][0]["status_vi"] == step4.STATUS_DRAFT_VI
    got = await _draft(ctx, "min_spend_voucher", _voucher_card(-5_000.0, -1_000.0))
    plan = got[contract.FIGURES_KEY]
    assert plan["frame"] == "voucher_plan"
    assert [o["option"] for o in plan["options"]] == ["A", "B"]
    assert set(plan) <= _keys(contract.VoucherPlanFigures)


async def test_the_voucher_line_says_none_pays_when_every_option_loses() -> None:
    for profits, pays in (((-5_000.0, -1_000.0), False), ((-5_000.0, 2_000.0), True)):
        ctx = await _ctx()
        got = await _draft(ctx, "min_spend_voucher", _voucher_card(*profits))
        plan = {
            "lead": "",
            "actions": [
                {
                    "lever": "min_spend_voucher",
                    "card_ref": got["card_ref"],
                    "why": "Mã giảm giá đơn tối thiểu giúp kéo giá trị đơn trong ngày sale.",
                }
            ],
        }
        advice = await advisor.render(ctx, plan, summary.given_facts({"answers": []}))
        detail = advice.events[0]["rows"][0]["detail_vi"]
        if pays:
            assert detail != step4.NONE_PAYS_VI
        else:
            assert detail == step4.NONE_PAYS_VI and "kéo giá trị đơn" not in detail


# ------------------------------------------------------------------ D2 voucher plan (engine)


def test_voucher_groups_add_up_to_the_cards_delta() -> None:
    wire = {
        "estimable": True,
        "detail": {"before": {"orders": 30.0}, "likely": {"orders": 32.0}},
        "cost": {
            "break_even_orders": 3.0,
            "offers": [{"per_use": 5_000.0, "expected_uses": 12.0, "upgrade_uses": 4.0}],
        },
        "build_up": [
            {"key": "extra_orders", "amount": 40_000.0},
            {"key": "aov", "amount": 30_000.0},
            {"key": "offer", "amount": -60_000.0},
        ],
    }
    gs = {g["group"]: g for g in step4.voucher_groups("A", wire)}
    assert all(set(g) <= _keys(contract.VoucherGroup) for g in gs.values())
    assert gs["moving_up"]["orders"] == 4.0
    assert gs["new"]["orders"] == pytest.approx(2.0)
    assert gs["new"]["break_even_orders"] == 3.0
    assert sum(g["delta_profit"] for g in gs.values()) == pytest.approx(40_000 + 30_000 - 60_000)
    assert gs["above"]["delta_profit"] < 0  # orders that qualified anyway: pure cost


@pytest.fixture(scope="module")
def bank_shop(tmp_path_factory: pytest.TempPathFactory) -> tuple[Path, Any]:
    from tests.unit.analytics_agent.bank.world import build_sqlite

    path = tmp_path_factory.mktemp("step4") / "shop.sqlite"
    return path, build_sqlite(path)


async def test_the_voucher_plan_on_the_sample_shop(bank_shop: tuple[Path, Any]) -> None:
    """The engine's own card for the sample shop: thresholds on the order value the engine uses
    (`adapters.order_values`), groups from its one draw adding up to each version's Δ, and the
    base figures of the card's window."""
    from juli_backend.services.analytics_agent.cards_service import ServiceCardEngine
    from juli_backend.services.shopee_builder.engine_families import adapters
    from tests.unit.analytics_agent.bank.world import sqlite_factory

    path, sid = bank_shop
    as_of = date(2026, 10, 7)
    async with sqlite_factory(path) as f:
        eng = ServiceCardEngine(f, sid)
        got = await eng.engine_card("min_spend_voucher", "1001", as_of)
        assert got["ok"]
        card = got["card"]
        base = await eng.plan_base("min_spend_voucher", card, as_of)
        env, _ = await eng._env(as_of)
    figs = step4.voucher_plan_figures(card, base)
    assert json.loads(json.dumps(figs)) == figs  # plain JSON
    values = adapters.order_values(adapters.sales_lines(env, ["1001"]))
    assert figs["orders"] == len(values)
    assert figs["window"]["end"] == "2026-10-07"
    assert figs["known_cost_vi"].startswith("đã biết chi phí trên ")
    assert figs["assumptions_vi"] and all("ước tính" not in a for a in figs["assumptions_vi"])
    for t, v in zip(figs["thresholds"], card["versions"], strict=True):
        want = sum(1 for x in values.values() if x >= Decimal(str(t["min_spend"]))) / len(values)
        assert t["share_at_or_above"] == pytest.approx(want)
        assert t["profit_per_order_with"] == pytest.approx(
            t["profit_per_order_without"] - t["discount"]
        )
        assert v["inputs"]["min_spend"] == t["min_spend"]
    for o in figs["options"]:
        mine = [g for g in figs["groups"] if g["option"] == o["option"]]
        assert [g["group"] for g in mine] == ["above", "moving_up", "new"]
        if o["delta_profit"] is not None:
            total = sum(g["delta_profit"] for g in mine)
            assert total == pytest.approx(o["delta_profit"], abs=1.0)
        else:
            assert o["reason_vi"]
    # one version moves orders up (#116): the movers' uses come from the engine's draw
    assert any(g["group"] == "moving_up" and g["orders"] for g in figs["groups"])


# ------------------------------------------------------------------ D3 / D4 routing


def _voucher_intent(text: str, **kw: Any) -> dict[str, Any]:
    from tests.unit.analytics_agent.test_routing import intent

    return {
        **intent(
            question_type=kw.pop("question_type", "other"),
            metric_phrase=kw.pop("metric_phrase", None),
            entity_phrase="voucher",
            time_phrase=kw.pop("time_phrase", "last 30 days"),
            **kw,
        ),
        "raw_text": text,
    }


@pytest.mark.parametrize(
    "text",
    ["Phân tích voucher 30 ngày", "phan tich voucher 30 ngay qua", "Đánh giá hiệu quả mã giảm giá"],
)
def test_a_voucher_analysis_is_answered_by_code_never_unsupported(text: str) -> None:
    it = _voucher_intent(text)
    assert routing.voucher_analysis(it)
    dec = routing.decide(it, {"fits": {"noul": 0.1}})  # the router would say it does not fit
    assert dec["outcome"] == "go" and dec["mode"] == "lookup"
    assert dec["window"] == "last_30d_vs_prev_30d"


def test_a_voucher_plan_or_count_keeps_its_own_route() -> None:
    plan = _voucher_intent(
        "Cuối tuần nên chạy voucher thế nào?", question_type="plan", needs_advice=True
    )
    assert not routing.voucher_analysis(plan)
    assert routing.decide(plan, {})["mode"] == "advise"
    count = _voucher_intent("7 ngày qua có bao nhiêu đơn dùng voucher?", question_type="status")
    assert not routing.voucher_analysis(count)


def test_voucher_analysis_figures_total_and_runs() -> None:
    now = {
        "orders": 3,
        "gmv": Decimal(324_000),
        "cost": Decimal(5_000),
        "settings": [
            {
                "name": "SYN Giảm 5k",
                "starts": date(2026, 10, 2),
                "ends": date(2026, 10, 6),
                "usage": 4,
                "usage_on": date(2026, 10, 6),
            },
            {
                "name": "SYN cũ",
                "starts": date(2026, 9, 1),
                "ends": None,
                "usage": 90,
                "usage_on": date(2026, 10, 6),
            },
        ],
    }
    f = step4.voucher_analysis_figures(now, _W())
    assert set(f) == _keys(contract.VoucherAnalysisFigures)
    assert f["total"]["orders"] == 3 and f["total"]["cost"] == 5_000
    assert set(f["runs"][0]) == _keys(contract.VoucherRun)
    assert f["runs"][0]["uses"] == 4  # started and read inside the window
    assert f["runs"][1]["uses"] is None  # its count holds uses from before the window
    assert f["runs"][0]["orders"] is None  # owner #107: no result per voucher
