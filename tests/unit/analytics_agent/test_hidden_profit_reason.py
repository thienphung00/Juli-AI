"""A product whose profit is hidden by the known-share rule is explained by its true reason.

Its orders are not paid out yet (no Shopee income row), so Chat says that and states the ads
spent as a certain cost. It never says "giá vốn đã đủ" or "chưa thể nói lãi hay lỗ"."""

from __future__ import annotations

from typing import Any

from juli_backend.services.analytics_agent import advisor
from juli_backend.services.analytics_agent.data_service import (
    HIDDEN_COGS_MISSING,
    HIDDEN_NOT_PAID_OUT,
    hidden_reason,
)
from juli_backend.services.analytics_agent.entities import (
    NOT_PAID_OUT_VI,
    hidden_profit_vi,
)
from tests.unit.analytics_agent.fakes import FakeCardEngine, FakeJev
from tests.unit.analytics_agent.test_cards import ch
from tests.unit.analytics_agent.test_engine import L, full
from tests.unit.analytics_agent.test_weekly import YDAY, _data

BANNED = ("giá vốn đã đủ", "chưa thể nói lãi", "lãi hay lỗ")


class _Product:
    """The fields `hidden_reason` reads from a `ProductProfit`, with the 70 % known-share rule
    decided by `known_share` (the real function reads the same fields)."""

    def __init__(self, *, known_share: float, missing: dict[str, int]) -> None:
        from decimal import Decimal

        self.ads_known = True
        self.missing = missing
        self.gmv_net = Decimal(100)
        self.gmv_known_net = Decimal(known_share)
        self.buyer_paid_covered = Decimal(known_share)


def test_unpaid_orders_are_not_paid_out_not_a_cogs_gap() -> None:
    unpaid = _Product(known_share=0, missing={"fee_formula": 2})
    assert hidden_reason(unpaid) == HIDDEN_NOT_PAID_OUT
    assert hidden_reason(_Product(known_share=0, missing={"cogs": 1})) == HIDDEN_COGS_MISSING
    assert hidden_reason(_Product(known_share=100, missing={})) is None


def test_the_reason_line_names_the_unpaid_orders_and_the_ads_as_a_certain_cost() -> None:
    line = hidden_profit_vi({"hidden_reason": HIDDEN_NOT_PAID_OUT, "ad_spend": 120000.0})
    assert line is not None
    assert line.startswith(NOT_PAID_OUT_VI)
    assert "120,000 đ" in line and "chi phí chắc chắn" in line
    assert not any(b in line.lower() for b in BANNED)
    no_ads = hidden_profit_vi({"hidden_reason": HIDDEN_NOT_PAID_OUT, "ad_spend": 0})
    assert no_ads == NOT_PAID_OUT_VI + "."
    assert hidden_profit_vi({"hidden_reason": HIDDEN_COGS_MISSING}) is None
    assert hidden_profit_vi({"hidden_reason": None}) is None
    assert hidden_profit_vi(None) is None


async def test_the_advisor_tool_gives_the_reason_for_a_hidden_profit() -> None:
    data = _data()
    rows: list[dict[str, Any]] = [
        {
            "item_id": "p1",
            "name": "Găng tay",
            "profit": None,
            "ad_spend": 120000.0,
            "margin_pct": None,
            "gmv": 100.0,
            "break_even_roas": None,
            "contribution_before_ads": None,
            "hidden_reason": HIDDEN_NOT_PAID_OUT,
        },
        {
            "item_id": "p2",
            "name": "Túi đay",
            "profit": 30.0,
            "ad_spend": 50.0,
            "margin_pct": 5.0,
            "gmv": 100.0,
            "break_even_roas": 3.0,
            "contribution_before_ads": 80.0,
            "hidden_reason": None,
        },
    ]
    data.entity["product_rows"] = rows
    ctx = advisor.Ctx(
        data=data,
        engine=FakeCardEngine(per_kind={}),
        jev=FakeJev(lambda s, q: full(window=ch("last_7d_vs_prev_7d"))),
        labels=L,
        as_of=YDAY,
        budget=advisor.Budget(cap=1.0),
    )
    await advisor.run_tool(ctx, "product_margins", {})  # item ids become known
    res = await advisor.run_tool(ctx, "product_profit", {"window": "last_30d_vs_prev_30d"})
    by_id = {r["id"]: r for r in res["sản_phẩm"]}
    why = by_id["p1"]["lý_do_chưa_có_lợi_nhuận"]
    assert "chưa được Shopee thanh toán" in why and "120,000 đ" in why
    assert "lý_do_chưa_có_lợi_nhuận" not in by_id["p2"]
    assert not any(b in why.lower() for b in BANNED)
