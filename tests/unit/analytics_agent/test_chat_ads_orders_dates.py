"""b1201f-t2: Chat answers about ads profit, order drops, the days compared, campaign totals and
voucher dates (live check 01/12, rows 1, 2, 5, 9-12). Synthetic figures only; no paid call."""

from __future__ import annotations

from datetime import date, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest

from juli_backend.services.analytics_agent import (
    AskRequest,
    advisor,
    applies,
    chains,
    lookup,
    routing,
    step4,
    windows,
)
from juli_backend.services.analytics_agent.data_service import (
    ads_period_figures,
)
from juli_backend.services.analytics_agent.frames import blocks, contract, writer
from juli_backend.services.analytics_agent.frames.validator import SlotRules
from juli_backend.services.exports.collect import _figures as _export_figures
from juli_backend.services.shopee_analytics.channel_split import channel_split
from juli_backend.services.shopee_analytics.loaders import AdsDaily
from juli_backend.services.shopee_profit import shop_profit
from juli_backend.services.shopee_profit.ads_days import (
    SOURCE_CONNECTOR,
    SOURCE_INCOME_TOPUP,
)
from tests.support.shopee_analytics import CUR_END, CUR_START
from tests.unit.analytics_agent.bank.sqlite_data import SqliteServiceData
from tests.unit.analytics_agent.bank.world import build_sqlite, sqlite_factory
from tests.unit.analytics_agent.fakes import (
    FakeCardEngine,
    FakeData,
    FakeEntityData,
    FakeJev,
    FakeLLM,
    shop_rows,
)
from tests.unit.analytics_agent.test_cards import ch
from tests.unit.analytics_agent.test_engine import SHOP, L, full, go
from tests.unit.analytics_agent.test_routing import ans, intent

DATA_END = date(2026, 11, 28)  # newest complete data day (a Saturday)
YDAY = date(2026, 11, 30)  # as_of: two days after the data stops


def _status(**kw: Any) -> dict[str, Any]:
    base = {"question_type": "status", "metric_phrase": "profit", "metric_key": "profit"}
    return intent(**(base | kw))


# ------------------------------------------------------------------ F7: ads profit or loss


@pytest.mark.parametrize(
    "said",
    [
        {"raw_text": "Quảng cáo 7 ngày qua lãi hay lỗ?"},
        {"raw_text": "quang cao 7 ngay qua lai hay lo"},
        {"raw_text": "Quảng cáo tuần này có lãi không?"},
        {"raw_text": "Quảng cáo 30 ngày qua lỗ bao nhiêu"},
        {"raw_text": "Lợi nhuận sau quảng cáo 30 ngày qua"},
        {"raw_text": "Lợi nhuận quảng cáo 7 ngày qua"},
        {"raw_text": "7 ngày qua shop lãi hay lỗ từ quảng cáo"},
        {"raw_text": "DVHT đang lỗ hay lãi"},
        {"raw_text": "Quảng cáo lời không", "metric_key": "channel_profit_ads"},
        {"raw_text": "Quảng cáo 7 ngày qua lãi hay lỗ?", "metric_key": "margin"},
        {"entity_phrase": "ads", "metric_phrase": "profit or loss", "msg_text": "x và y"},
        {"entity_phrase": "advertising", "metric_phrase": "ad profit"},
    ],
)
def test_ads_profit_or_loss_is_an_ads_question(said: dict[str, Any]) -> None:
    assert routing.entity_kind(_status(**said)) == "ads_total"


@pytest.mark.parametrize(
    "said, kind",
    [
        ({"raw_text": "Chiến dịch quảng cáo nào đang lỗ, nên chỉnh gì?"}, "campaign"),
        ({"raw_text": "Sản phẩm nào lỗ sau quảng cáo?"}, "product_loss"),
        ({"raw_text": "Dịch vụ hiển thị Shop+ 7 ngày qua lãi hay lỗ"}, "ad_line"),
        ({"raw_text": "Quảng cáo tiếp thị liên kết lỗ không"}, "affiliate"),
        (
            {
                "raw_text": "Vì sao lợi nhuận giảm, có phải do quảng cáo?",
                "question_type": "why_changed",
            },
            None,
        ),
        ({"raw_text": "Quảng cáo 7 ngày qua tốn bao nhiêu", "metric_phrase": "ad spend",
          "metric_key": "cost_ads"}, None),
        ({"raw_text": "Quảng cáo lại tăng chi phí", "metric_phrase": "ad spend",
          "metric_key": "cost_ads"}, None),
        ({"raw_text": "Quảng cáo áo thun lãi hay lỗ", "product_phrase": "áo thun"}, None),
        ({"raw_text": "Lợi nhuận 7 ngày qua"}, None),
        ({"entity_phrase": "ad campaign", "metric_phrase": "profit losing money after ads"},
         "campaign"),
        ({"source_phrase": "Organic", "metric_phrase": "profit losing money after ads"}, None),
        ({"entity_phrase": "ads", "metric_key": "ctr_ads",
          "metric_phrase": "ctr ads losing money"}, None),
        ({"raw_text": "Lợi nhuận sau quảng cáo của shop 7 ngày qua"}, None),
        ({"raw_text": "Lợi nhuận shop giảm vì quảng cáo đúng không"}, None),
    ],
)  # fmt: skip
def test_other_ads_and_profit_questions_keep_their_own_reader(
    said: dict[str, Any], kind: str | None
) -> None:
    assert routing.entity_kind(_status(**said)) == kind


def test_an_ads_profit_question_is_not_refused_as_a_pairing() -> None:
    it = _status(entity_phrase="ads", raw_text="Quảng cáo 7 ngày qua lãi hay lỗ?")
    assert applies.refusal(it, L) is None


def _daily(days: int = 7, covered: int = 7, source: str = SOURCE_CONNECTOR) -> AdsDaily:
    sources = {DATA_END - timedelta(days=i): source for i in range(covered)}
    return AdsDaily(
        Decimal(100), Decimal(500), Decimal(3), {}, covered, days, source_by_day=sources
    )


def _ad_rows(shop_plus: float | None = 20) -> list[dict[str, Any]]:
    return [
        {"key": "organic", "spend": None},
        {"key": "ads_product", "spend": 70},
        {"key": "ads_shop", "spend": shop_plus},
        {"key": "ads_other", "spend": 10},
    ]


#: registry components of the window (without the ads spend): the ads' `channel_profit_ads` is
#: 800 x (500 / 1000) x (250 / 800) - 100 = 25
def _components() -> dict[str, Decimal | None]:
    return {
        "net_revenue_known": Decimal(800),
        "cogs": Decimal(550),
        "packaging": Decimal(0),
        "fees": Decimal(0),
        "shipping_net": Decimal(0),
        "gmv": Decimal(1000),
        "ads_gmv_confirmed": Decimal(500),
        "affiliate_gmv": Decimal(0),
    }


def _figures(daily: AdsDaily, **kw: Any) -> dict[str, Any]:
    base = {"components": _components(), "withheld": False, "rows": _ad_rows()}
    return ads_period_figures(daily, **(base | kw))


def test_an_ads_period_reads_spend_gmv_roas_profit_and_the_other_ads_lines() -> None:
    got = _figures(_daily())
    assert (got["spend"], got["gmv"], got["roas"], got["profit_after_ads"]) == (100, 500, 5, 25)
    assert got["lines"] == [{"key": "ads_shop", "spend": 20}, {"key": "ads_other", "spend": 10}]


@pytest.mark.parametrize("daily", [_daily(covered=6), _daily(source=SOURCE_INCOME_TOPUP)])
def test_a_period_missing_an_ads_report_day_shows_no_ads_figure(daily: AdsDaily) -> None:
    got = _figures(daily)
    assert [got[k] for k in ("spend", "gmv", "roas", "profit_after_ads")] == [None] * 4
    assert got["lines"] == [{"key": "ads_shop", "spend": None}]


@pytest.mark.parametrize(
    "kw",
    [
        {"components": {**_components(), "ads_gmv_confirmed": None}},
        {"components": {**_components(), "net_revenue_known": Decimal(0)}},
        {"withheld": True},
    ],
)
def test_profit_is_unknown_without_its_registry_inputs(kw: dict[str, Any]) -> None:
    got = _figures(_daily(), **kw)
    assert got["profit_after_ads"] is None and got["roas"] == 5


class AdsData(FakeEntityData):
    """FakeEntityData plus the ads period reader (synthetic figures by the window's last day)."""


def _period(spend: float | None, gmv: float | None, profit: float | None) -> dict[str, Any]:
    return {
        "spend": spend,
        "gmv": gmv,
        "roas": None if spend is None or gmv is None else gmv / spend,
        "profit_after_ads": profit,
        "complete": spend is not None,
        "lines": [],
    }


def _shop(end: date = DATA_END) -> list[dict[str, Any]]:
    return shop_rows(end - timedelta(days=90), end, gmv=1000.0, orders=3.0, ads_spend=10.0)


async def _ask(
    data: FakeData, text: str, its: list[dict[str, Any]], jev: FakeJev
) -> tuple[Any, FakeLLM]:
    llm = FakeLLM({"restated_vi": "câu hỏi", "intents": its})
    r = AskRequest(shop_id=SHOP, platform="shopee", as_of=YDAY, text=text)
    sink, _ = await go(r, llm=llm, jev=jev, data=data)
    return sink, llm


def _lookup(metric: str) -> FakeJev:
    return FakeJev(
        lambda s, q: full(mode=ch("lookup"), lookup=ch("metric_total"), metric=ch(metric))
    )


def _advice_ctx(data: FakeData) -> advisor.Ctx:
    return advisor.Ctx(
        data=data,
        engine=FakeCardEngine(per_kind={}),
        jev=FakeJev(lambda s, q: full()),
        labels=L,
        as_of=YDAY,
        budget=advisor.Budget(cap=1.0),
    )


def _all_text(sink: Any) -> str:
    return str([e for e in sink.events if e["type"] not in ("kept", "done")])


async def test_ads_profit_question_answers_ads_for_both_periods_never_shop_profit() -> None:
    cur_end, prev_end = DATA_END, date(2026, 11, 7)
    data = AdsData(
        _shop(),
        entity={
            "ads_period": {
                cur_end: _period(100_000.0, 500_000.0, -12_500.0),  # ROAS 5.00, still a loss
                prev_end: _period(80_000.0, 480_000.0, 4_000.0),
            }
        },
    )
    sink, llm = await _ask(data, "Quảng cáo 7 ngày qua lãi hay lỗ?", [_status()], _lookup("profit"))
    (answer,) = sink.of("data_answer")
    assert answer["window_vi"] == "22/11–28/11 so với 01/11–07/11"
    assert [(r["label_vi"], r["value_vi"], r["detail_vi"]) for r in answer["rows"]] == [
        ("Chi phí quảng cáo", "100,000 đ", "Kỳ trước 80,000 đ"),
        ("GMV từ quảng cáo", "500,000 đ", "Kỳ trước 480,000 đ"),
        ("ROAS", "5.00", "Kỳ trước 6.00"),
        ("Lợi nhuận sau quảng cáo", "−12,500 đ", "Kỳ trước 4,000 đ"),
    ]
    assert sink.of("lead")[0]["text_vi"].startswith("Quảng cáo lỗ 12,500 đ.")
    (frame,) = sink.of("frame")
    assert frame["frame"] == "ads_total"
    assert frame["blocks"][0]["columns"] == ["", "Kỳ này", "Kỳ trước", "Thay đổi"]
    assert [r[0] for r in frame["blocks"][0]["rows"]] == [r["label_vi"] for r in answer["rows"]]
    said = _all_text(sink).casefold()
    assert "hoà vốn" not in said and "hòa vốn" not in said
    assert not any(c.startswith("overview") for c in data.calls)
    assert not sink.of("text_delta") and not llm.stream_calls  # code's words only


@pytest.mark.parametrize(
    "profit, lead",
    [
        (7_000.0, "Quảng cáo lãi 7,000 đ."),
        (None, "Lợi nhuận sau quảng cáo: —."),
        (0.2, "Lợi nhuận sau quảng cáo: 0 đ."),
    ],
)
async def test_the_ads_verdict_comes_from_the_profit_sign_only(
    profit: float | None, lead: str
) -> None:
    data = AdsData(
        _shop(), entity={"ads_period": {DATA_END: _period(100_000.0, 500_000.0, profit)}}
    )
    sink, _ = await _ask(data, "Quảng cáo 7 ngày qua lãi hay lỗ?", [_status()], _lookup("profit"))
    assert sink.of("lead")[0]["text_vi"].startswith(lead)  # then the data day and notes
    rows = sink.of("data_answer")[0]["rows"]
    assert rows[0]["detail_vi"] == "Kỳ trước —"  # no figure for the period before: never 0


@pytest.fixture(scope="module")
def seeded(tmp_path_factory: pytest.TempPathFactory) -> tuple[Path, Any]:
    path = tmp_path_factory.mktemp("ads-period") / "shop.sqlite"
    return path, build_sqlite(path)


async def test_the_ads_period_reads_the_screens_own_figures(
    seeded: tuple[Path, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    path, shop_id = seeded
    async with sqlite_factory(path) as factory:
        data = SqliteServiceData(factory, shop_id)
        got = await data.ads_period(CUR_START, CUR_END)
        screen = await data.overview(CUR_START, CUR_END)
        camps = await data.campaign_rows(CUR_START, CUR_END)
        # the seeded shop knows too few costs: the screens withhold its profit, so does Chat
        assert screen["shop_profit"]["profit"] is None
        assert got is not None and got["profit_after_ads"] is None
        monkeypatch.setattr(shop_profit, "MIN_KNOWN_GMV_SHARE_PCT", Decimal(0))
        known = await data.ads_period(CUR_START, CUR_END)
        async with factory() as session:
            split = await channel_split(
                session, shop_id, period="custom", start=CUR_START, end=CUR_END
            )
    assert got["complete"] and got["spend"] == screen["ads"]["spend"] > 0
    assert got["gmv"] == screen["ads"]["gmv_placed"]
    assert round(got["roas"], 2) == screen["ads"]["roas"]
    # the ads' profit is the registry's channel_profit_ads: contribution of the ads' confirmed
    # share of the shop's GMV, less the spend
    assert known is not None
    # one basis: Chat, the screen's Quảng cáo row and the workbook's Quảng cáo row agree exactly
    # (the screens round to 2 decimals), and the workbook reads the same figure
    ads_row = split["profit_split"]["rows"]["ads"]
    assert ads_row["profit"] is not None
    assert round(known["profit_after_ads"], 2) == ads_row["profit"]
    assert round(known["profit_after_ads"] + known["spend"], 2) > 0
    exported = _export_figures(split).channels["ads"].profit
    assert exported is not None and round(known["profit_after_ads"], 2) == round(exported, 2)
    # the whole ads spend is on that row: nothing of it sits in an "unassigned" row
    assert split["profit_split"]["unattributed"]["cost_ads"] == 0
    assert ads_row["cost_ads"] == got["spend"]
    spent = sum(float(c["spend"]) for c in camps) + sum(x["spend"] for x in got["lines"])
    assert spent <= got["spend"] + 1


async def test_the_export_ads_row_profit_is_chats_ads_components_profit(
    seeded: tuple[Path, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    from juli_backend.services.analytics_agent.data_service import _ads_components
    from juli_backend.services.analytics_agent.registry_reads import channel_profit_ads
    from juli_backend.services.shopee_analytics import loaders, service

    path, shop_id = seeded
    monkeypatch.setattr(shop_profit, "MIN_KNOWN_GMV_SHARE_PCT", Decimal(0))
    async with sqlite_factory(path) as factory, factory() as session:
        split = await channel_split(session, shop_id, period="custom", start=CUR_START, end=CUR_END)
        window = await service.resolve(
            session, shop_id, period="custom", start=CUR_START, end=CUR_END
        )
        assert window is not None
        ctx = await loaders.load_context(session, shop_id)
        view = await service.load_view(session, shop_id, ctx, window, funnel=True)
    chat = channel_profit_ads(
        {**_ads_components(view, split), "ads_spend": view.profit.total_ad_spend}
    )
    exported = _export_figures(split).channels["ads"].profit
    assert chat is not None and exported is not None
    assert (
        round(float(chat), 2)
        == round(exported, 2)
        == split["profit_split"]["rows"]["ads"]["profit"]
    )


@pytest.mark.parametrize(
    ("ads_gmv", "aff_gmv", "gmv", "kept"),
    [
        ("keep", None, "keep", True),
        ("keep", 0, "keep", False),
        (None, "keep", "keep", True),
        ("keep", "keep", Decimal(0), True),
    ],
    ids=["affiliate_gmv_none", "affiliate_gmv_zero", "ads_gmv_none", "zero_gmv"],
)
async def test_a_channel_the_registry_cannot_give_never_blanks_the_others(
    seeded: tuple[Path, Any],
    monkeypatch: pytest.MonkeyPatch,
    ads_gmv: Any,
    aff_gmv: Any,
    gmv: Any,
    kept: bool,
) -> None:
    from juli_backend.services.shopee_analytics import loaders, service
    from juli_backend.services.shopee_analytics.channel_split import (
        _on_registry_basis,
        profit_split,
    )

    path, shop_id = seeded
    monkeypatch.setattr(shop_profit, "MIN_KNOWN_GMV_SHARE_PCT", Decimal(0))
    async with sqlite_factory(path) as factory, factory() as session:
        shown = await channel_split(session, shop_id, period="custom", start=CUR_START, end=CUR_END)
        window = await service.resolve(
            session, shop_id, period="custom", start=CUR_START, end=CUR_END
        )
        assert window is not None
        ctx = await loaders.load_context(session, shop_id)
        view = await service.load_view(session, shop_id, ctx, window, funnel=True)
    split = profit_split(view)
    for ch_, val in (("ads", ads_gmv), ("affiliate", aff_gmv)):
        if val != "keep":
            split["rows"][ch_]["gmv"] = val
    total = dict(split["total"])
    before = {k: dict(v) for k, v in split["rows"].items()}
    kpi_gmv = Decimal(str(shown["kpis"]["gmv"])) if gmv == "keep" else gmv
    _on_registry_basis(view, split, kpi_gmv)
    assert split["total"] == total
    for ch_, row in split["rows"].items():
        for col, val in row.items():
            if before[ch_][col] is not None:
                assert val is not None, (ch_, col)
    # a channel the registry cannot give (or zero GMV): the whole split stays exactly as it was;
    # a zero TTLK GMV is a figure the registry does give (0 of that channel), so the rows move
    assert (split["rows"] == before) is kept


async def test_the_questions_own_words_never_name_a_product() -> None:
    listing = [{"item_id": "p9", "name": "Dây rút qua lại đa năng"}]
    data = AdsData(
        _shop(),
        catalog=listing,
        entity={"ads_period": {DATA_END: _period(100_000.0, 500_000.0, 7_000.0)}},
    )
    sink, _ = await _ask(data, "Quảng cáo 7 ngày qua lãi hay lỗ?", [_status()], _lookup("profit"))
    assert sink.of("lead")[0]["text_vi"].startswith("Quảng cáo lãi 7,000 đ.")
    named = _status(raw_text="Quảng cáo dây rút 7 ngày qua lãi hay lỗ?")
    assert await routing.product_in_text(data, named) == "dây rút"


# ------------------------------------------------------------------ F8: which product lost orders


def _products(orders: dict[str, tuple[int, int]], gmv: dict[str, tuple[int, int]]) -> list[Any]:
    """(before, now) per product, on one day of each side of "7 ngày qua"."""
    out = []
    for item in orders:
        # the "before" figure sits in the window before of both "7 ngày qua" (01-07/11) and
        # "tuần trước" (16-21/11)
        for i, day in (
            (0, date(2026, 11, 3)),
            (0, date(2026, 11, 18)),
            (1, date(2026, 11, 26)),
        ):
            out.append(
                {"day": day, "item_id": item, "orders": orders[item][i], "gmv": gmv[item][i]}
            )
    return out


DROPS = _products(
    {"p1": (10, 10), "p2": (5, 2), "p3": (4, 3), "p4": (1, 6)},
    {"p1": (900_000, 100_000), "p2": (50_000, 40_000), "p3": (60_000, 10_000), "p4": (1, 2)},
)
NAMES = {"p1": "Món một", "p2": "Món hai", "p3": "Món ba", "p4": "Món bốn"}


async def _decliners(products: list[Any], metric: str = "orders") -> dict[str, Any]:
    data = FakeData(_shop(), products=products, names=NAMES)
    return await lookup.run_lookup(data, L, "top_decliners", metric, "last_7d_vs_prev_7d", YDAY)


async def test_an_orders_question_ranks_products_by_the_orders_they_lost() -> None:
    got = await _decliners(DROPS)
    assert got["title_vi"] == "Sản phẩm giảm đơn nhiều nhất"
    assert [(r["item_id"], r["value_vi"], r["detail_vi"]) for r in got["rows"]] == [
        ("p2", "▼ 3 đơn", "5 → 2 đơn"),
        ("p3", "▼ 1 đơn", "4 → 3 đơn"),
    ]
    assert got["window_vi"] == "22/11–28/11 so với 01/11–07/11"


async def test_no_product_lost_orders_is_said_not_replaced_by_a_gmv_drop() -> None:
    got = await _decliners(_products({"p1": (10, 10)}, {"p1": (900_000, 100_000)}))
    assert got["rows"] == []
    assert got["lead_vi"] == "Không sản phẩm nào giảm đơn."


async def test_without_a_period_before_nothing_is_claimed_about_lost_orders() -> None:
    data = FakeData(_shop()[-7:], products=DROPS, names=NAMES)  # no day before this week
    got = await lookup.run_lookup(data, L, "top_decliners", "orders", "last_7d_vs_prev_7d", YDAY)
    assert (got["rows"], got["lead_vi"]) == ([], "Kỳ trước chưa đủ dữ liệu.")


async def test_a_gmv_question_still_ranks_by_gmv() -> None:
    got = await _decliners(DROPS, "gmv")
    assert got["title_vi"] == "Sản phẩm giảm mạnh nhất (GMV)"
    assert got["rows"][0]["item_id"] == "p1"


@pytest.mark.parametrize(
    "text",
    [
        "Sản phẩm nào giảm đơn nhiều nhất tuần trước, vì sao?",
        "san pham nao mat nhieu don nhat tuan truoc",
        "Sản phẩm nào bị giảm số đơn mạnh nhất tuần trước?",
    ],
)
def test_the_sellers_words_make_the_ranking_an_orders_ranking(text: str) -> None:
    it = intent(
        question_type="why_changed", metric_phrase="biggest decline", ranking="decline",
        time_phrase="last week", raw_text=text,
    )  # fmt: skip
    dec = routing.decide(it, ans(mode=ch("lookup"), lookup=ch("top_decliners")))
    assert (dec["lookup"], dec["metric"]) == ("top_decliners", "orders")


def _why_intent() -> dict[str, Any]:
    return intent(
        question_type="why_changed", metric_phrase="orders decline", metric_key="orders",
        ranking="decline", asks_why=True, time_phrase="last week",
    )  # fmt: skip


async def test_ranking_and_its_why_show_one_date_range_over_the_same_days() -> None:
    data = FakeData(_shop(), products=DROPS, names=NAMES)
    sink, _ = await _ask(
        data, "Sản phẩm nào giảm đơn nhiều nhất tuần trước, vì sao?", [_why_intent()],
        _lookup("orders"),
    )  # fmt: skip
    windows_shown = {e["window_vi"] for e in sink.events if e.get("window_vi")}
    assert windows_shown == {"23/11–28/11 so với 16/11–21/11"}
    path = sink.of("path")[0]["steps"][0]
    assert path["label_vi"] == L.metric("orders")  # the why is about orders, not GMV


async def test_no_why_chain_when_no_product_lost_orders() -> None:
    steady = _products({"p1": (3, 3)}, {"p1": (900_000, 100_000)})
    data = FakeData(_shop(), products=steady, names=NAMES)
    sink, llm = await _ask(
        data, "Sản phẩm nào giảm đơn nhiều nhất tuần trước, vì sao?", [_why_intent()],
        _lookup("orders"),
    )  # fmt: skip
    assert sink.of("lead")[0]["text_vi"].startswith("Không sản phẩm nào giảm đơn.")
    assert not sink.of("path") and not sink.of("card") and not llm.stream_calls


# ------------------------------------------------------------------ F9: the days compared


@pytest.mark.parametrize(
    "preset", ["last_full_week_vs_week_before", "last_7d_vs_prev_7d", "last_30d_vs_prev_30d"]
)
async def test_the_chain_compares_the_same_days_as_the_data_answer(preset: str) -> None:
    data = FakeData(_shop())
    chain = await chains.run_chain(data, "orders_change", "orders", preset, YDAY)
    w = windows.build_windows(preset, windows.anchor_for(preset, YDAY, DATA_END), sale_aware=True)
    assert chain.windows.label() == windows.clip_to_freshness(w, DATA_END).label()
    assert chain.windows.cur[1] == DATA_END and chain.windows.prev
    cur, prev = chain.windows.cur, chain.windows.prev
    assert (cur[1] - cur[0]) == (prev[1] - prev[0])


def test_a_clipped_month_compares_the_same_number_of_days() -> None:
    # March against February: 31 days asked, data to 30/03 -> never 28 days beside 27
    w = windows.build_windows("mtd_vs_same_days_last_month", date(2026, 3, 31))
    w = windows.clip_to_freshness(w, date(2026, 3, 20))
    assert w.label() == "01/03–20/03 so với 01/02–20/02"
    w = windows.build_windows("mtd_vs_same_days_last_month", date(2026, 3, 31))
    w = windows.clip_to_freshness(w, date(2026, 3, 30))
    assert w.cur == (date(2026, 3, 1), date(2026, 3, 30))
    assert w.prev == (date(2026, 2, 1), date(2026, 2, 28))  # all of February


def test_a_clipped_yesterday_compares_with_the_same_weekday_as_the_day_shown() -> None:
    w = windows.build_windows("yesterday_vs_same_weekday", YDAY)
    w = windows.clip_to_freshness(w, DATA_END)
    assert w.cur == (DATA_END, DATA_END)
    assert w.same_weekday == [DATA_END - timedelta(days=7 * k) for k in range(1, 5)]


async def test_advice_without_an_action_still_shows_the_days_compared() -> None:
    ctx = _advice_ctx(FakeEntityData(_shop()))
    await ctx.window("last_full_week_vs_week_before")
    advice = await advisor.render(ctx, {"lead": "Chưa cần làm gì.", "actions": []}, _facts())
    meta = advice.events[0]
    assert meta["type"] == "meta"
    assert meta["window_vi"] == "23/11–28/11 so với 16/11–21/11"
    assert meta["fresh_vi"] == "Số liệu đến hết 28/11"


def _facts() -> Any:
    from juli_backend.services.analytics_agent import summary

    return summary.given_facts({"answers": []})


@pytest.mark.parametrize(
    "text, kept",
    [
        (
            "Có hai sản phẩm thay đổi đáng chú ý:\n- Món một thêm 99 đơn.\n- Món hai mất 98 đơn."
            "\nShop vẫn bán đều.",
            "Shop vẫn bán đều.",
        ),
        (
            "Phần lớn thay đổi đến từ số đơn:\nĐơn tăng thêm 99.\nShop vẫn bán đều.",
            "Shop vẫn bán đều.",
        ),
        ("Shop vẫn bán đều.\nHai sản phẩm đáng chú ý:", "Shop vẫn bán đều."),
        (
            "Hai sản phẩm đáng chú ý:\n- Món một thêm 99 đơn.\n- Món hai vẫn bán đều.",
            "Hai sản phẩm đáng chú ý:\n- Món hai vẫn bán đều.",
        ),
        (
            "Hai sản phẩm đáng chú ý:\n1. Món một thêm 99 đơn.\n2. Món hai thêm 98 đơn.",
            "",
        ),
    ],
)
def test_a_lead_in_goes_with_the_content_it_introduces(text: str, kept: str) -> None:
    rules = SlotRules()
    rules.metrics = {"orders"}
    assert writer.prune(text, rules)[0] == kept


def test_the_advisor_leaves_no_lead_in_without_its_content() -> None:
    from juli_backend.services.analytics_agent import facts

    out, _ = advisor.guard_text("Shop vẫn bán đều. Điểm đáng chú ý:", facts.Facts(), {}, [])
    assert out == "Shop vẫn bán đều."
    out, _ = advisor.guard_text(
        "Điểm đáng chú ý nhất như sau:. GMV là 999,999 đ.", facts.Facts(), {}, []
    )
    assert "999,999" not in out


# ------------------------------------------------------------------ F10: campaigns + Shop+


def _camps() -> list[dict[str, Any]]:
    def camp(name: str, spend: int) -> dict[str, Any]:
        return {
            "key": name, "name": name, "spend": spend, "gmv": spend * 4, "roas": 4.0,
            "break_even": 3.0, "profit_after_ads": spend, "running": True,
        }  # fmt: skip

    return [camp("QC/01", 800_000), camp("QC/02", 400_000)]


def _lines_period(total: float | None, *lines: tuple[str, float | None]) -> dict[str, Any]:
    out = _period(total, None if total is None else total * 4, None)
    out["lines"] = [{"key": k, "spend": v} for k, v in lines]
    return out


async def _campaign_answer(period: dict[str, Any]) -> tuple[Any, Any]:
    data = AdsData(_shop(), entity={"campaigns": _camps(), "ads_period": {DATA_END: period}})
    it = intent(question_type="status", metric_phrase="losing campaigns", time_phrase="last 7 days")
    sink, _ = await _ask(data, "Chiến dịch quảng cáo nào đang lỗ?", [it], _lookup("profit"))
    return sink, next(b for b in sink.of("frame")[0]["blocks"] if b["name"] == "ads_detail")


def _spend_column(block: dict[str, Any]) -> dict[str, str]:
    at = block["columns"].index("Chi phí")
    return {r[0]: r[at] for r in block["rows"]}


async def test_a_campaign_answer_includes_shop_plus_and_adds_up_to_the_ads_cost() -> None:
    period = _lines_period(1_240_000, ("ads_shop", 33_000), ("ads_livestream", 7_000))
    sink, detail = await _campaign_answer(period)
    assert _spend_column(detail) == {
        "QC/01": "800,000 đ",
        "QC/02": "400,000 đ",
        "Dịch vụ hiển thị Shop+": "33,000 đ",
        "Livestream": "7,000 đ",
        "Tổng chi phí quảng cáo": "1,240,000 đ",
    }
    assert "Dịch vụ hiển thị Shop+ chi 33,000 đ." in sink.of("text_replace")[-1]["text"]
    labels = [r["label_vi"] for r in sink.of("data_answer")[0]["rows"]]
    assert "Dịch vụ hiển thị Shop+" in labels


async def test_spend_no_campaign_or_line_explains_is_listed_as_other() -> None:
    _, detail = await _campaign_answer(_lines_period(1_250_000, ("ads_shop", 33_000)))
    got = _spend_column(detail)
    assert got["Khác"] == "17,000 đ" and got["Tổng chi phí quảng cáo"] == "1,250,000 đ"


async def test_an_incomplete_ads_period_shows_no_shop_plus_figure_nor_total() -> None:
    sink, detail = await _campaign_answer(_lines_period(None, ("ads_shop", None)))
    got = _spend_column(detail)
    assert got["Dịch vụ hiển thị Shop+"] == "—" and got["Tổng chi phí quảng cáo"] == "—"
    assert "Khác" not in got
    assert "Shop+ chi" not in str(sink.of("text_replace"))


async def test_the_advisors_campaign_tool_hands_the_same_lines_to_the_frame() -> None:
    period = _lines_period(1_233_000, ("ads_shop", 33_000))
    data = AdsData(_shop(), entity={"campaigns": _camps(), "ads_period": {DATA_END: period}})
    ctx = _advice_ctx(data)
    res = await advisor.run_tool(ctx, "campaigns", {})
    figures = res[contract.FIGURES_KEY]
    assert figures["lines"] == [{"label_vi": "Dịch vụ hiển thị Shop+", "spend": 33_000.0}]
    assert figures["total_spend"] == 1_233_000.0
    assert step4.without_figures(res).get(contract.FIGURES_KEY) is None


# ------------------------------------------------------------------ F11: voucher dates


def _va(runs: list[dict[str, Any]]) -> dict[str, str]:
    event = {
        "type": "data_answer",
        "figures": {
            "frame": "voucher_analysis",
            "window": {"start": "2026-11-01", "end": "2026-11-29"},
            "runs": runs,
        },
    }
    block = blocks.va_main(blocks.View(contract.Step4(events=[event])))
    assert block is not None
    at = block.columns.index("Ngày")
    return {r[0]: r[at] for r in block.rows}


def _run(name: str, start: str, end: str, uses: int) -> dict[str, Any]:
    return {"name": name, "start": start, "end": end, "uses": uses}


def test_a_row_of_several_vouchers_shows_no_date_range() -> None:
    runs = [
        _run("Mã A", "2026-11-27", "2026-11-29", 6),
        _run("Mã B", "2026-11-10", "2026-11-11", 5),
        _run("Mã B", "2026-11-20", "2026-11-21", 1),
        _run("Mã C", "2026-11-01", "2026-11-02", 4),
        _run("Mã D", "2026-05-03", "2026-11-06", 2),
        _run("Mã E", "2026-05-13", "2027-05-13", 0),
    ]
    got = _va(runs)
    assert got["Mã A"] == "27/11–29/11"  # one voucher keeps its dates
    last_year = _run("Mã cũ", "2025-12-20", "2025-12-31", 3)
    assert _va([last_year])["Mã cũ"] == "20/12/2025–31/12/2025"  # and a year not the window's
    assert got["Mã B"] == "—"
    assert got["Các mã còn lại (2)"] == "—"
    assert "2027" not in str(got)


async def test_the_ads_profit_share_is_the_stored_capped_cell_on_chat_table_and_export(
    seeded: tuple[Path, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    """v10 §6.7 rule 2, G-ONE-CALC: the Quảng cáo row carries the stored capped cell
    (``capped_gmv``, additive: ``gmv`` stays the platform figure) and the ads' profit is taken on
    it, ONE value on Chat, the Theo kênh table and the export. The sample-shop world has an
    overlap, so the capped cell is below the platform figure."""
    from juli_backend.services.analytics_agent.data_service import _ads_components
    from juli_backend.services.analytics_agent.registry_reads import channel_profit_ads
    from juli_backend.services.shopee_analytics import loaders, service
    from juli_backend.services.shopee_analytics.channel_split import load_channel_window

    path, shop_id = seeded
    monkeypatch.setattr(shop_profit, "MIN_KNOWN_GMV_SHARE_PCT", Decimal(0))
    async with sqlite_factory(path) as factory, factory() as session:
        split = await channel_split(session, shop_id, period="custom", start=CUR_START, end=CUR_END)
        stored = await load_channel_window(session, shop_id, CUR_START, CUR_END)
        window = await service.resolve(
            session, shop_id, period="custom", start=CUR_START, end=CUR_END
        )
        assert window is not None and stored is not None
        ctx = await loaders.load_context(session, shop_id)
        view = await service.load_view(session, shop_id, ctx, window, funnel=True)
    funnel = {r["key"]: r for r in split["rows"]}
    table = split["profit_split"]["rows"]["ads"]
    assert Decimal(str(funnel["ads"]["capped_gmv"])) == stored.gmv["ads"]
    assert Decimal(str(table["capped_gmv"])) == stored.gmv["ads"] == Decimal(920_000)
    assert table["gmv"] == funnel["ads"]["gmv"] == 1_050_000  # the platform figure, unchanged
    chat = channel_profit_ads(
        {**_ads_components(view, split), "ads_spend": view.profit.total_ad_spend}
    )
    exported = _export_figures(split).channels["ads"].profit
    assert chat is not None and exported is not None
    assert round(float(chat), 2) == round(exported, 2) == table["profit"] == 23_804.26
