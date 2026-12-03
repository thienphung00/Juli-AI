"""Batch 4 slice 2 part B: Chat's figures against the metric registry and the exports, one window.

Made-up components, in memory only (no DB, no LLM). The registry (`metrics.registry` through
`metrics.compute`) is the source of truth; Chat reads the analytics service's kpis (here a stub of
`ServiceData._svc` / the overview payload built from registry values), and the export's
`collect._figures` / `collect.ads_tailored` read the same payloads.
"""

from __future__ import annotations

import uuid
from datetime import date
from decimal import Decimal
from types import SimpleNamespace
from typing import Any

import pytest

from juli_backend.services.analytics_agent import lookup
from juli_backend.services.analytics_agent.data_service import (
    ServiceData,
    ads_total_profit,
    merge_campaigns,
)
from juli_backend.services.analytics_agent.registry_reads import roas_break_even
from juli_backend.services.exports import collect
from juli_backend.services.metrics.compute import evaluate, raw_value
from tests.unit.analytics_agent.fakes import FakeData

D = Decimal
WIN = (date(2026, 11, 2), date(2026, 11, 8))
PREV = (date(2026, 10, 26), date(2026, 11, 1))

#: one invented shop-window: every figure is made up
COMPONENTS: dict[str, Decimal | None] = {
    "gmv": D(10_000_000),
    "net_revenue_known": D(8_000_000),
    "cogs": D(3_000_000),
    "packaging": D(100_000),
    "fees": D(900_000),
    "shipping_net": D(200_000),
    "ads_spend": D(600_000),
    "affiliate_commission": D(250_000),
    "other_marketing": D(50_000),
    "offer_promo": D(100_000),
    "offer_voucher": D(70_000),
    "offer_combo": D(30_000),
    "ads_gmv_platform": D(3_000_000),
    "ads_gmv_direct": D(2_400_000),
    "ads_gmv_confirmed": D(2_800_000),
    "affiliate_gmv": D(1_000_000),
}


def reg(metric: str, comps: dict[str, Decimal | None] | None = None) -> Decimal:
    got = evaluate(metric, comps or COMPONENTS).value
    assert isinstance(got, Decimal)
    return got


def raw(metric: str) -> Decimal:
    got = raw_value(metric, COMPONENTS)
    assert isinstance(got, Decimal)
    return got


def service_payloads() -> dict[str, Any]:
    """What the analytics service answers for WIN, built from registry values: the channel
    split's kpis, Tổng quan's profit blocks."""
    return {
        "kpis": {
            "gmv": float(COMPONENTS["gmv"] or 0),
            "orders": 100,
            "profit": float(reg("profit")),
            "cost_ads": float(reg("cost_ads")),
            "cost_affiliate": float(reg("cost_affiliate")),
            "cost_offers": float(reg("cost_offers")),
        },
        "rows": [],
        "net_revenue": float(COMPONENTS["net_revenue_known"] or 0),
        "break_even_roas": float(round(raw("roas_break_even"), 2)),
    }


def stub_service(calls: list[tuple[str, Any, Any]]) -> ServiceData:
    sd = ServiceData(lambda: None, uuid.uuid4())  # type: ignore[arg-type,return-value]
    pay = service_payloads()

    async def svc(fn_name: str, **kw: Any) -> Any:
        calls.append((fn_name, kw.get("start"), kw.get("end")))
        if fn_name == "channel_split":
            return {"kpis": pay["kpis"], "rows": pay["rows"]}
        if fn_name == "overview":
            return {
                "shop_profit": {
                    "net_revenue": pay["net_revenue"],
                    "profit": pay["kpis"]["profit"],
                },
                "profit": {"break_even_roas": pay["break_even_roas"]},
            }
        raise AssertionError(fn_name)

    sd._svc = svc  # type: ignore[method-assign]
    return sd


# ---------------------------------------------------------------- cost lines


async def test_cost_lines_equal_the_registry_and_the_export_on_the_same_window() -> None:
    calls: list[tuple[str, Any, Any]] = []
    lines = await stub_service(calls).cost_lines(*WIN)
    assert lines["cost_ads"] == pytest.approx(float(reg("cost_ads")))
    assert lines["cost_affiliate"] == pytest.approx(float(reg("cost_affiliate")))
    assert lines["cost_offers"] == pytest.approx(float(reg("cost_offers")))
    assert lines["net_revenue"] == pytest.approx(float(COMPONENTS["net_revenue_known"] or 0))
    assert {(s, e) for _, s, e in calls} == {WIN}  # one window for every read
    fig = collect._figures({"rows": [], "kpis": service_payloads()["kpis"]})
    assert (fig.ads_cost, fig.aff_cost, fig.offer_cost) == (
        lines["cost_ads"],
        lines["cost_affiliate"],
        lines["cost_offers"],
    )


def test_uu_dai_is_promo_voucher_combo_and_fees_never_enter_it() -> None:
    assert reg("cost_offers") == D(200_000)  # 100k + 70k + 30k
    more_fees = {**COMPONENTS, "fees": D(5_000_000)}
    assert reg("cost_offers", more_fees) == reg("cost_offers")
    assert reg("cost_marketing", more_fees) == reg("cost_marketing")
    assert reg("cost_marketing") == reg("cost_ads") + reg("cost_affiliate") + reg("cost_offers")


@pytest.mark.xfail(
    strict=True,
    reason="chains._cost (analytics_agent/chains.py:972) sums cost_ads + cost_affiliate only and "
    "leaves Ưu đãi out ('own line'); registry cost_marketing = cost_ads + cost_affiliate + "
    "cost_offers. Chat's 'Tổng chi phí / doanh thu thực' (cost_ratio) is therefore below the "
    "registry's marketing cost share by cost_offers / net revenue. Needs an owner call (the cost "
    "chain presents Ưu đãi as its own step); not a small registry-read change.",
)
async def test_chat_cost_ratio_counts_uu_dai_as_a_cost_like_the_registry() -> None:
    pay = service_payloads()
    lines = {
        "net_revenue": pay["net_revenue"],
        "cost_ads": pay["kpis"]["cost_ads"],
        "cost_affiliate": pay["kpis"]["cost_affiliate"],
        "cost_offers": pay["kpis"]["cost_offers"],
    }
    data = FakeData([], costs=lambda a, b, item: lines)
    w = SimpleNamespace(cur=WIN, prev=PREV)
    now, _ = await lookup._total(data, "cost_ratio", w, [])  # type: ignore[arg-type]
    expected = reg("cost_marketing") / D(pay["net_revenue"])
    assert now == pytest.approx(float(expected), rel=1e-6)


# ---------------------------------------------------------------- ROAS hoà vốn


async def test_roas_hoa_von_chat_equals_registry_and_the_export_card_cell() -> None:
    be = raw("roas_break_even")
    seen: list[tuple[date, date]] = []

    def overview(a: date, b: date) -> dict[str, Any]:
        seen.append((a, b))
        return {"profit": {"break_even_roas": service_payloads()["break_even_roas"]}}

    data = FakeData([], overview=overview)
    now, before = await lookup._total(
        data,  # type: ignore[arg-type]
        "roas_break_even",
        SimpleNamespace(cur=WIN, prev=PREV),
        [],
    )
    assert now == pytest.approx(float(be), abs=0.005)  # the service shows two decimals
    assert before == now
    assert seen == [WIN, PREV]
    # Chat's registry read over the same two inputs
    contribution = raw("contribution")
    assert roas_break_even(COMPONENTS["net_revenue_known"], contribution) == pytest.approx(
        float(be)
    )
    assert float(reg("roas_break_even")) == pytest.approx(
        float(be),
        abs=0.05,  # the registry's own rounding rule: one decimal
    )
    # the export's ads sheet cell (stored card value; it computes nothing itself)
    cell = collect.ads_tailored(
        {"ads_readback": {"state": "read", "actual": {}}},
        {"certain": {"break_even_roas": float(round(be, 2))}},
    )["ROAS hoà vốn"][0]
    assert cell == pytest.approx(now)


def test_roas_hoa_von_is_none_when_the_contribution_is_not_positive() -> None:
    assert roas_break_even(D(100), D(0)) is None
    assert roas_break_even(D(100), D(-5)) is None
    assert roas_break_even(None, D(5)) is None


# ---------------------------------------------------------------- profit after ads


async def test_shop_profit_after_ads_chat_equals_registry_profit() -> None:
    """Shop level: profit charges all real ad spend (and affiliate, other marketing)."""
    profit = reg("profit")
    assert profit == reg("contribution") - reg("cost_ads") - reg("cost_affiliate") - D(50_000)
    data = FakeData(
        [],
        overview=lambda a, b: {
            "shop_profit": {
                "profit": float(profit) if (a, b) == WIN else float(profit) / 2,
                "margin_pct": float(reg("margin")),
            }
        },
    )
    now, before = await lookup._total(
        data,  # type: ignore[arg-type]
        "profit",
        SimpleNamespace(cur=WIN, prev=PREV),
        [],
    )
    assert now == pytest.approx(float(profit))
    assert before == pytest.approx(float(profit) / 2)
    # the export reads the same kpi
    assert collect._figures({"rows": [], "kpis": service_payloads()["kpis"]}).profit == now


def test_campaign_profit_after_ads_is_registry_contribution_minus_spend() -> None:
    """A campaign's profit after ads = its profit before ads (registry `contribution`) - spend."""
    contribution, spend = raw("contribution"), D(600_000)
    row = {
        "key": "c1",
        "name": "Campaign",
        "spend": spend,
        "gmv": D(3_000_000),
        "before_ads": contribution,
        "items": {},
    }
    (got,) = merge_campaigns([row])
    comps = {
        **COMPONENTS,
        "ads_spend": spend,
        "affiliate_commission": D(0),
        "other_marketing": D(0),
    }
    assert got["profit_after_ads"] == reg("profit", comps)
    assert got["profit_after_ads"] == contribution - reg("cost_ads", comps)


def test_ads_profit_after_ads_uses_the_registry_contribution_rate() -> None:
    """Chat's ads figure (owner #121): ads GMV x (1 - cancel) / ROAS hoà vốn - spend. With no
    cancel it equals ads GMV x registry `contribution_rate` - registry `cost_ads`."""
    be = raw("roas_break_even")
    ads_gmv = COMPONENTS["ads_gmv_platform"]
    got = ads_total_profit(ads_gmv, reg("cost_ads"), be, None)
    assert got is not None and ads_gmv is not None
    assert got == pytest.approx(ads_gmv * raw("contribution_rate") - reg("cost_ads"), rel=D("1e-9"))
    assert ads_total_profit(ads_gmv, reg("cost_ads"), None, None) is None


@pytest.mark.xfail(
    strict=True,
    reason="registry channel_profit_ads = net_revenue_known x (ads_gmv_confirmed / gmv) x "
    "contribution_rate - cost_ads (confirmed ads GMV over shop GMV); Chat's "
    "data_service.ads_total_profit (:170) uses Shopee's placed ads GMV (ads_gmv_platform) over "
    "net revenue (owner #121), so the two ads profits differ on the same window. Different "
    "bases by design; needs an owner call which one Chat should state.",
)
def test_chat_ads_profit_equals_registry_channel_profit_ads() -> None:
    be = raw("roas_break_even")
    chat = ads_total_profit(COMPONENTS["ads_gmv_platform"], reg("cost_ads"), be, None)
    assert chat is not None
    assert float(chat) == pytest.approx(float(raw("channel_profit_ads")), rel=1e-6)
