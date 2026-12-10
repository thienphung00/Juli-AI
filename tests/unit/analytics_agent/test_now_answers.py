"""B2: Chat reads the stock and the market price (code routes, no card, no model for numbers)."""

from __future__ import annotations

import uuid
from datetime import date, datetime, timedelta
from typing import Any

from juli_backend.services.analytics_agent import AskRequest, routing, run, shopee_labels
from juli_backend.services.analytics_agent import now_answers as na
from juli_backend.services.stock_alert import restock
from tests.unit.analytics_agent.fakes import (
    AS_OF,
    FakeCardEngine,
    FakeData,
    FakeJev,
    FakeLLM,
    ListSink,
    funnel_data,
)
from tests.unit.analytics_agent.test_routing import intent

SHOP = uuid.uuid4()
TODAY = AS_OF + timedelta(days=1)


def _sku(item: str, model: str, name: str, stock: int | None, per_day: float | None, need: Any):
    runs = None if stock is None or not per_day else TODAY + timedelta(days=int(stock / per_day))
    return restock.SkuNeed(
        item, model, name, f"Mẫu {model}", f"SKU-{model}", stock, per_day, 0.0, runs, need
    )


def _products() -> list[dict[str, Any]]:
    needs = [
        _sku("p1", "m1", "Hộp bút A", 10, 5.0, 60),
        _sku("p1", "m2", "Hộp bút A", 100, 2.0, 0),
        _sku("p2", "m3", "Sổ tay B", 4, 4.0, 90),
        _sku("p3", "m4", "Kẹp giấy C", 900, 1.0, 0),
        _sku("p4", "m5", "Bút chì D", None, None, None),
    ]
    out = restock.to_json(restock.group_products(needs, {}))["products"]
    for p in out:
        for x in (p, *p["skus"]):
            end = x["runs_out_on"]
            x["days_left"] = None if end is None else (date.fromisoformat(end) - TODAY).days
    return out


def _market(**over: Any) -> dict[str, Any]:
    base = {
        "item_id": "p1",
        "name": "Hộp bút A",
        "available": True,
        "reason": None,
        "reason_text": None,
        "keyword": "hop but",
        "collected_on": "2026-10-05",
        "age_days": 2,
        "stale": False,
        "stale_after_days": 7,
        "unit": {"key": "hop", "label": "hộp", "per_label": "giá / hộp"},
        "own": {"price_per_unit": 45000.0, "selling_price": 45000.0},
        "market": {
            "n_similar": 12,
            "median": 50000.0,
            "average": 52000.0,
            "own_vs_median_pct": -10.0,
            "own_vs_average_pct": -13.5,
        },
        "marker": None,
        "note": None,
    }
    return base | over


def _it(text: str, product: str | None = None, **kw: Any) -> dict[str, Any]:
    return intent(
        question_type="status", metric_phrase=text, product_phrase=product, time_phrase=None, **kw
    )


# ------------------------------------------------------------------ A1 routing


def test_stock_questions_route_to_stock() -> None:
    for q in ("sản phẩm nào sắp hết hàng", "cần nhập thêm gì", "còn bán được mấy ngày"):
        assert routing.now_route(_it(q)) == "stock", q


def test_stock_past_trend_stays_unrouted() -> None:
    assert routing.now_route(_it("hết hàng tháng trước theo từng ngày")) is None


def test_market_question_needs_a_price_vs_market_phrase() -> None:
    assert routing.now_route(_it("giá của tôi so với thị trường", "hộp bút")) == "market_price"
    assert routing.now_route(_it("doanh thu", "hộp bút")) is None
    assert routing.now_route(_it("từ khoá nào bán tốt thị trường")) is None  # keyword: out


# ------------------------------------------------------------------ A3 stock answer


async def test_shop_stock_lists_soonest_first_with_screen_values() -> None:
    data = FakeData([], needs=_products())
    (ans,) = await na.stock_answer(data, None, AS_OF)
    names = [r["label_vi"] for r in ans["rows"]]
    assert names == ["Sổ tay B", "Hộp bút A"]  # p3 not due, p4 unknown
    assert ans["rows"][0]["value_vi"] == "Cần nhập thêm 90"
    assert "Bán / ngày 4" in ans["rows"][0]["detail_vi"]
    assert ans["fresh_vi"].startswith("Số liệu đến hết")
    assert ans["figures"]["frame"] == "stock"


async def test_product_stock_has_sku_rows_and_dash_for_unknown() -> None:
    data = FakeData([], needs=_products())
    (ans,) = await na.stock_answer(data, "p1", AS_OF)
    assert [r["label_vi"] for r in ans["rows"]] == ["Hộp bút A", "Mẫu m1", "Mẫu m2"]
    assert ans["rows"][0]["value_vi"] == f"Cần nhập thêm {60}"
    (unk,) = await na.stock_answer(data, "p4", AS_OF)
    row = unk["rows"][0]
    assert "—" in row["value_vi"] and "—" in row["detail_vi"] and "0" not in row["value_vi"]


async def test_stock_values_equal_to_json_reader() -> None:
    prods = _products()
    (ans,) = await na.stock_answer(FakeData([], needs=prods), "p2", AS_OF)
    fig = ans["figures"]["products"][0]
    src = next(p for p in prods if p["product_id"] == "p2")
    assert (fig["stock"], fig["per_day"], fig["runs_out_on"], fig["need"]) == (
        src["stock"],
        src["per_day"],
        src["runs_out_on"],
        src["need"],
    )


async def test_no_stock_reader_data_is_one_line_no_number() -> None:
    (ev,) = await na.stock_answer(FakeData([]), None, AS_OF)
    assert ev["type"] == "label" and ev["text_vi"] == na.NO_STOCK_VI


# ------------------------------------------------------------------ A4 market answer


async def test_market_answer_shows_the_seller_view_numbers() -> None:
    (ans,) = await na.market_answer(FakeData([], market={"p1": _market()}), "p1", None, AS_OF)
    blob = str(ans)
    assert "50,000" in blob and "52,000" in blob and "12" in blob and "hop but" in blob
    assert "05/10" in blob and "cũ" not in blob and "45,000" in blob and "thấp hơn" in blob
    assert ans["figures"]["frame"] == "market_price"


async def test_market_stale_shows_cu_and_date() -> None:
    d = FakeData([], market={"p1": _market(stale=True)})
    (ans,) = await na.market_answer(d, "p1", None, AS_OF)
    assert "cũ" in ans["lead_vi"] and "05/10" in ans["lead_vi"] and "50,000" in ans["lead_vi"]


async def test_market_unavailable_is_the_reason_line_only() -> None:
    m = _market(available=False, reason="no_listings", reason_text="Chưa có sản phẩm giống.")
    m["market"] = None
    (ev,) = await na.market_answer(FakeData([], market={"p1": m}), "p1", None, AS_OF)
    assert ev["type"] == "label" and ev["text_vi"] == "Chưa có sản phẩm giống."


async def test_market_closed_renders_its_reason_text_and_missing_the_neutral_line() -> None:
    m = _market(
        available=False, reason="market_closed", reason_text="Không đọc được dữ liệu thị trường."
    )
    m["market"] = None
    (a,) = await na.market_answer(FakeData([], market={"p1": m}), "p1", None, AS_OF)
    (b,) = await na.market_answer(FakeData([]), "p1", None, AS_OF)
    assert a["text_vi"] == "Không đọc được dữ liệu thị trường."
    assert b["text_vi"] == na.NO_MARKET_VI


# ------------------------------------------------------------------ A5 engine, end to end


async def _ask(text_intent: dict[str, Any], data: FakeData, platform: str = "shopee"):
    llm = FakeLLM({"restated_vi": text_intent["metric_phrase"], "intents": [text_intent]})
    jev = FakeJev(lambda s, q: {})
    sink = ListSink()
    res = await run(
        AskRequest(shop_id=SHOP, platform=platform, as_of=AS_OF, text="q"),
        llm=llm,
        jev=jev,
        sink=sink,
        labels=shopee_labels(),
        data=data,
        card_engine=FakeCardEngine(),
    )
    return sink, res, jev


def _data(**kw: Any) -> FakeData:
    shop, srcs = funnel_data()
    return FakeData(shop, srcs, names={"p1": "Hộp bút A"}, **kw)


async def test_engine_stock_shop_is_data_answer_without_card_or_jev() -> None:
    sink, res, jev = await _ask(_it("sản phẩm nào sắp hết hàng"), _data(needs=_products()))
    assert res.stop_reasons == ["data_answer"] and not sink.of("card") and not jev.calls
    assert sink.of("data_answer")[0]["rows"][0]["label_vi"] == "Sổ tay B"


async def test_engine_stock_without_reader_data_is_data_missing() -> None:
    sink, res, _ = await _ask(_it("cần nhập thêm gì"), _data())
    assert res.stop_reasons == ["data_missing"] and not sink.of("data_answer")


async def test_engine_market_tiktok_is_one_line() -> None:
    sink, res, _ = await _ask(
        _it("giá của tôi so với thị trường", "hộp bút"), _data(), platform="tiktok"
    )
    assert res.stop_reasons == ["data_missing"] and not sink.of("data_answer")
    assert not sink.of("card")


async def test_engine_market_named_product() -> None:
    data = _data(market={"p1": _market()}, needs=_products())
    data.catalog = [{"item_id": "p1", "name": "Hộp bút A"}]
    sink, res, _ = await _ask(_it("giá của tôi so với thị trường", "hộp bút"), data)
    assert not sink.of("card")
    assert res.stop_reasons == ["data_answer"]
    assert "market_price:p1" in data.calls
    assert sink.of("kept")  # the figures ride the answer for follow-ups


async def test_engine_market_unavailable_is_one_label_line() -> None:
    m = _market(available=False, reason="no_listings", reason_text="Chưa có sản phẩm giống.")
    m["market"] = None
    data = _data(market={"p1": m})
    data.catalog = [{"item_id": "p1", "name": "Hộp bút A"}]
    sink, res, _ = await _ask(_it("giá của tôi so với thị trường", "hộp bút"), data)
    assert res.stop_reasons == ["data_missing"] and not sink.of("data_answer")
    assert "Chưa có sản phẩm giống." in str(sink.events)


# ------------------------------------------------------------------ A2 ServiceData


class _Sess:
    async def rollback(self) -> None:
        return None


def _factory():
    from contextlib import asynccontextmanager

    @asynccontextmanager
    async def f():
        yield _Sess()

    return f


async def test_service_stock_needs_is_restock_to_json_with_days_left(monkeypatch: Any) -> None:
    from juli_backend.services.analytics_agent.data_service import ServiceData

    needs = [_sku("p1", "m1", "Hộp bút A", 10, 5.0, 60)]

    async def fake(session: Any, shop: Any, now: Any) -> Any:
        return needs, {}

    monkeypatch.setattr(restock, "shop_needs", fake)
    now = datetime.combine(TODAY, datetime.min.time()) + timedelta(hours=5)  # local day = TODAY
    got = await ServiceData(_factory(), SHOP, now=lambda: now).stock_needs()
    want = restock.to_json(restock.group_products(needs, {}))["products"]
    assert got[0]["need"] == want[0]["need"] == 60
    assert (
        got[0]["per_day"] == want[0]["per_day"] and got[0]["runs_out_on"] == want[0]["runs_out_on"]
    )
    assert got[0]["days_left"] == 2 and got[0]["skus"][0]["days_left"] == 2


async def test_service_tiktok_has_no_stock_and_no_market() -> None:
    from juli_backend.services.analytics_agent.data_service import ServiceData

    d = ServiceData(_factory(), SHOP, platform="tiktok")
    assert await d.stock_needs() == [] and await d.market_price("p1") is None


async def test_service_market_price_maps_seller_view_and_swallows_missing(monkeypatch: Any) -> None:
    from juli_backend.services.analytics_agent.data_service import ServiceData
    from juli_backend.services.shopee_builder import market_price as mp

    full = _market() | {"p25": 1, "listings": [{"title": "x"}]}
    seen: dict[str, Any] = {}

    async def fake(session: Any, shop: Any, item: str, **kw: Any) -> Any:
        seen.update(kw)
        if item == "gone":
            raise LookupError(item)
        return full

    monkeypatch.setattr(mp, "market_price", fake)
    monkeypatch.setattr(mp, "seller_view", lambda f: {"item_id": f["item_id"], "ok": True})
    d = ServiceData(_factory(), SHOP)
    assert await d.market_price("p1") == {"item_id": "p1", "ok": True}
    assert seen["closest"] is False and seen["now"].tzinfo is None
    assert await d.market_price("gone") is None
