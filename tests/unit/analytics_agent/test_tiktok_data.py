"""T2: the Chat DATA layer is platform-aware and safe for a TikTok shop (TikTok stays OFF in the
engine; T3 turns it on). A `ServiceData` built with `platform="tiktok"` never returns a
profit-like number without ads spend on every day of the period, on every reader the chains,
lookups, entities, weekly analysis and advisor use. Synthetic data only; the service readers
(overview, channel split, metric view, critical) answer what the real ones answer for a
TikTok shop: numbers, since they do not know the ads scope is missing."""

from __future__ import annotations

import json
import uuid
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import date, timedelta
from typing import Any

import pytest

from juli_backend.services.analytics_agent import chains, entities, lookup, weekly
from juli_backend.services.analytics_agent.data_service import ServiceData
from juli_backend.services.analytics_agent.gold_reads import DayValues, ReadWindow
from juli_backend.services.analytics_agent.labels import labels_for, shopee_labels, tiktok_labels
from juli_backend.services.analytics_agent.types import TIKTOK_UNKNOWN_REASON
from juli_backend.services.metrics.registry import REASON_ADS_SCOPE_MISSING, Level
from tests.unit.analytics_agent.fakes import AS_OF, SPLIT, FakeJev, days, shop_rows, source_rows

SHOP = uuid.uuid4()
FIRST = AS_OF - timedelta(days=60)
PRESET = "last_7d_vs_prev_7d"
#: invented numbers that must never reach an answer of a TikTok shop without ads spend
#: registry id -> the canned shop row's key
_SHOP_KEY = {
    "gmv": "gmv",
    "orders": "orders",
    "units": "units",
    "views": "views",
    "clicks": "clicks",
    "cost_ads": "ads_spend",
    "placed_ad_gmv": "ads_gmv",
}
LEAKS = ("7,654", "7654", "5,432", "5432", "3,210", "3210", "31.7", "4.37", "9,876", "9876")


class _Session:
    async def rollback(self) -> None:
        return None


@asynccontextmanager
async def _factory() -> AsyncIterator[_Session]:
    yield _Session()


def _overview(a: date, b: date) -> dict[str, Any]:
    k = 7_654_000 + b.day * 10
    bridge = {
        "product_profit": k + 1,
        "ads_unattributed": 100,
        "ads_no_order_days": 0,
        "other_marketing": 0,
        "profit": k,
        "ads_charged": 5_432_000,
        "ads_total": 5_432_000,
    }
    return {
        "shop_metrics": {"ad_spend": 5_432_000, "ads_roas_placed": 4.37 + b.day / 100, "gmv": 9e6},
        "shop_profit": {
            "profit": k,
            "margin_pct": 31.7 + b.day / 10,
            "net_revenue": 8_100_000 + b.day,
            "gmv_share_pct": 100,
            "ads_charged": 5_432_000,
            "bridge": bridge,
        },
        "profit": {"break_even_roas": 4.37, "profit_vnd": k, "margin_pct": 31.7, "bridge": bridge},
    }


def _split(a: date, b: date) -> dict[str, Any]:
    kp = {"cost_ads": 3_210_000 + b.day, "cost_affiliate": 100_000, "cost_offers": 50_000}
    return {"kpis": dict(kp), "kpis_prev": dict(kp), "rows": []}


class CannedData(ServiceData):
    """The real `ServiceData` gate over canned SQL rows and canned (ungated) service bodies."""

    def __init__(self, platform: str = "tiktok", ads_on: Any = None, **kw: Any) -> None:
        super().__init__(_factory, SHOP, platform=platform, **kw)
        #: day -> does the shop have an ads figure that day (NULL is not 0)
        self.ads_on = ads_on or (lambda d: False)
        self.shop_rows_ = shop_rows(
            FIRST,
            AS_OF,
            gmv=lambda d: 1_000_000 + (200_000 if d > SPLIT else 0),
            orders=lambda d: 10.0 + (3 if d > SPLIT else 0),
            units=12.0,
            views=1000.0,
            clicks=100.0,
            ads_spend=lambda d: 5_432_000.0 if self.ads_on(d) else None,
            ads_gmv=lambda d: 9_876_000.0 if self.ads_on(d) else None,
        )
        self.source_rows_ = (
            source_rows(FIRST, AS_OF, "video", views=400.0, clicks=40.0, orders=4.0, gmv=400_000.0)
            + source_rows(
                FIRST, AS_OF, "the_san_pham_khac", views=500.0, clicks=50.0, orders=6.0, gmv=6e5
            )
            + source_rows(
                FIRST,
                AS_OF,
                "trang_shop",
                views=lambda d: 100.0 if d <= SPLIT else 10.0,
                clicks=lambda d: 10.0 if d <= SPLIT else 1.0,
                orders=0.0,
                gmv=0.0,
            )
        )
        self.svc_calls: list[tuple[str, dict[str, Any]]] = []
        self._items_cache = {"p1": ("Áo thun", None)}  # the catalogue read is not under test

    async def last_complete_day(self, end: date) -> date | None:
        return max((r["day"] for r in self.shop_rows_ if r["day"] <= end and r["complete"]),
                   default=None)  # fmt: skip

    async def _gold(
        self,
        ids: tuple[str, ...],
        window: ReadWindow,
        *,
        level: Level = Level.shop,
        item: str | None = None,
        per_entity: bool = False,
    ) -> list[DayValues]:
        """The canned gold days, by registry id (the typed read's own shape, D670)."""

        def inside(d: date) -> bool:
            return (window.start is None or window.start <= d) and d <= window.end

        if level is Level.shop:
            return [
                DayValues(r["day"], None, r["complete"], {i: r[_SHOP_KEY[i]] for i in ids})
                for r in self.shop_rows_
                if inside(r["day"])
            ]
        if item is not None and (level is Level.product or window.start is None):
            return []  # one product's own rows (`_item_daily`): none in these fixtures
        if level is Level.channel:
            return [
                DayValues(r["day"], r["source"], None, {i: r[i] for i in ids})
                for r in self.source_rows_
                if inside(r["day"])
            ]
        assert window.start is not None
        canned = {"gmv": 5e5, "orders": 5.0, "units": 5.0}
        return [
            DayValues(d, "p1", None, {i: canned[i] for i in ids})
            for d in days(window.start, window.end)
        ]

    async def _q(self, sql: str, **p: Any) -> list[dict[str, Any]]:
        if "stock_history" in sql:
            return [{"item_id": "p1", "day": AS_OF, "min_available": 0, "statuses": "normal"}]
        raise AssertionError(f"unexpected SQL: {sql[:60]}")

    async def _svc(self, fn_name: str, **kw: Any) -> Any:
        self.svc_calls.append((fn_name, kw))
        a, b = kw["start"], kw["end"]
        if fn_name == "overview":
            return _overview(a, b)
        if fn_name == "channel_split":
            return _split(a, b)
        if fn_name == "critical":
            return {
                "items": [{"product_id": "p1", "margin_pct": 31.7, "change_kinds": []}],
                "in_band": [{"product_id": "p2", "margin_pct": 31.7}],
            }
        return {
            "metric": kw["metric"],
            "total": {"now": 0.317, "prev": 0.3, "change": 0.017, "impact": 100},
            "channels": [
                {"key": "video", "now": 0.317, "prev": 0.3, "change": 0.017, "impact": 50},
                {"key": "trang_shop", "now": None, "prev": None, "change": None, "impact": None},
            ],
            "products": [{"key": "p1", "now": 0.317, "prev": 0.3, "change": 0.017, "impact": 50}],
        }

    async def _reco_env(self, s: Any, a: date, b: date) -> Any:
        raise AssertionError("a TikTok port without ads spend must not read the Shopee profit env")


def _no_leak(obj: Any) -> None:
    text = json.dumps(obj, default=str, ensure_ascii=False)
    assert not [s for s in LEAKS if s in text], text[:400]


def _port(platform: str = "tiktok", ads: bool = False) -> CannedData:
    return CannedData(platform, ads_on=(lambda d: True) if ads else None)


# ---------------------------------------------------------------- C2 lookup


@pytest.mark.parametrize(
    "metric", ["profit", "margin", "roas_break_even", "cost_ratio", "ads_spend", "roas"]
)
async def test_lookup_of_a_profit_like_metric_is_a_dash_not_a_number(metric: str) -> None:
    out = await lookup.run_lookup(_port(), tiktok_labels(), "metric_total", metric, PRESET, AS_OF)
    assert out["value"] == "—" and out["value_raw"] is None, out
    _no_leak(out)


async def test_lookup_of_gmv_orders_aov_is_still_answered() -> None:
    for metric in ("gmv", "orders", "aov", "ctr", "ctor", "views"):
        out = await lookup.run_lookup(
            _port(), tiktok_labels(), "metric_total", metric, PRESET, AS_OF
        )
        assert isinstance(out["value_raw"], int | float), metric
        assert out["value"] != "—", metric


async def test_the_gate_opens_only_when_every_day_of_the_period_has_ads_spend() -> None:
    every = _port(ads=True)
    out = await lookup.run_lookup(every, tiktok_labels(), "metric_total", "profit", PRESET, AS_OF)
    assert out["value_raw"] is not None
    # all days but one inside the current period: "any day" would open it, "every day" must not
    hole = AS_OF - timedelta(days=2)
    part = CannedData("tiktok", ads_on=lambda d: d != hole)
    out = await lookup.run_lookup(part, tiktok_labels(), "metric_total", "profit", PRESET, AS_OF)
    assert out["value"] == "—" and out["value_raw"] is None
    assert await part.ads_known(AS_OF - timedelta(days=6), AS_OF) is False
    assert await part.ads_known(AS_OF - timedelta(days=60), hole - timedelta(days=1)) is True


# ---------------------------------------------------------------- C2 why (chains)


@pytest.mark.parametrize(
    ("chain", "metric"),
    [
        ("profit_change", "profit"),
        ("profit_change", "margin"),
        ("ads_change", "roas"),
        ("ads_change", "ads_spend"),
        ("cost_change", "cost_ratio"),
    ],
)
async def test_why_of_a_profit_like_metric_is_data_missing_with_no_number(
    chain: str, metric: str
) -> None:
    res = await chains.run_chain(_port(), chain, metric, PRESET, AS_OF)
    assert res.stop_reason == "data_missing", (res.stop_reason, res.steps)
    _no_leak(res.json(tiktok_labels()))


async def test_why_of_a_profit_metric_with_ads_everywhere_reads_the_services() -> None:
    res = await chains.run_chain(_port(ads=True), "profit_change", "profit", PRESET, AS_OF)
    assert res.stop_reason != "data_missing" or res.findings[0].now is not None


# ---------------------------------------------------------------- C2 entity (per product)


@pytest.mark.parametrize("metric", ["profit", "margin", "roas_break_even"])
async def test_a_products_profit_figures_are_a_dash_without_ads_spend(metric: str) -> None:
    got = await entities.run_entity(
        None, _port(), {}, metric, PRESET, AS_OF, item_id="p1", item_name="Áo thun"
    )
    assert got and all(a["value"] == "—" and a["value_raw"] is None for a in got), got
    _no_leak(got)


async def test_product_loss_and_ads_entities_have_no_rows_without_ads_spend() -> None:
    port = _port()
    for kind in ("product_loss", "campaign", "ads_total", "ad_line"):
        got = await entities.run_entity(kind, port, {"ad_line": "ads_shop"}, None, PRESET, AS_OF)
        assert got == [], kind
    assert await port.product_profit_rows(AS_OF - timedelta(days=6), AS_OF) == []
    assert await port.campaign_rows(AS_OF - timedelta(days=6), AS_OF) == []
    assert await port.ads_period(AS_OF - timedelta(days=6), AS_OF) is None


# ---------------------------------------------------------------- C2 template data


@pytest.mark.parametrize(
    ("chain", "metric"), [("profit_change", "margin"), ("cost_change", "cost_ratio")]
)
async def test_margin_and_cost_templates_read_no_number(chain: str, metric: str) -> None:
    port = _port()
    res = await chains.run_chain(port, chain, metric, "last_7d_vs_prev_7d", AS_OF)
    assert res.stop_reason == "data_missing"
    out = await lookup.run_lookup(port, tiktok_labels(), "metric_total", metric, PRESET, AS_OF)
    assert out["value_raw"] is None
    _no_leak([res.json(tiktok_labels()), out])


# ---------------------------------------------------------------- C2 follow-up / explain reads


async def test_follow_up_figures_of_a_gated_answer_hold_no_profit_number() -> None:
    """A follow-up is answered from what the previous answer showed: a gated answer shows
    nothing to repeat, and the raw rows a later question reads carry no ads figure."""
    port = _port()
    rows = await port.shop_daily(AS_OF)
    assert all(r["ads_spend"] is None and r["ads_gmv"] is None for r in rows)
    _no_leak(await port.shop_daily(AS_OF, "p1"))
    out = await lookup.run_lookup(port, tiktok_labels(), "metric_total", "profit", PRESET, AS_OF)
    assert out["before_vi"] == "—" and out["delta"]["text_vi"] == "–"


async def test_explain_reads_no_margin_or_profit_of_a_product_or_the_critical_list() -> None:
    port = _port()
    crit = await port.critical(AS_OF - timedelta(days=6), AS_OF)
    assert all(i["margin_pct"] is None for i in crit["items"] + crit["in_band"])
    p = await port.product_profit("p1", AS_OF - timedelta(days=6), AS_OF)
    assert p is not None
    assert all(p[k] is None for k in ("profit", "margin_pct", "break_even_roas"))
    assert p["reason_code"] == REASON_ADS_SCOPE_MISSING
    mv = await port.metric_view("margin", AS_OF - timedelta(days=6), AS_OF, None)
    assert mv["total"]["now"] is None and all(c["now"] is None for c in mv["channels"])
    assert all(c["now"] is None for c in mv["products"])
    _no_leak([crit, p, mv])


# ---------------------------------------------------------------- C2 advise / weekly data


async def test_weekly_analysis_data_shows_no_ads_cost_roas_or_profit() -> None:
    events, _out = await weekly.run_weekly(
        _port(), None, FakeJev(lambda s, q: {}), tiktok_labels(), AS_OF
    )
    _no_leak(events)
    table = next(e for e in events if e.get("title_vi", "").find("so với") >= 0)
    by = {r["label_vi"]: r["value_vi"] for r in table["rows"]}
    assert by["Chi phí QC"] == "—" and by["ROAS"] == "—" and by["GMV"] != "—"


async def test_advisor_data_readers_return_unknown_not_zero() -> None:
    port, a, b = _port(), AS_OF - timedelta(days=6), AS_OF
    assert await port.budget_days(a, b) == []
    assert await port.campaign_rows(a, b) == []
    assert await port.open_cards() == []
    low = await port.cost_lines(a, b)
    assert all(low[k] is None for k in ("cost_ads", "cost_affiliate", "cost_offers"))
    pair = await port.cost_lines_pair(a, b, a - timedelta(days=7), b - timedelta(days=7))
    assert all(v is None for side in pair for k, v in side.items() if k.startswith("cost_"))
    ov = await port.overview(a, b)
    assert ov["profit"]["break_even_roas"] is None and ov["shop_profit"]["profit"] is None
    assert ov["shop_metrics"]["ad_spend"] is None and ov["shop_metrics"]["ads_roas_placed"] is None
    assert ov["shop_profit"]["bridge"]["product_profit"] is None
    assert ov["unavailable"]["profit"] == REASON_ADS_SCOPE_MISSING


# ---------------------------------------------------------------- C3 Tab cửa hàng


async def test_tab_cua_hang_is_in_no_sum_and_its_orders_are_unknown() -> None:
    port = _port()
    rows = await port.source_daily(AS_OF - timedelta(days=6), AS_OF)
    tab = [r for r in rows if r["source"] == "trang_shop"]
    assert tab and all(r["orders"] is None and r["in_total"] is False for r in tab)
    assert all(r.get("in_total", True) for r in rows if r["source"] != "trang_shop")
    # a views drop that only the Tab shows is not a finding of a TikTok shop's total
    res = await chains.run_chain(port, "ctr_change", "views", PRESET, AS_OF)
    assert not [f for f in res.findings if f.node.startswith("trang_shop")], res.findings
    shopee = CannedData("shopee")
    rows = await shopee.source_daily(AS_OF - timedelta(days=6), AS_OF)
    assert all(
        r["orders"] == 0.0 and "in_total" not in r for r in rows if r["source"] == "trang_shop"
    )


async def test_tab_cua_hang_label_on_tiktok_and_trang_shop_on_shopee() -> None:
    assert tiktok_labels().source("trang_shop") == "Tab cửa hàng"
    assert labels_for("tiktok").source("trang_shop") == "Tab cửa hàng"
    assert shopee_labels().source("trang_shop") == "Trang shop"
    assert labels_for("shopee").source("trang_shop") == "Trang shop"


async def test_tiktok_labels_carry_no_shopee_wording() -> None:
    t = tiktok_labels()
    text = json.dumps([t.sources, t.metrics, t.kinds], ensure_ascii=False)
    assert "Shopee" not in text and "Trang shop" not in text


# ---------------------------------------------------------------- C4 unknown entities


async def test_voucher_affiliate_kol_stock_and_ad_lines_are_one_explicit_unknown() -> None:
    port, a, b = _port(), AS_OF - timedelta(days=6), AS_OF
    assert await port.voucher_figures(a, b) is None
    assert await port.ad_lines(a, b) is None
    for item in (None, "1001"):  # D674: affiliate is the one entity kind read
        got = await port.entity_totals("affiliate", a, b, item)
        assert got == {
            "orders": None,
            "gmv": None,
            "cost": None,
            "unknown": TIKTOK_UNKNOWN_REASON,
        }, item
    assert await port.stock_events(a, b) == []  # no stock history: nothing is said, never "0 out"
    for kind in ("voucher", "affiliate", "ad_line"):
        got = await entities.run_entity(kind, port, {}, "orders", PRESET, AS_OF)
        assert got == [], kind


# ---------------------------------------------------------------- C10 names


async def test_tiktok_names_come_from_the_products_table(monkeypatch: pytest.MonkeyPatch) -> None:
    from juli_backend.repositories import shopee_analytics as repo

    async def no_items(self: Any, shop_id: uuid.UUID) -> list[Any]:
        return []

    async def listed(self: Any, shop_id: uuid.UUID) -> dict[str, str]:
        return {"p1": "Áo thun cổ tròn"}

    monkeypatch.setattr(repo.PlatformItemsRepo, "all_items", no_items)
    monkeypatch.setattr(repo.PlatformItemsRepo, "listed_names", listed)
    port = CannedData("tiktok")
    port._items_cache = None
    assert await port.item_names(["p1", "p9"]) == {"p1": "Áo thun cổ tròn", "p9": "p9"}
    assert [c["name"] for c in await port.catalog_search("áo thun")] == ["Áo thun cổ tròn"]
    shopee = CannedData("shopee")
    shopee._items_cache = None
    assert await shopee.item_names(["p1"]) == {"p1": "p1"}  # Shopee never reads `products`


# ---------------------------------------------------------------- default platform = Shopee


async def test_default_platform_is_shopee_and_shopee_is_untouched() -> None:
    assert ServiceData(_factory, SHOP).platform == "shopee"
    port = CannedData("shopee", ads_on=lambda d: False)
    out = await lookup.run_lookup(port, shopee_labels(), "metric_total", "profit", PRESET, AS_OF)
    assert out["value_raw"] is not None  # no gate, no `ads_known`, no platform passed down
    res = await chains.run_chain(port, "profit_change", "profit", PRESET, AS_OF)
    assert res.stop_reason != "data_missing"
    ov = await port.overview(AS_OF - timedelta(days=6), AS_OF)
    assert ov == _overview(AS_OF - timedelta(days=6), AS_OF) and "unavailable" not in ov
    assert all("platform" not in kw for _fn, kw in port.svc_calls)
    rows = await port.shop_daily(AS_OF)
    assert all(r["ads_spend"] is None for r in rows)  # raw rows, as stored
    shop = CannedData("shopee", ads_on=lambda d: d.day % 2 == 0)
    assert any(r["ads_spend"] is not None for r in await shop.shop_daily(AS_OF))


async def test_the_platform_reaches_the_services_only_for_tiktok(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from juli_backend.services.shopee_analytics import channel_split, metric_view, queries

    seen: list[tuple[str, Any]] = []

    def spy(name: str) -> Any:
        async def fn(session: Any, shop: uuid.UUID, **kw: Any) -> dict[str, Any]:
            seen.append((name, kw.get("platform", "<default>")))
            return {}

        return fn

    monkeypatch.setattr(queries, "overview", spy("overview"))
    monkeypatch.setattr(queries, "critical", spy("critical"))
    monkeypatch.setattr(channel_split, "channel_split", spy("channel_split"))
    monkeypatch.setattr(metric_view, "metric_view", spy("metric_view"))
    a, b = AS_OF - timedelta(days=6), AS_OF
    for plat in ("shopee", "tiktok"):
        port = ServiceData(_factory, SHOP, platform=plat)

        async def _gold(ids: Any, window: Any, **kw: Any) -> list[DayValues]:
            return [DayValues(d, None, True, {"cost_ads": 1.0}) for d in days(a, b)]

        monkeypatch.setattr(port, "_gold", _gold)
        await port.overview(a, b)
        await port.critical(a, b)
        await port.metric_view("gmv", a, b, None)
        await port.cost_lines(a, b)
    shopee = [p for n, p in seen[: len(seen) // 2]]
    tiktok = [p for n, p in seen[len(seen) // 2 :]]
    assert set(shopee) == {"<default>"} and set(tiktok) == {"tiktok"}
