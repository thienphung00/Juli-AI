"""Batch 4 slice 2 part B: Chat's figures against the metric registry and the exports, one window.

Made-up components, in memory only (no DB, no LLM). The registry (`metrics.registry` through
`metrics.compute`) is the source of truth; Chat reads the analytics service's kpis (here a stub of
`ServiceData._svc` / the overview payload built from registry values), and the export's
`collect._figures` / `collect.ads_tailored` read the same payloads.
"""

from __future__ import annotations

import uuid
from datetime import date, timedelta
from decimal import Decimal
from types import SimpleNamespace
from typing import Any, cast

import pytest

from juli_backend.services.analytics_agent import chains, lookup, routing
from juli_backend.services.analytics_agent.data_service import (
    ServiceData,
    _ads_components,
    ads_period_figures,
    merge_campaigns,
)
from juli_backend.services.analytics_agent.registry_reads import roas_break_even
from juli_backend.services.analytics_agent.types import DataPort
from juli_backend.services.exports import collect
from juli_backend.services.metrics.compute import evaluate, raw_value
from tests.unit.analytics_agent.fakes import AS_OF, FakeData, shop_rows

D = Decimal
PRESET = "last_7d_vs_prev_7d"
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
    pay = service_payloads()

    class StubService(ServiceData):
        async def _svc(self, fn_name: str, **kw: Any) -> Any:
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

    return StubService(cast(Any, lambda: None), uuid.uuid4())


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


async def test_chat_cost_ratio_counts_uu_dai_as_a_cost_like_the_registry() -> None:
    pay = service_payloads()
    lines = {
        "net_revenue": pay["net_revenue"],
        "cost_ads": pay["kpis"]["cost_ads"],
        "cost_affiliate": pay["kpis"]["cost_affiliate"],
        "cost_offers": pay["kpis"]["cost_offers"],
    }
    data = cast(DataPort, FakeData([], costs=lambda a, b, item: lines))
    w = SimpleNamespace(cur=WIN, prev=PREV)
    now, _ = await lookup._total(data, "cost_ratio", w, [])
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
        cast(DataPort, data),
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
        cast(DataPort, data),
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


def ads_components() -> dict[str, Decimal | None]:
    """The registry components `channel_profit_ads` reads, minus the ads spend."""
    return {k: v for k, v in COMPONENTS.items() if k != "ads_spend"}


def ads_daily(spend: Decimal) -> Any:
    return SimpleNamespace(
        window_days=7,
        days_covered=7,
        source_by_day={},
        spend=spend,
        gmv=COMPONENTS["ads_gmv_platform"],
    )


def test_chat_ads_profit_equals_registry_channel_profit_ads() -> None:
    """The ads' profit after ads is the registry's, on confirmed ads GMV over shop GMV (the old
    placed-GMV figure of owner #121 is gone)."""
    got = ads_period_figures(
        ads_daily(reg("cost_ads")),
        rows=[],
        components=ads_components(),
        withheld=False,
    )
    expected = raw("channel_profit_ads")
    assert got["profit_after_ads"] == pytest.approx(float(expected), rel=1e-6)
    # a different basis than the old formula: placed ads GMV / ROAS hoà vốn - spend
    old = (COMPONENTS["ads_gmv_platform"] or D(0)) / raw("roas_break_even") - reg("cost_ads")
    assert got["profit_after_ads"] != pytest.approx(float(old), rel=1e-3)
    # the ads spend is the registry's cost_ads and the ROAS the registry's too
    assert got["spend"] == float(reg("cost_ads"))
    assert got["roas"] == pytest.approx(float(reg("roas")))


def test_ads_profit_is_withheld_or_unknown_exactly_when_its_inputs_are() -> None:
    withheld = ads_period_figures(
        ads_daily(reg("cost_ads")), rows=[], components=ads_components(), withheld=True
    )
    assert withheld["profit_after_ads"] is None and withheld["spend"] == float(reg("cost_ads"))
    no_ads_gmv = {**ads_components(), "ads_gmv_confirmed": None}
    unknown = ads_period_figures(
        ads_daily(reg("cost_ads")), rows=[], components=no_ads_gmv, withheld=False
    )
    assert unknown["profit_after_ads"] is None
    part = SimpleNamespace(window_days=7, days_covered=5, source_by_day={}, spend=D(1), gmv=D(1))
    assert (
        ads_period_figures(part, rows=[], components=ads_components(), withheld=False)[
            "profit_after_ads"
        ]
        is None
    )


def test_ads_components_come_from_the_channel_split_rows_and_the_shop_kpi() -> None:
    split = {
        "kpis": {"gmv": 10_000_000.0},
        "rows": [
            {"key": "ads", "gmv": 2_800_000.0},
            {"key": "affiliate", "gmv": 1_000_000.0},
            {"key": "organic", "gmv": 5.0},
        ],
    }
    comps = _ads_components(SimpleNamespace(pairs=[]), split)
    assert comps["gmv"] == D(10_000_000)
    assert comps["ads_gmv_confirmed"] == D(2_800_000)
    assert comps["affiliate_gmv"] == D(1_000_000)
    assert comps["net_revenue_known"] == D(0)  # no known order yet: the ladder's own zero


def test_ads_components_keep_an_unknown_affiliate_gmv_unknown_and_chat_shows_no_ads_figure() -> (
    None
):
    """An affiliate row that exists with no GMV stays None (0 would inflate the ads share); only a
    missing row is 0."""
    with_row: dict[str, Any] = {
        "kpis": {"gmv": 10_000_000.0},
        "rows": [{"key": "ads", "gmv": 2_800_000.0}, {"key": "affiliate", "gmv": None}],
    }
    comps = _ads_components(SimpleNamespace(pairs=[]), with_row)
    assert comps["affiliate_gmv"] is None
    got = ads_period_figures(ads_daily(reg("cost_ads")), rows=[], components=comps, withheld=False)
    assert got["profit_after_ads"] is None  # Chat reads "—", it does not invent a figure
    assert got["spend"] == float(reg("cost_ads"))
    no_row = {**with_row, "rows": with_row["rows"][:1]}
    comps0 = _ads_components(SimpleNamespace(pairs=[]), no_row)
    assert comps0["affiliate_gmv"] == D(0)
    # the known orders' ladder is complete here (made-up): only the channel GMVs come from the split
    full = {**ads_components(), "affiliate_gmv": comps0["affiliate_gmv"]}
    defined = ads_period_figures(
        ads_daily(reg("cost_ads")), rows=[], components=full, withheld=False
    )
    assert defined["profit_after_ads"] is not None


async def test_chat_cost_ratio_is_the_registry_cost_marketing_pct_and_counts_uu_dai() -> None:
    pay = service_payloads()
    lines = {
        "net_revenue": pay["net_revenue"],
        "cost_ads": pay["kpis"]["cost_ads"],
        "cost_affiliate": pay["kpis"]["cost_affiliate"],
        "cost_offers": pay["kpis"]["cost_offers"],
    }
    assert chains._cost(lines) == pytest.approx(float(reg("cost_marketing")))  # 600k+250k+200k
    assert chains._cost(lines) == pytest.approx(1_050_000.0)
    assert chains.cost_ratio_of(lines) == pytest.approx(
        float(reg("cost_marketing") / D(pay["net_revenue"]))
    )  # registry cost_marketing_pct = cost_marketing / net_revenue
    # without Ưu đãi the old figure was 850k / 8M; the registry's is 1.05M / 8M
    assert chains.cost_ratio_of(lines) == pytest.approx(0.13125)
    # a line Chat has no figure for adds nothing; all unknown = None, never 0
    assert chains._cost({**lines, "cost_offers": None}) == pytest.approx(850_000.0)
    none = {"cost_ads": None, "cost_affiliate": None, "cost_offers": None}
    assert chains._cost(none) is None
    assert chains._cost({**none, "cost_offers": 5.0}) is None  # Ưu đãi alone is no total
    assert chains.cost_ratio_of({**lines, "net_revenue": None}) is None
    assert chains.cost_ratio_of({**lines, "net_revenue": 0}) is None


def test_the_registry_cost_key_chat_answers_is_cost_marketing_pct_not_cost_total_pct() -> None:
    """Chat's cost chain holds ads + affiliate + Ưu đãi: the registry's `cost_marketing_pct`.
    `cost_total_pct` also holds COGS, packaging, fees and shipping, which Chat does not compute."""
    assert routing.REGISTRY_TO_AGENT["cost_marketing_pct"] == "cost_ratio"
    assert "cost_total_pct" not in routing.REGISTRY_TO_AGENT


async def test_cost_chain_keeps_uu_dai_as_its_own_step_and_counts_it() -> None:
    """Ưu đãi stays a visible line of the chain and is in the total both windows; when it drives
    the change it carries its own contribution."""
    first = AS_OF - timedelta(days=40)
    shop = shop_rows(first, AS_OF, orders=5.0)

    def costs(a: date, b: date, item: str | None) -> dict[str, Any]:
        now = b >= AS_OF
        return {
            "net_revenue": 10_000.0 if item is None else None,
            "cost_ads": 300.0,
            "cost_affiliate": 100.0,
            "cost_offers": 900.0 if now else 100.0,  # Ưu đãi alone moves the total
        }

    data = cast(Any, FakeData(shop, costs=costs))
    r = await chains.run_chain(data, "cost_change", None, PRESET, AS_OF)
    head = r.findings[0]
    assert head.now == pytest.approx(1300 / 10_000)  # 300 + 100 + 900, not 400
    assert head.before == pytest.approx(500 / 10_000)
    offers = next(f for f in r.findings if f.node == "cost_offers")
    assert (offers.now, offers.before) == (900.0, 100.0)
    assert offers.contribution_pct == pytest.approx(100.0)  # all of the +800
    assert "own_line" not in offers.flags
    assert any(x.startswith("step2 lines:") and "cost_offers +800" in x for x in r.steps)


def test_campaign_roas_hoa_von_is_the_registry_ratio_over_its_own_gmv() -> None:
    """`merge_campaigns` hands the campaign's direct GMV in as the registry's `net_revenue_known`:
    the campaign's contribution is that GMV x the products' contribution rate (buyer-paid basis,
    `evaluate.campaign_profile`), so the registry ratio is 1 / that rate, not another figure."""
    gmv, rate, spend = D(3_000_000), D("0.30"), D(600_000)
    row = {
        "key": "c1",
        "name": "Campaign",
        "spend": spend,
        "gmv": gmv,
        "before_ads": gmv * rate,
        "items": {},
    }
    (got,) = merge_campaigns([row])
    comps = {"net_revenue_known": gmv, "cogs": gmv * (1 - rate), "packaging": D(0),
             "fees": D(0), "shipping_net": D(0)}  # fmt: skip
    assert raw_value("contribution_rate", comps) == rate
    assert got["break_even"] == pytest.approx(float(1 / rate))
    be = raw_value("roas_break_even", comps)
    assert isinstance(be, Decimal) and got["break_even"] == pytest.approx(float(be))
    assert got["profit_after_ads"] == gmv * rate - spend
