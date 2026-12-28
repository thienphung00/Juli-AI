"""SCA-U2: two Chat lookups drawn by code. `own_vs_similar` is the market-price answer under its
spec name (one calculation, price only); `rising_keywords` lists the shop's stored Top Từ Khóa of
its latest read per category (no growth claim: the data has none)."""

from __future__ import annotations

import re
import uuid
from typing import Any

import pytest

from juli_backend.services.analytics_agent import AskRequest, routing, run, shopee_labels
from juli_backend.services.analytics_agent import lookup as lookup_mod
from juli_backend.services.analytics_agent import now_answers as na
from tests.unit.analytics_agent.fakes import (
    AS_OF,
    FakeCardEngine,
    FakeData,
    FakeJev,
    FakeLLM,
    ListSink,
    funnel_data,
)
from tests.unit.analytics_agent.test_now_answers import _it, _market

SHOP = uuid.uuid4()
GROWTH = re.compile(r"tăng|tang|rising|growth|grow|surge", re.I)


def _cat(cat_id: str, name: str, read_on: str, rows: list[tuple[str, int]]) -> dict[str, Any]:
    return {
        "l1_cat_id": cat_id,
        "l1_cat_name": name,
        "read_on": read_on,
        "keywords": [
            {"rank": i, "keyword": k, "search_cnt": n} for i, (k, n) in enumerate(rows, start=1)
        ],
    }


def _world() -> list[dict[str, Any]]:
    return [
        _cat("100", "Thời trang nữ", "2026-10-05", [("áo thun", 12000), ("váy xoè", 9100)]),
        _cat("200", "Đồ gia dụng", "2026-10-05", [("nồi chiên", 8000), ("hộp cơm", 4500)]),
        _cat("300", "Văn phòng phẩm", "2026-10-04", [("bút gel", 700)]),
    ]


def _data(**kw: Any) -> FakeData:
    shop, srcs = funnel_data()
    data = FakeData(shop, srcs, names={"p1": "Hộp bút A"}, **kw)
    data.catalog = [{"item_id": "p1", "name": "Hộp bút A"}]
    return data


async def _ask(intent: dict[str, Any], data: FakeData) -> tuple[ListSink, Any]:
    llm = FakeLLM({"restated_vi": str(intent["metric_phrase"]), "intents": [intent]})
    sink = ListSink()
    res = await run(
        AskRequest(shop_id=SHOP, platform="shopee", as_of=AS_OF, text="q"),
        llm=llm,
        jev=FakeJev(lambda s, q: {}),
        sink=sink,
        labels=shopee_labels(),
        data=data,
        card_engine=FakeCardEngine(),
    )
    return sink, res


def _text(events: list[dict[str, Any]]) -> str:
    parts: list[str] = []
    for ev in events:
        parts += [str(ev.get(k) or "") for k in ("title_vi", "window_vi", "lead_vi", "text_vi")]
        parts += [str(c) for c in ev.get("columns") or []]
        for r in ev.get("rows") or []:
            parts += [str(r.get(k) or "") for k in ("label_vi", "value_vi", "detail_vi")]
    return "\n".join(parts)


# ------------------------------------------------------------------ A1 own_vs_similar

SIMILAR_VI = (
    "giá của tôi so với sản phẩm tương tự",
    "so sánh giá của tôi với những sản phẩm giống",
    "giá bán của mình có cao hơn sản phẩm cùng loại không",
    "san pham tuong tu ban gia bao nhieu so voi gia cua toi",
)
SIMILAR_EN = ("how does my price compare with similar products",)


@pytest.mark.parametrize("phrase", SIMILAR_VI + SIMILAR_EN)
def test_own_vs_similar_phrasings_route_to_market_price(phrase: str) -> None:
    assert routing.now_route(_it(phrase, "hộp bút")) == "market_price", phrase


def test_the_spec_name_is_one_alias_of_market_price() -> None:
    assert routing.LOOKUP_ALIASES == {"own_vs_similar": "market_price"}
    assert routing.canonical_lookup("own_vs_similar") == "market_price"
    assert routing.canonical_lookup("stock") == "stock"
    assert "own_vs_similar" not in routing.NOW_LOOKUPS


async def test_own_vs_similar_answer_equals_the_market_price_answer() -> None:
    base = _data(market={"p1": _market()})
    same = _data(market={"p1": _market()})
    sink_a, res_a = await _ask(_it("giá của tôi so với thị trường", "hộp bút"), base)
    sink_b, res_b = await _ask(_it("giá của tôi so với sản phẩm tương tự", "hộp bút"), same)
    assert res_a.stop_reasons == res_b.stop_reasons == ["data_answer"]
    assert sink_a.of("data_answer") == sink_b.of("data_answer")
    assert sink_a.of("data_answer")[0]["figures"]["frame"] == "market_price"


async def test_own_vs_similar_shows_no_sold_figure_and_no_listing_rows() -> None:
    sink, _ = await _ask(
        _it("giá của tôi so với sản phẩm tương tự", "hộp bút"), _data(market={"p1": _market()})
    )
    text = _text(sink.of("data_answer")).lower()
    assert "đã bán" not in text and "sold" not in text
    assert set(sink.of("data_answer")[0]["figures"]) >= {"frame", "median", "average"}
    assert "listings" not in sink.of("data_answer")[0]["figures"]


# ------------------------------------------------------------------ routing of rising_keywords

KEYWORD_PHRASES = (
    "từ khoá nào được tìm kiếm nhiều nhất",
    "từ khóa tìm kiếm nhiều nhất ngành thời trang nữ",
    "tu khoa nao duoc tim kiem nhieu",
    "which keywords are searched most",
)


@pytest.mark.parametrize("phrase", KEYWORD_PHRASES)
def test_keyword_questions_route_to_rising_keywords(phrase: str) -> None:
    assert routing.now_route(_it(phrase)) == "rising_keywords", phrase
    assert "rising_keywords" in routing.NOW_LOOKUPS


def test_keyword_route_leaves_the_other_now_routes_alone() -> None:
    assert routing.now_route(_it("từ khoá nào bán tốt thị trường")) is None
    assert routing.now_route(_it("sản phẩm nào sắp hết hàng")) == "stock"
    assert routing.now_route(_it("giá của tôi so với thị trường", "hộp bút")) == "market_price"


# ------------------------------------------------------------------ A2 / A3 the answers


async def test_keywords_are_the_stored_rows_of_each_read_category_in_rank_order() -> None:
    events = await na.keywords_answer(_world(), "", AS_OF)
    assert [e["title_vi"] for e in events] == [
        f"{na.KEYWORDS_TITLE_VI} · Thời trang nữ",
        f"{na.KEYWORDS_TITLE_VI} · Đồ gia dụng",
        f"{na.KEYWORDS_TITLE_VI} · Văn phòng phẩm",
    ]
    first = events[0]
    assert [(r["label_vi"], r["value_vi"]) for r in first["rows"]] == [
        ("áo thun", "12,000"),
        ("váy xoè", "9,100"),
    ]
    assert first["columns"] == [na.KEYWORDS_COLUMN_VI] == ["Lượt tìm kiếm"]
    assert first["window_vi"] == "Đọc ngày 05/10"
    assert events[2]["window_vi"] == "Đọc ngày 04/10"
    assert na.KEYWORDS_TITLE_VI == "Từ khoá tìm kiếm nhiều nhất"
    assert first["fresh_vi"] == "Số liệu đến hết " + f"{AS_OF:%d/%m}"


async def test_a_named_category_shows_only_that_category() -> None:
    said = "từ khoá tìm kiếm nhiều nhất ngành đồ gia dụng"
    events = await na.keywords_answer(_world(), said, AS_OF)
    assert [e["title_vi"] for e in events] == [f"{na.KEYWORDS_TITLE_VI} · Đồ gia dụng"]
    assert [r["label_vi"] for r in events[0]["rows"]] == ["nồi chiên", "hộp cơm"]


async def test_no_category_named_shows_at_most_three() -> None:
    four = [*_world(), _cat("400", "Thể thao", "2026-10-05", [("giày chạy", 500)])]
    events = await na.keywords_answer(four, "", AS_OF)
    assert len(events) == 3 == na.MAX_CATEGORIES


async def test_no_category_name_in_a_foreign_name_is_not_a_match() -> None:
    events = await na.keywords_answer(_world(), "từ khoá ngành xe máy", AS_OF)
    assert len(events) == 3  # nothing named among the read categories: each category


# ------------------------------------------------------------------ A4 / A5


async def test_no_rows_is_the_no_figure_line_with_no_number() -> None:
    (ev,) = await na.keywords_answer([], "", AS_OF)
    assert ev["type"] == "label" and ev["stop_reason"] == "data_missing"
    assert ev["text_vi"] == lookup_mod.NO_FIGURE_VI.format(label="từ khoá tìm kiếm")
    assert not re.search(r"\d", ev["text_vi"])


async def test_a_category_with_no_keywords_is_not_listed() -> None:
    empty = _cat("100", "Thời trang nữ", "2026-10-05", [])
    (ev,) = await na.keywords_answer([empty], "", AS_OF)
    assert ev["type"] == "label"


async def test_no_growth_word_in_any_keyword_answer() -> None:
    events = await na.keywords_answer(_world(), "", AS_OF)
    events += await na.keywords_answer([], "", AS_OF)
    assert not GROWTH.search(_text(events)), _text(events)
    assert not GROWTH.search(" ".join([na.KEYWORDS_TITLE_VI, na.KEYWORDS_COLUMN_VI]))
    assert (na.KEYWORDS_TITLE_VI, na.KEYWORDS_COLUMN_VI) == (
        "Từ khoá tìm kiếm nhiều nhất",
        "Lượt tìm kiếm",
    )


async def test_a_null_search_count_is_a_dash_never_zero() -> None:
    cat = _cat("100", "Thời trang nữ", "2026-10-05", [("áo thun", 1)])
    cat["keywords"][0]["search_cnt"] = None
    (ev,) = await na.keywords_answer([cat], "", AS_OF)
    assert ev["rows"][0]["value_vi"] == "—"


# ------------------------------------------------------------------ engine, end to end


async def test_engine_keywords_are_a_code_answer_without_card_or_router() -> None:
    data = _data(keywords=_world())
    sink, res = await _ask(_it("từ khoá nào được tìm kiếm nhiều nhất"), data)
    assert res.stop_reasons == ["data_answer"] and not sink.of("card")
    assert "sc_keywords" in data.calls
    assert len(sink.of("data_answer")) == 3


async def test_engine_keywords_with_no_rows_is_data_missing() -> None:
    sink, res = await _ask(_it("từ khoá nào được tìm kiếm nhiều nhất"), _data())
    assert res.stop_reasons == ["data_missing"] and not sink.of("data_answer")
    assert lookup_mod.NO_FIGURE_VI.format(label="từ khoá tìm kiếm") in str(sink.events)


async def test_engine_named_category_reaches_the_answer() -> None:
    sink, _ = await _ask(
        _it("từ khoá tìm kiếm nhiều nhất ngành thời trang nữ"), _data(keywords=_world())
    )
    (ev,) = sink.of("data_answer")
    assert ev["title_vi"].endswith("Thời trang nữ")
    assert [r["label_vi"] for r in ev["rows"]] == ["áo thun", "váy xoè"]
