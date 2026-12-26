"""B10 (D432): every registry metric Chat answers equals the dashboard's own reader.

Per metric id of `services/metrics/registry.py` and per scope (the shop, one product), over the
bank's fixed window (02/10-05/10, `explicit_range`) on the sample-shop fixture world:

- the default Chat path (`engine.run` through `runner.ask`): the answer's raw value equals what
  the dashboard reader returns for the same scope and window (Tổng quan `queries.overview`, Phân
  tích `metric_view`, Kênh `channel_split`, the product card's `ProductProfit`);
- the tool loop (`metric_tools.run_tool` over `DataPortReader`): the same, for the ids it reads.

A metric Chat cannot answer stands in an exception table with its reason, and its honest outcome
is asserted too (a question, the capability line, or "Juli chưa có số liệu"): never a figure.
Every registry id is in exactly one table per path and scope, so nothing is skipped silently.
Fixture numbers only."""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest

from juli_backend.services.metrics import compute
from juli_backend.services.metrics.registry import METRICS
from tests.unit.analytics_agent.bank import combos, runner
from tests.unit.analytics_agent.bank.sqlite_data import SqliteServiceData
from tests.unit.analytics_agent.bank.world import build_sqlite, sqlite_factory

A, B = date(2026, 10, 2), date(2026, 10, 5)  # dimensions `explicit_range`
ITEM = "1002"  # dimensions `product_id`
SCOPES = {"shop": "shop", "product": "product_id"}

# ------------------------------------------------------------------ the default Chat path

#: metric -> scope -> the dashboard reader Chat's figure must equal
CHAT_COVERED: dict[str, frozenset[str]] = {
    **{
        m: frozenset({"shop", "product"})
        for m in (
            "gmv",
            "orders",
            "aov",
            "profit",
            "margin",
            "roas_break_even",
            "margin_gross",
            "margin_contribution",
            "cost_offers",
            "cost_marketing_pct",
        )
    },
    **{
        m: frozenset({"shop"})
        for m in ("units", "views", "clicks", "ctr", "ctor", "cost_ads", "roas", "cancelled_orders")
    },
    # w4-r4 t2: the shop's affiliate commission reads gold (Kênh's cost_affiliate), and its % of
    # net revenue is the registry's metric over gold; the product has no affiliate figure (D677)
    **{m: frozenset({"shop"}) for m in ("cost_affiliate", "cost_affiliate_pct")},
}

#: (metric, scope) Chat answers with no product figure ("—" or the refusal), while the dashboard
#: has none either: the asserted outcome is "no figure", never the shop's
CHAT_PRODUCT_GAP: dict[str, str] = {
    "views": "the bank world has no per-product traffic in this window: '—', never the shop's",
    "clicks": "the bank world has no per-product traffic in this window: '—', never the shop's",
    "ctr": "the bank world has no per-product traffic in this window: '—', never the shop's",
    "ctor": "the bank world has no per-product traffic in this window: '—', never the shop's",
    "cost_ads": "no per-product ads cost reader in Chat: 'Juli chưa có số liệu', never 0",
    "roas": "no per-product ads GMV: 'Juli chưa có số liệu', never a guessed ROAS",
    "cancelled_orders": "Tổng quan's cancelled row is shop-only: the capability line",
}

#: metrics Chat's default path does not answer with their own figure, by reason. HONEST = a
#: question, the capability line or the refusal (asserted: no figure); SUBSTITUTED = the phrase
#: safety net answers another metric under that metric's own label (gap rule
#: `phrase_safety_net`, recorded in combo_record.json; listed as a finding, not fixed here)
CHAT_SUBSTITUTED: dict[str, str] = {
    m: "phrase safety net answers another metric under its own label (gap: phrase_safety_net)"
    for m in (
        "net_revenue",
        "cancelled_gmv",
        "refund_gmv",
        "refund_orders",
        "in_transit_gmv",
        "in_transit_orders",
        "unknown_status_gmv",
        "delivered_revenue",
        "gross_profit",
        "margin_sale",
        "placed_ad_gmv",
        "channel_overlap_gmv",
        "roas_direct",
        "roi_kol",
        "orders_per_add_to_cart",
        "items_per_order",
        "ctr_ads",
        "ctor_ads",
        "channel_gmv_affiliate",
        "channel_gmv_ads",
        "channel_gmv_organic",
        "channel_net_revenue_organic",
        "channel_profit_organic",
        "channel_net_revenue_ads",
        "channel_profit_ads",
        "channel_share_affiliate",
        "channel_net_revenue_affiliate",
        # v10 §6.7 (D696): no Chat reader, the safety net answers đơn like channel_overlap_gmv
        "channel_overlap_orders",
        # ETL-G1 gap 21: no Chat reader yet (w4-r4 words it), the safety net answers the
        # channel's Lợi nhuận like for its siblings above
        "channel_profit_before_discount_organic",
        "channel_profit_before_discount_ads",
        "kol_gmv",
        "kol_share",
        "kol_net",
        "kol_status",
        "promo_programme_gmv",
        "promo_programme_orders",
        "promo_programme_gmv_per_buyer",
        "flash_sale_slot_gmv",
        "flash_sale_slot_orders",
        "flash_sale_slot_gmv_per_buyer",
        "flash_sale_slot_ctr",
        # b10-a2-metrics ids: no Chat reader, the safety net answers GMV / đơn / CTR / Lợi nhuận
        # (owner Q133 open: "chưa có" + the nearest metric by name instead)
        "flash_sale_product_gmv",
        "flash_sale_product_orders",
        "flash_sale_product_ctr",
        "profit_per_order",
        "profit_rate_order_value",
    )
}
#: (metric, scope) Chat answers with its own figure while no tab shows that figure for the scope
#: answered by Chat's per-campaign table (the campaigns' spend, reconciled to the dashboard's ONE
#: day total as on Đo lường), never a single shop or product figure
CHAT_CAMPAIGN: dict[str, str] = {
    "cost_ads_campaign": "Hiệu quả từng chiến dịch: each campaign's reconciled spend",
}
CHAT_NO_TILE: dict[tuple[str, str], str] = {
    ("units", "product"): "product units: no product tile (Phân tích has gmv / orders / aov)",
}
#: shop-scope metrics whose words name the voucher entity: the voucher reader answers its own
#: figures (gap `entity_word_in_metric`). No tab reads `voucher_daily` yet
#: (`metrics.promo_rows.voucher_totals` has no caller), so no dashboard figure to compare; a
#: product scope stays an honest stop (cost_offer_voucher: both scopes, as recorded before)
CHAT_VOUCHER: dict[str, str] = {
    "cost_offer_voucher": "the voucher entity's own cost (bank cases `voucher.cost`)",
    **{
        m: "the voucher entity's reader (order-level), not voucher_daily: no tab reads that"
        for m in (
            "voucher_gmv",
            "voucher_orders",
            "voucher_units",
            "voucher_claims",
            "voucher_cost",
            "voucher_cost_pct",
            "voucher_cost_per_order",
        )
    },
}
NO_FIGURE = {"needs_choice", "data_missing", "not_applicable", "unsupported"}


def _chat_table(metric: str, scope: str) -> str:
    if scope in CHAT_COVERED.get(metric, ()):
        return "covered"
    if (metric, scope) in CHAT_NO_TILE:
        return "no_tile"
    if scope == "product" and metric in CHAT_PRODUCT_GAP:
        return "product_gap"
    if metric in CHAT_CAMPAIGN:
        return "campaign"
    if metric in CHAT_SUBSTITUTED:
        return "substituted"
    if metric in CHAT_VOUCHER and (scope == "shop" or metric == "cost_offer_voucher"):
        return "voucher"
    return "honest"


def test_every_registry_metric_is_in_one_chat_table() -> None:
    named = set(CHAT_COVERED) | set(CHAT_PRODUCT_GAP) | set(CHAT_SUBSTITUTED) | set(CHAT_VOUCHER)
    named |= set(CHAT_CAMPAIGN)
    named |= {m for m, _ in CHAT_NO_TILE} | {m for m, _ in TOOL_NO_TILE} | set(TOOL_COVERED)
    assert named <= set(METRICS), sorted(named - set(METRICS))
    counts: dict[str, int] = {}
    for m in METRICS:
        for scope in SCOPES:
            t = _chat_table(m, scope)
            counts[t] = counts.get(t, 0) + 1
    print("Chat path, metric x scope:", counts)
    assert sum(counts.values()) == 2 * len(METRICS)


@pytest.fixture(scope="module")
def world(tmp_path_factory: pytest.TempPathFactory) -> tuple[Path, Any]:
    path = tmp_path_factory.mktemp("chat_parity") / "shop.sqlite"
    return path, build_sqlite(path)


@pytest.fixture(autouse=True)
def _ungated(monkeypatch: pytest.MonkeyPatch) -> None:
    """The seeded shop knows part of its GMV's costs: the profit gate is lowered for Chat and
    the dashboard alike (as the bank's `"ungated": true` cases do)."""
    from juli_backend.services.shopee_profit import shop_profit

    monkeypatch.setattr(shop_profit, "MIN_KNOWN_GMV_SHARE_PCT", Decimal(0))


def _f(v: Any) -> float | None:
    return None if v is None else float(v)


async def dashboard(
    factory: Any, shop_id: Any, metric: str, item: str | None, a: date, b: date
) -> float | None:
    """The dashboard's own figure for one metric, read by the tab's reader (no Chat code)."""
    from juli_backend.services.shopee_analytics import metric_view, queries
    from juli_backend.services.shopee_analytics.channel_split import channel_split

    async with factory() as s:
        try:
            if metric in ("margin_gross", "margin_contribution", "cost_offers"):
                kpis = (
                    await channel_split(
                        s, shop_id, period="custom", start=a, end=b, product_id=item
                    )
                ).get("kpis") or {}
                v = kpis.get({"cost_offers": "cost_offers"}.get(metric, f"{metric}_pct"))
                return None if v is None else (float(v) if metric == "cost_offers" else v / 100)
            if metric == "cost_marketing_pct":
                if item is not None:
                    return None  # no product net revenue on any tab
                kpis = (await channel_split(s, shop_id, period="custom", start=a, end=b)).get(
                    "kpis"
                ) or {}
                body = await queries.overview(s, shop_id, period="custom", start=a, end=b)
                nr = (body.get("profit") or {}).get("net_revenue")
                return _f(
                    compute.raw_value(
                        "cost_marketing_pct",
                        {"net_revenue": None if nr is None else Decimal(str(nr))},
                        given={"cost_marketing": Decimal(str(kpis["cost_marketing"]))},
                    )
                )
            if metric in ("cost_affiliate", "cost_affiliate_pct") and item is None:
                kpis = (await channel_split(s, shop_id, period="custom", start=a, end=b)).get(
                    "kpis"
                ) or {}
                if metric == "cost_affiliate":
                    return _f(kpis.get("cost_affiliate"))
                body = await queries.overview(s, shop_id, period="custom", start=a, end=b)
                nr = (body.get("profit") or {}).get("net_revenue")
                raw = compute.raw_value(
                    "cost_affiliate_pct",
                    {"net_revenue": None if nr is None else Decimal(str(nr))},
                    given={"cost_affiliate": Decimal(str(kpis["cost_affiliate"]))},
                )
                # Chat states `read_metric`'s value: the registry's own rounding of that raw
                rule = METRICS["cost_affiliate_pct"].rounding
                return None if raw is None else _f(compute.round_value(rule, raw))
            if item is not None and metric in ("gmv", "orders", "aov"):
                mv = await metric_view.metric_view(
                    s, shop_id, metric=metric, period="custom", start=a, end=b, product_id=item
                )
                return _f((mv.get("total") or {}).get("now"))
        finally:
            await s.rollback()
    if item is not None:  # profit / margin / ROAS hoà vốn: the product card's figure
        key = {"profit": "profit", "margin": "margin_pct", "roas_break_even": "break_even"}
        return _f(
            await runner.screen_value(
                factory,
                shop_id,
                {"screen": f"product.{item}.{key[metric]}", "from": str(a), "to": str(b)},
            )
        )
    agent = {"cost_ads": "ads_spend", "cancelled_orders": None}.get(metric, metric)
    screen = "overview.cancelled_after_confirm" if agent is None else combos.OVERVIEW_KEY[agent]
    return _f(
        await runner.screen_value(
            factory, shop_id, {"screen": screen, "from": str(a), "to": str(b)}
        )
    )


def _close(chat: float | None, screen: float | None) -> bool:
    if chat is None or screen is None:
        return chat is None and screen is None
    return abs(chat - screen) <= 1e-6 * max(1.0, abs(screen))


@pytest.mark.parametrize("scope", list(SCOPES))
@pytest.mark.parametrize("metric", list(METRICS))
async def test_chat_figure_equals_the_dashboard_reader(
    metric: str, scope: str, world: tuple[Path, Any]
) -> None:
    path, shop_id = world
    table = _chat_table(metric, scope)
    case = combos.data_case("explicit_range", SCOPES[scope], metric, "value")
    async with sqlite_factory(path) as factory:
        data = SqliteServiceData(factory, shop_id)
        out = await runner.ask(factory, data, shop_id, case)
        answers = [a for a in out.of("data_answer") if a.get("kind") == "metric_total"]
        if table == "covered":
            assert out.stop_reasons == ["data_answer"] and len(answers) == 1, out.stop_reasons
            chat = _f(answers[0].get("value_raw"))
            want = await dashboard(
                factory, shop_id, metric, ITEM if scope == "product" else None, A, B
            )
            assert _close(chat, want), f"{metric}/{scope}: Chat {chat} != dashboard {want}"
        elif table == "no_tile":  # a figure, but no tab shows it for this scope
            assert out.stop_reasons == ["data_answer"] and len(answers) == 1, out.stop_reasons
        elif table == "product_gap":
            figures = [a.get("value_raw") for a in answers]
            assert all(v is None for v in figures), f"{metric}: a product figure {figures}"
            assert out.stop_reasons in (["data_answer"], ["data_missing"], ["not_applicable"])
            assert all(a.get("value") in (None, "—") for a in answers)
        elif table == "honest":
            assert set(out.stop_reasons) <= NO_FIGURE and not answers, (
                f"{metric}/{scope}: {out.stop_reasons} {[a.get('value') for a in answers]}"
            )
        elif table == "campaign":  # the per-campaign table, never one shop/product figure
            tables = [a for a in out.of("data_answer") if a.get("kind") == "top_products"]
            assert out.stop_reasons == ["data_answer"] and not answers, out.stop_reasons
            assert tables and all("chiến dịch" in str(a.get("title_vi")) for a in tables), tables
        elif table == "voucher":  # the voucher entity's own figures, never another metric's
            titles = [str(a.get("title_vi") or "") for a in answers]
            assert answers and all("voucher" in t for t in titles), titles
        # substituted: listed with their reason (the combo bank judges them)


# ------------------------------------------------------------------ the tool loop

TW_A, TW_B = date(2026, 10, 1), date(2026, 10, 7)
TOOL_ITEM = "1001"
#: (metric, scope) the tool loop reads -> how the dashboard figure is shown by the tool (its
#: `value` is the registry-rounded figure: points for a share, as the dashboard shows it)
TOOL_COVERED: dict[str, frozenset[str]] = {
    **{
        m: frozenset({"shop", "product"})
        for m in ("gmv", "orders", "aov", "cost_ads", "cost_ads_campaign")
    },
    **{
        m: frozenset({"shop"})
        for m in (
            "units",
            "net_revenue",
            "profit",
            "cost_affiliate",
            "cost_offers",
            "cost_marketing",
            "cost_ads_pct",
            "cost_affiliate_pct",
            "cost_offers_pct",
            "cost_marketing_pct",
            "roas",
            "views",
            "clicks",
            "ctr",
            "ctor",
            "margin",
            "margin_gross",
            "margin_contribution",
            "profit_per_order",
            "profit_rate_order_value",
        )
    },
}
#: (metric, scope) the tool loop reads but no dashboard tile shows as such
TOOL_NO_TILE: dict[tuple[str, str], str] = {
    ("units", "product"): "product units: no product tile (Phân tích has gmv / orders / aov)",
    ("placed_ad_gmv", "shop"): "placed ads GMV: an input of ROAS, no tile of its own",
    ("items_per_order", "shop"): "items per order: no tile (registry units / orders)",
    ("items_per_order", "product"): "items per order: no tile (registry units / orders)",
}


async def tool_dashboard(factory: Any, shop_id: Any, metric: str, item: str | None) -> float | None:
    """The dashboard figure as the tool shows it (registry rounding: dong, points, x0.01)."""
    if metric == "cost_ads_campaign":  # every campaign of the scope: they sum to cost_ads
        metric = "cost_ads"
    from juli_backend.services.shopee_analytics import metric_view, queries
    from juli_backend.services.shopee_analytics.channel_split import channel_split

    async with factory() as s:
        try:
            kpis = (
                await channel_split(
                    s, shop_id, period="custom", start=TW_A, end=TW_B, product_id=item
                )
            ).get("kpis") or {}
            if item is not None:
                if metric == "cost_ads":
                    return _f(kpis.get("cost_ads"))
                mv = await metric_view.metric_view(
                    s,
                    shop_id,
                    metric=metric,
                    period="custom",
                    start=TW_A,
                    end=TW_B,
                    product_id=item,
                )
                return _f((mv.get("total") or {}).get("now"))
            body = await queries.overview(s, shop_id, period="custom", start=TW_A, end=TW_B)
        finally:
            await s.rollback()
    sm, prof = body.get("shop_metrics") or {}, body.get("profit") or {}
    direct = {
        "gmv": sm.get("gmv"),
        "orders": sm.get("orders"),
        "aov": sm.get("aov"),
        "units": sm.get("units"),
        "views": sm.get("views"),
        "clicks": sm.get("clicks"),
        "profit": sm.get("profit"),
        "cost_ads": sm.get("ad_spend"),
        "roas": sm.get("ads_roas_placed"),
        "net_revenue": prof.get("net_revenue"),
        "cost_affiliate": kpis.get("cost_affiliate"),
        "cost_offers": kpis.get("cost_offers"),
        "cost_marketing": kpis.get("cost_marketing"),
        "ctr": None if sm.get("ctr") is None else sm["ctr"] * 100,
        "ctor": None if sm.get("ctor") is None else sm["ctor"] * 100,
        "margin": (body.get("shop_profit") or {}).get("margin_pct"),  # Tổng quan, in points
        "margin_gross": kpis.get("margin_gross_pct"),
        "margin_contribution": kpis.get("margin_contribution_pct"),
    }
    if metric in direct:
        return _f(direct[metric])
    if metric in ("profit_per_order", "profit_rate_order_value"):  # over Tổng quan's own parts
        parts = {k: Decimal(str(sm[k])) for k in ("profit", "orders", "aov")}
        ppo = compute.ratio_value(
            "profit_per_order", profit=parts["profit"], orders=parts["orders"]
        )
        if metric == "profit_per_order":
            return _f(ppo)
        rate = compute.ratio_value(
            "profit_rate_order_value", profit_per_order=ppo, aov=parts["aov"]
        )
        return None if rate is None else float(rate) * 100
    line = metric.removesuffix("_pct")  # Kênh's cost line over Tổng quan's net revenue
    v = compute.raw_value(
        metric,
        {"net_revenue": Decimal(str(prof["net_revenue"]))},
        given={line: Decimal(str(kpis[line]))},
    )
    return None if v is None else float(v) * 100


@pytest.mark.parametrize("scope", list(SCOPES))
@pytest.mark.parametrize("metric", list(METRICS))
async def test_tool_loop_figure_equals_the_dashboard_reader(
    metric: str, scope: str, world: tuple[Path, Any]
) -> None:
    from juli_backend.services.analytics_agent import metric_tools

    path, shop_id = world
    item = TOOL_ITEM if scope == "product" else None
    async with sqlite_factory(path) as factory:
        reader = metric_tools.DataPortReader(SqliteServiceData(factory, shop_id))
        res = await metric_tools.run_tool(
            reader,
            {
                "metric": metric,
                "scope": scope,
                "start": str(TW_A),
                "end": str(TW_B),
                "item_id": item,
            },
            TW_B,
        )
        if scope in TOOL_COVERED.get(metric, ()):
            assert not res.get("no_data") and res.get("value") is not None, res
            want = await tool_dashboard(factory, shop_id, metric, item)
            assert want is not None and abs(float(res["value"]) - want) <= 0.5 + 0.05 * (
                metric.endswith(("_pct", "ctr", "ctor"))
            ), f"{metric}/{scope}: tool {res['value']} != dashboard {want}"
        elif (metric, scope) in TOOL_NO_TILE:
            assert res.get("value") is not None, res
        else:  # no figure: the refusal names the gap, never a 0
            assert res.get("no_data") or res.get("error"), res
            assert res.get("value") is None, res
