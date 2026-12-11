"""Combo is answered from its own figure; Deal sốc / Flash Sale / shop programmes share one
`offer_promo` and keep the honest refusal (B10, D432)."""

from __future__ import annotations

from datetime import date, timedelta

import pytest

from juli_backend.services.analytics_agent import entities
from juli_backend.services.analytics_agent.windows import Windows
from tests.unit.analytics_agent.fakes import FakeEntityData

D = date(2026, 10, 7)
W = Windows(
    "last_7d_vs_prev_7d",
    (D - timedelta(days=6), D),
    (D - timedelta(days=13), D - timedelta(days=7)),
)


def _data() -> FakeEntityData:
    rows = [{"day": D - timedelta(days=i), "combo": 1000} for i in range(14)]
    return FakeEntityData([], entity={"programme": rows})


@pytest.mark.asyncio
async def test_combo_is_answered_with_its_own_figure() -> None:
    out = await entities._programme_answers(
        _data(), {"entity_phrase": "combo khuyến mãi", "metric_phrase": "cost"}, W, D
    )
    assert len(out) == 1
    assert out[0]["value_raw"] == 7000


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "phrase", ["mua kèm deal sốc", "flash sale của shop", "chương trình của shop"]
)
async def test_the_shared_offer_promo_programmes_keep_refusing(phrase: str) -> None:
    assert (
        await entities._programme_answers(
            _data(), {"entity_phrase": phrase, "metric_phrase": "cost"}, W, D
        )
        == []
    )


@pytest.mark.asyncio
async def test_combo_without_a_window_says_nothing() -> None:
    out = await entities._programme_answers(
        FakeEntityData([], entity={}),
        {"entity_phrase": "combo khuyến mãi", "metric_phrase": "cost"},
        W,
        D,
    )
    assert out == []
