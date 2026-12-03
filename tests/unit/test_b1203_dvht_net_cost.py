"""b1203: a new DVHT campaign REPLACES the products' ads, so its cost is the new budget minus
what the products spend on ads today over the same days (one product, one ad campaign)."""

from __future__ import annotations

from decimal import Decimal as D
from types import SimpleNamespace
from typing import Any, cast

import pytest

from juli_backend.services.shopee_builder.engine_families import integrate
from juli_backend.services.shopee_recommendations import evaluate
from juli_backend.services.shopee_recommendations.model import Candidate

ZERO = D(0)


def _env() -> Any:
    return SimpleNamespace(
        product=lambda item: None,
        shop_chi_per_day=lambda: D(100_000),
        daily_cap=None,
    )


def _run(monkeypatch, current: D | None, budget: int = 200_000, days: int = 10):
    seen: list[tuple[list[str], int]] = []

    def fake(env, items, n):
        seen.append((list(items), n))
        return current

    monkeypatch.setattr(integrate, "current_ad_spend", fake)
    cand = Candidate(
        kind="ads_new_campaign",
        items=("i1",),
        inputs={"daily_budget": budget, "days": days},
    )
    ev = evaluate._eval_ads_new(_env(), cand, cand.inputs)
    return ev, seen


def test_a_live_campaign_is_netted_over_the_same_days(monkeypatch):
    # today: 50,000 a day = 500,000 over the 10 days of the new campaign
    ev, seen = _run(monkeypatch, D(500_000))
    assert seen == [(["i1"], 10)]
    assert ev.profit.extra_cost_per_day == D(150_000)
    assert ev.profit.dchi_per_day == D(150_000)
    assert ev.spend_check["card_dchi_per_day"] == 150_000
    assert ev.spend_check["shop_chi_per_day_after"] == 250_000
    assert ev.certain["spend_per_day_now"] == 50_000
    assert ev.certain["spend_per_day_after"] == 200_000
    assert ev.certain["total_budget"] == 2_000_000


def test_no_live_campaign_charges_the_whole_budget(monkeypatch):
    ev, _ = _run(monkeypatch, ZERO)
    assert ev.profit.extra_cost_per_day == D(200_000)
    assert ev.profit.dchi_per_day == D(200_000)
    assert ev.certain["spend_per_day_now"] == 0


def test_an_unknown_current_spend_subtracts_nothing(monkeypatch):
    ev, _ = _run(monkeypatch, None)
    assert ev.profit.extra_cost_per_day == D(200_000)


def test_a_replaced_campaign_dearer_than_the_budget_floors_at_zero(monkeypatch):
    ev, _ = _run(monkeypatch, D(3_000_000))  # 300,000 a day against a 200,000 budget
    assert ev.profit.extra_cost_per_day == ZERO
    assert ev.profit.dchi_per_day == ZERO
    assert ev.spend_check["card_dchi_per_day"] == 0
    assert ev.spend_check["shop_chi_per_day_after"] == pytest.approx(100_000)


def test_a_result_of_the_old_engine_is_stale_and_one_of_the_new_engine_is_fresh(monkeypatch):
    from datetime import date

    from juli_backend.services.shopee_recommendations import result_store

    day = date(2026, 12, 3)
    env = SimpleNamespace(as_of=day)
    monkeypatch.setattr(result_store, "inputs_hash", lambda *a, **k: "h")
    block = {"as_of": day.isoformat(), "inputs_hash": "h", "_spec": {}}
    card: dict[str, Any] = {}
    old = {**block, "engine_version": "2026-11-30.1+" + result_store.RESULT_SCHEMA}
    new = {**block, "engine_version": result_store.engine_version()}
    assert not result_store.is_fresh(old, cast(Any, env), card)
    assert result_store.is_fresh(new, cast(Any, env), card)
