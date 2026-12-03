"""Track J (batch-1123-a): one window per phrase, window kept across a choice, no metric picker
when a metric is named, an entity-labelled answer never carries a shop number. Synthetic data."""

from __future__ import annotations

from datetime import date, timedelta
from typing import Any

import pytest

from juli_backend.services.analytics_agent import AskRequest, windows
from juli_backend.services.analytics_agent.routing import decide, entity_kind
from tests.unit.analytics_agent.fakes import (
    FakeData,
    FakeEntityData,
    FakeJev,
    FakeLLM,
    shop_rows,
)
from tests.unit.analytics_agent.test_cards import ch, nl
from tests.unit.analytics_agent.test_engine import SHOP, full, go
from tests.unit.analytics_agent.test_routing import ans, intent

SAT = date(2026, 11, 21)  # newest complete DATA day in the 22/11 scenario
YDAY = date(2026, 11, 22)  # as_of when today is Monday 23/11 (VN)


@pytest.mark.parametrize("phrase", ["tuần trước", "last week", "previous week", "tuần vừa rồi"])
def test_three_phrasings_of_last_week_are_one_window(phrase: str) -> None:
    preset = windows.window_from_phrase(phrase)
    w = windows.build_windows(preset or "", windows.anchor_for(preset or "", YDAY, SAT))
    assert preset == "last_full_week_vs_week_before"
    assert w.cur == (date(2026, 11, 16), YDAY)  # calendar, although the data ends 21/11
    assert w.prev == (date(2026, 11, 9), date(2026, 11, 15))


def test_this_week_is_monday_to_yesterday_against_the_same_days_last_week() -> None:
    wed = date(2026, 11, 25)  # today Thursday 26/11
    w = windows.build_windows(windows.window_from_phrase("tuần này") or "", wed)
    assert w.cur == (date(2026, 11, 23), wed)
    assert w.prev == (date(2026, 11, 16), date(2026, 11, 18))
    assert windows.this_week_empty(YDAY) and not windows.this_week_empty(wed)


def test_last_7_days_are_the_seven_days_ending_on_the_newest_data_day() -> None:
    """The dashboard's rule (batch 1203b): never a window cut short behind yesterday."""
    p = windows.window_from_phrase("7 ngày qua") or ""
    w = windows.build_windows(p, windows.anchor_for(p, YDAY, SAT))
    assert w.cur == (date(2026, 11, 15), SAT) and w.prev == (date(2026, 11, 8), date(2026, 11, 14))


def test_an_unfinished_named_month_compares_the_same_days_of_the_month_before() -> None:
    """Tháng 11 asked on 26/11 (as_of 25/11, data to 24/11): 01-24/11 against 01-24/10, never
    the whole October (and never "01/10–30/10", which the clip made of a 31-day October)."""
    p = "named_month_vs_previous"
    w = windows.build_windows(
        p, windows.anchor_for(p, date(2026, 11, 25), date(2026, 11, 24)), named_month="2026-11"
    )
    assert w.cur == (date(2026, 11, 1), date(2026, 11, 25))
    assert w.prev == (date(2026, 10, 1), date(2026, 10, 25))
    assert w.context == (date(2026, 10, 1), date(2026, 10, 31))
    w = windows.clip_to_freshness(w, date(2026, 11, 24))
    assert w.cur == (date(2026, 11, 1), date(2026, 11, 24))
    assert w.prev == (date(2026, 10, 1), date(2026, 10, 24))
    assert w.label() == "01/11–24/11 so với 01/10–24/10"


def test_a_finished_named_month_compares_with_the_whole_month_before() -> None:
    w = windows.build_windows("named_month_vs_previous", date(2026, 11, 25), named_month="2026-10")
    assert w.cur == (date(2026, 10, 1), date(2026, 10, 31))
    assert w.prev == (date(2026, 9, 1), date(2026, 9, 30)) and w.context is None
    # the last day of the month is the anchor: the month is over
    w = windows.build_windows("named_month_vs_previous", date(2026, 3, 31), named_month="2026-03")
    assert w.cur == (date(2026, 3, 1), date(2026, 3, 31))
    assert w.prev == (date(2026, 2, 1), date(2026, 2, 28))
    # 31/03 not over yet on 30/03: the same 30 days of a 28-day February are the whole of it
    w = windows.build_windows("named_month_vs_previous", date(2026, 3, 30), named_month="2026-03")
    assert w.prev == (date(2026, 2, 1), date(2026, 2, 28))


def test_sale_days_are_double_days_15th_and_25th() -> None:
    got = windows.campaign_days(date(2026, 11, 9), date(2026, 11, 26))
    assert got == [date(2026, 11, 11), date(2026, 11, 15), date(2026, 11, 25)]
    w = windows.build_windows("last_full_week_vs_week_before", date(2026, 11, 22))
    assert any(f.startswith("contains_campaign_day:11/11,15/11") for f in w.flags)


def test_a_sale_week_is_never_the_baseline() -> None:
    w = windows.build_windows("last_full_week_vs_week_before", YDAY, sale_aware=True)
    assert w.cur == (date(2026, 11, 16), YDAY)
    assert w.sale_prev == (date(2026, 11, 9), date(2026, 11, 15))  # 11.11 + 15.11
    assert w.prev == (date(2026, 11, 2), date(2026, 11, 8))  # the nearest normal week
    assert "baseline_off_sale" in w.flags
    # #137 (9): the note names only the sale days of the windows on screen (16-22/11 vs
    # 02-08/11 hold none); the sale week moved out of the baseline is named with its own dates
    assert windows.sale_days_vi(w) is None
    assert (
        windows.sale_days_vi(w, with_sale_prev=True)
        == "Ngày sale: tuần 09/11–15/11 có 11/11, 15/11"
    )
    quiet = windows.build_windows(
        "last_full_week_vs_week_before", date(2026, 11, 8), sale_aware=True
    )
    assert quiet.sale_prev is None and quiet.prev == (date(2026, 10, 26), date(2026, 11, 1))


async def test_answer_marks_sale_days_and_compares_with_a_normal_week() -> None:
    def gmv(d: date) -> float:  # 11.11 week collapses afterwards: must not read as a collapse
        return 5000.0 if date(2026, 11, 9) <= d <= date(2026, 11, 15) else 1000.0

    shop = shop_rows(YDAY - timedelta(days=60), YDAY, gmv=gmv, orders=3.0)
    llm = FakeLLM(
        {
            "restated_vi": "Doanh thu tuần trước",
            "intents": [
                intent(question_type="status", metric_phrase="revenue", time_phrase="last week")
            ],
        }
    )
    sink, _ = await go(
        AskRequest(shop_id=SHOP, platform="shopee", as_of=YDAY, text="q"),
        llm=llm,
        jev=_lookup_jev("gmv"),
        data=FakeData(shop),
    )
    da = sink.of("data_answer")[0]
    # #137 (9): 11/11 and 15/11 are in neither window on screen: no sale note under this label
    assert "sale_vi" not in da
    assert da["window_vi"] == "16/11–22/11 so với 02/11–08/11"
    assert da["delta"]["dir"] == "flat"  # vs the normal week, not "▼ 80 %" vs the 11.11 week


def test_named_metric_and_window_phrase_skip_the_pickers() -> None:
    it = intent(metric_phrase="advertising spend", time_phrase="last week")
    a = ans(
        chain=ch("orders_change", 0.4, "gmv_change"),
        window=ch("last_7d_vs_prev_7d", 0.5, "last_30d_vs_prev_30d"),
        metric_named=nl(0.1),
    )
    dec = decide(it, a)
    assert dec["outcome"] == "go"
    assert dec["chain"] == "ads_change" and dec["metric"] == "ads_spend"
    assert dec["window"] == "last_full_week_vs_week_before"


@pytest.mark.parametrize(
    ("kw", "kind"),
    [
        ({"entity_phrase": "đơn dùng voucher"}, "voucher"),
        ({"source_phrase": "Tiếp thị liên kết"}, "affiliate"),
        ({"entity_phrase": "chiến dịch quảng cáo A"}, "campaign"),
        ({"metric_phrase": "revenue"}, None),
    ],
)
def test_entity_kind(kw: dict[str, Any], kind: str | None) -> None:
    assert entity_kind(intent(**kw)) == kind


def _week_rows(ordr: float, gmv: float, cost: float, **kw: Any) -> list[dict[str, Any]]:
    """One entity row per day of 16-22/11 (this week) and 9-15/11 (the week before)."""
    return [
        {"day": d, "orders": ordr, "gmv": gmv, "cost": cost, **kw}
        for d in (YDAY - timedelta(days=k) for k in range(14))
    ]


def _lookup_jev(metric: str = "orders") -> FakeJev:
    return FakeJev(
        lambda s, q: full(mode=ch("lookup"), lookup=ch("metric_total"), metric=ch(metric))
    )


async def _ask(
    data: FakeEntityData, it: dict[str, Any], jev: FakeJev | None = None
) -> tuple[Any, Any]:
    llm = FakeLLM({"restated_vi": "câu hỏi", "intents": [it]})
    r = AskRequest(shop_id=SHOP, platform="shopee", as_of=YDAY, text="q")
    return await go(r, llm=llm, jev=jev or _lookup_jev(), data=data)


def _shop() -> list[dict[str, Any]]:
    return shop_rows(YDAY - timedelta(days=60), YDAY, gmv=1000.0, orders=30.0)


async def test_voucher_orders_are_the_voucher_orders_not_the_shop_orders() -> None:
    data = FakeEntityData(_shop(), entity={"voucher": _week_rows(2.0, 400.0, 20.0)})
    sink, res = await _ask(
        data,
        intent(
            question_type="status",
            metric_phrase="orders",
            entity_phrase="voucher",
            time_phrase="last week",
        ),
    )
    (tot,) = sink.of("data_answer")  # no per-voucher source: no card at all, no "chưa có" card
    assert tot["title_vi"].startswith("Đơn dùng voucher") and tot["value"] == "14"  # 2 x 7, not 210
    assert tot["window_vi"].startswith("16/11–22/11")
    assert all(a.get("value") != "Juli chưa có số liệu này" for a in sink.of("data_answer"))
    assert res.stop_reasons == ["data_answer"] and not sink.of("path")


async def test_voucher_cost_is_the_known_orders_seller_voucher_with_its_coverage() -> None:
    rows = _week_rows(2.0, 400.0, 20.0)
    rows[0]["known"] = False  # one day's orders lack a cost: out of the cost, against coverage
    data = FakeEntityData(_shop(), entity={"voucher": rows})
    sink, _ = await _ask(
        data,
        intent(
            question_type="status",
            metric_phrase="voucher cost",
            entity_phrase="voucher",
            time_phrase="last week",
        ),
    )
    (tot,) = sink.of("data_answer")
    # #137 (8): the cost as a share of those orders' own GMV (120 / (2,800 x 85.7 %) = 5.0 %),
    # then the coverage (a coverage is never shown as if it were the cost)
    assert tot["title_vi"] == (
        "Chi phí voucher (Ưu đãi) · 5.0 % GMV của các đơn này · trên 12 đơn có chi phí, 85.7 % GMV"
    )
    assert tot["value"] == "120 đ"  # 6 known days x 20, the unknown day is not 0-costed


async def test_a_full_cost_coverage_is_not_shown_as_a_share_of_gmv() -> None:
    """#137 (8): live 29/11 "100.0 % GMV" was the cost coverage, read as the cost's share."""
    data = FakeEntityData(_shop(), entity={"voucher": _week_rows(2.0, 400.0, 20.0)})
    sink, _ = await _ask(
        data,
        intent(
            question_type="status",
            metric_phrase="voucher cost",
            entity_phrase="voucher",
            time_phrase="last week",
        ),
    )
    (tot,) = sink.of("data_answer")
    assert tot["title_vi"] == "Chi phí voucher (Ưu đãi) · 5.0 % GMV của các đơn này"
    assert "100.0 % GMV" not in tot["title_vi"]


async def test_voucher_cost_with_no_known_order_is_missing_never_zero() -> None:
    rows = [dict(r, known=False) for r in _week_rows(2.0, 400.0, 20.0)]
    data = FakeEntityData(_shop(), entity={"voucher": rows})
    sink, res = await _ask(
        data, intent(question_type="status", metric_phrase="voucher cost", entity_phrase="voucher")
    )
    assert not sink.of("data_answer") and res.stop_reasons == ["data_missing"]


async def test_analysing_vouchers_gives_orders_gmv_cost_and_the_voucher_list() -> None:
    """ "Phân tích các voucher": every figure together, plus the shop's vouchers that ran (their
    settings; no result column, the usage only with its read date)."""
    settings = [
        {
            "name": "Giảm 5k",
            "starts": date(2026, 11, 10),
            "ends": date(2026, 11, 30),
            "discount_amount": 5000,
            "discount_percent": None,
            "max_value": None,
            "min_spend": 99000,
            "usage": 12,
            "usage_on": date(2026, 11, 22),
        },
        {
            "name": "Giảm 10 %",
            "starts": date(2026, 11, 1),
            "ends": None,
            "discount_amount": None,
            "discount_percent": 10,
            "max_value": 20000,
            "min_spend": None,
            "usage": None,
            "usage_on": None,
        },
    ]
    data = FakeEntityData(
        _shop(), entity={"voucher": _week_rows(2.0, 400.0, 20.0), "voucher_settings": settings}
    )
    it = intent(question_type="status", entity_phrase="voucher", time_phrase="last week")
    it["raw_text"] = "Phân tích giúp tôi các voucher tuần trước"
    sink, _ = await _ask(data, it)
    orders, gmv, cost, card = sink.of("data_answer")
    assert orders["title_vi"] == "Đơn dùng voucher" and orders["value"] == "14"
    assert gmv["title_vi"] == "GMV đơn dùng voucher" and gmv["value"] == "2,800 đ"
    assert cost["title_vi"].startswith("Chi phí voucher (Ưu đãi)") and cost["value"] == "140 đ"
    assert card["title_vi"] == "Voucher của shop trong kỳ"
    assert card["rows"][0] == {
        "label_vi": "Giảm 5k",
        "value_vi": "Giảm 5,000 đ",
        "detail_vi": "10/11–30/11 · đơn tối thiểu 99,000 đ · Lượt dùng 12 (đọc 22/11)",
    }
    assert card["rows"][1]["value_vi"] == "Giảm 10 % (tối đa 20,000 đ)"
    assert card["rows"][1]["detail_vi"] == "từ 01/11"
    assert "GMV" not in card["rows"][0]["detail_vi"]  # settings carry no result


async def test_a_near_empty_previous_period_gives_no_percent_change() -> None:
    """The rankings' order floor: under 10 voucher orders on a side, no "▲ 4.304 %"."""
    rows = [r for r in _week_rows(2.0, 400.0, 20.0) if r["day"] > YDAY - timedelta(days=7)]
    # the baseline is 02-08/11 (the 09-15/11 week holds 11/11): one voucher order in it
    rows.append({"day": date(2026, 11, 5), "orders": 1.0, "gmv": 10.0, "cost": 1.0})
    data = FakeEntityData(_shop(), entity={"voucher": rows})
    sink, _ = await _ask(
        data,
        intent(question_type="status", metric_phrase="GMV", entity_phrase="voucher",
               time_phrase="last week"),
        _lookup_jev("gmv"),
    )  # fmt: skip
    (tot,) = sink.of("data_answer")
    assert tot["value"] == "2,800 đ" and tot["before_vi"] == "10 đ"
    assert tot["delta"] == {"dir": "flat", "text_vi": "Chưa đủ dữ liệu"}


async def test_affiliate_orders_come_from_affiliate_rows() -> None:
    data = FakeEntityData(_shop(), entity={"affiliate": _week_rows(1.0, 100.0, 5.0)})
    sink, _ = await _ask(
        data,
        intent(
            question_type="status",
            metric_phrase="orders",
            source_phrase="Tiếp thị liên kết",
            time_phrase="last week",
        ),
    )
    tot = sink.of("data_answer")[0]
    assert tot["title_vi"].startswith("Đơn từ Tiếp thị liên kết") and tot["value"] == "7"


CAMPS = [
    {
        "key": "c1",
        "name": "CDN/01",
        "spend": 100.0,
        "gmv": 250.0,
        "roas": 2.5,
        "break_even": 3.0,
        "profit_after_ads": -20.0,
    },
    {
        "key": "c2",
        "name": "CDN/02",
        "spend": 100.0,
        "gmv": 600.0,
        "roas": 6.0,
        "break_even": 3.2,
        "profit_after_ads": 90.0,
    },
]


async def test_campaign_rows_show_roas_against_break_even_and_loss_filter() -> None:
    data = FakeEntityData(_shop(), entity={"campaigns": CAMPS})
    sink, _ = await _ask(
        data,
        intent(question_type="status", entity_phrase="ad campaign", metric_phrase="roas"),
        _lookup_jev("roas"),
    )
    rows = sink.of("data_answer")[0]["rows"]
    assert [r["label_vi"] for r in rows] == ["CDN/01", "CDN/02"]
    assert rows[0]["value_vi"] == "Lỗ · ROAS 2.50 · hoà vốn 3.00"
    assert rows[1]["value_vi"].startswith("Lãi")
    assert "chi " in rows[0]["detail_vi"] and "GMV" in rows[0]["detail_vi"]
    sink2, _ = await _ask(
        data,
        intent(
            question_type="status",
            entity_phrase="ad campaign",
            metric_phrase="which campaigns lose money",
        ),
        _lookup_jev("roas"),
    )
    loss = sink2.of("data_answer")[0]
    assert loss["title_vi"] == "Chiến dịch đang lỗ (dưới ROAS hoà vốn)"
    assert [r["label_vi"] for r in loss["rows"]] == ["CDN/01"]


async def test_entity_without_data_is_refused_never_the_shop_total() -> None:
    data = FakeEntityData(_shop(), entity={})  # no campaign rows
    sink, res = await _ask(
        data,
        intent(question_type="status", entity_phrase="ad campaign", metric_phrase="roas"),
        _lookup_jev("roas"),
    )
    assert sink.of("label")[0]["text_vi"] == "Juli chưa có số liệu này"
    assert not sink.of("data_answer") and res.stop_reasons == ["data_missing"]


async def test_entity_answer_never_carries_the_shop_total() -> None:
    """Guard: shop orders are 30/day (210 a week); an entity answer must never show them."""
    data = FakeEntityData(
        _shop(),
        entity={"voucher": _week_rows(2.0, 400.0, 20.0), "affiliate": _week_rows(1.0, 1, 1)},
    )
    for it in (
        intent(question_type="status", metric_phrase="orders", entity_phrase="voucher"),
        intent(question_type="status", metric_phrase="orders", source_phrase="affiliate"),
    ):
        sink, _ = await _ask(data, it)
        assert all(a.get("value") not in ("210", "30") for a in sink.of("data_answer"))


async def test_product_profit_is_that_products_profit_or_refused() -> None:
    wk = YDAY - timedelta(days=6)
    pp = {
        ("p1", wk): {"profit": 5000.0, "margin_pct": 12.5, "coverage_pct": 100.0, "gmv": 40000.0},
        ("p1", wk - timedelta(days=7)): {
            "profit": 4000.0,
            "margin_pct": 10.0,
            "coverage_pct": 100.0,
            "gmv": 40000.0,
        },
    }
    it = intent(
        question_type="status",
        metric_phrase="profit",
        product_phrase="Sản phẩm A",
        time_phrase="last 7 days",
    )
    jev = FakeJev(
        lambda s, q: full(
            mode=ch("lookup"),
            lookup=ch("metric_total"),
            metric=ch("profit"),
            scope=ch("product"),
            product_named=nl(0.9),
            product=ch("p1"),
            window=ch("last_7d_vs_prev_7d"),
        )
    )
    sink, _ = await _ask(
        FakeEntityData(
            _shop(),
            names={"p1": "Sản phẩm A"},
            entity={"product_profit": pp},
            catalog=[{"item_id": "p1", "name": "Sản phẩm A"}],
        ),
        it,
        jev,
    )
    tot = sink.of("data_answer")[0]
    assert tot["title_vi"] == "Lợi nhuận · Sản phẩm A" and tot["value"] == "5,000 đ"
    sink2, _ = await _ask(
        FakeEntityData(
            _shop(),
            names={"p1": "Sản phẩm A"},
            entity={},
            catalog=[{"item_id": "p1", "name": "Sản phẩm A"}],
        ),
        it,
        jev,
    )
    assert sink2.of("label")[0]["text_vi"] == "Juli chưa có số liệu này" and not sink2.of(
        "data_answer"
    )


async def test_window_chosen_is_the_window_run_and_freshness_is_the_newest_complete_day() -> None:
    # today is Monday 23/11; the data ends 21/11: the window stays 16-22, the freshness says 21/11.
    # "last week" is named (#112: a window is never asked); the clarifying question is the metric,
    # and the anchor it pins still wins when the clock moves on
    shop = shop_rows(SAT - timedelta(days=60), SAT, gmv=1000.0, orders=3.0)
    llm = FakeLLM(
        {
            "restated_vi": "Tuần trước thế nào",
            "intents": [
                intent(question_type="status", metric_phrase="that", time_phrase="last week")
            ],
        }
    )
    jev = FakeJev(
        lambda s, q: full(
            mode=ch("lookup"),
            lookup=ch("metric_total"),
            metric=ch("gmv"),
            metric_named=nl(0.1),
        )
    )
    r = AskRequest(shop_id=SHOP, platform="shopee", as_of=YDAY, text="q")
    sink, _ = await go(r, llm=llm, jev=jev, data=FakeData(shop))
    nc = sink.of("needs_choice")[0]
    assert nc["item"] == "metric" and nc["pending"]["anchor"] == YDAY.isoformat()
    r2 = AskRequest(
        shop_id=SHOP,
        platform="shopee",
        as_of=YDAY + timedelta(days=1),  # the clock moved on; the pinned anchor wins
        choice={"item": "metric", "value": "gmv"},
        pending=nc["pending"],
    )
    sink2, _ = await go(
        r2, llm=FakeLLM(None), jev=FakeJev(lambda s, q: full()), data=FakeData(shop)
    )
    da = sink2.of("data_answer")[0]
    # J-A7: the sums stop at the freshness day the footer names (day for day with the week before)
    assert da["window_vi"] == "16/11–21/11 so với 02/11–07/11"
    assert da["fresh_vi"] == "Số liệu đến hết 21/11"


async def test_this_week_on_a_monday_offers_last_week_not_a_one_day_window() -> None:
    shop = shop_rows(SAT - timedelta(days=60), YDAY, gmv=1000.0, orders=3.0)
    llm = FakeLLM(
        {
            "restated_vi": "Doanh thu tuần này",
            "intents": [
                intent(question_type="status", metric_phrase="revenue", time_phrase="this week")
            ],
        }
    )
    jev = FakeJev(lambda s, q: full(mode=ch("lookup"), lookup=ch("metric_total"), metric=ch("gmv")))
    sink, res = await go(
        AskRequest(shop_id=SHOP, platform="shopee", as_of=YDAY, text="q"),
        llm=llm,
        jev=jev,
        data=FakeData(shop),
    )
    nc = sink.of("needs_choice")[0]
    assert nc["question_vi"] == "Tuần này chưa có ngày nào đủ số liệu. Xem tuần trước?"
    assert [o["value"] for o in nc["options"]] == ["last_full_week_vs_week_before"]
    assert not sink.of("data_answer") and res.stop_reasons == ["needs_choice"]


async def test_vietnamese_named_metric_and_week_answer_directly() -> None:
    """J3: "chi phí quảng cáo tuần trước" — the fake parser output the Vietnamese prompt gives."""
    shop = shop_rows(
        YDAY - timedelta(days=40), YDAY, gmv=1000.0, orders=3.0, ads_spend=100.0, ads_gmv=500.0
    )
    llm = FakeLLM(
        {
            "restated_vi": "Chi phí quảng cáo tuần trước",
            "intents": [
                intent(
                    question_type="status",
                    metric_phrase="advertising spend",
                    time_phrase="last week",
                )
            ],
        }
    )
    jev = FakeJev(
        lambda s, q: full(
            mode=ch("lookup"),
            lookup=ch("metric_total"),
            metric=ch("ads_spend", 0.4, "gmv"),
            chain=ch("ads_change", 0.4, "gmv_change"),
            metric_named=nl(0.1),
            window=ch("last_7d_vs_prev_7d", 0.5, "last_30d_vs_prev_30d"),
        )
    )
    sink, res = await go(
        AskRequest(
            shop_id=SHOP, platform="shopee", as_of=YDAY, text="chi phí quảng cáo tuần trước"
        ),
        llm=llm,
        jev=jev,
        data=FakeData(shop),
    )
    assert not sink.of("needs_choice") and res.stop_reasons == ["data_answer"]
    da = sink.of("data_answer")[0]
    assert da["window_vi"].startswith("16/11–22/11")


async def test_biggest_decline_is_a_decline_ranking_not_top_by_gmv() -> None:
    first = YDAY - timedelta(days=30)
    shop = shop_rows(first, YDAY, gmv=1000.0, orders=3.0)

    def prod(item: str, now: float, before: float) -> list[dict[str, Any]]:
        return [
            {
                "day": d,
                "item_id": item,
                "gmv": now if d > YDAY - timedelta(days=7) else before,
                "orders": 1.0,
                "units": 1.0,
            }
            for d in (first + timedelta(days=i) for i in range(31))
        ]

    prods = prod("p1", 900.0, 1000.0) + prod("p2", 100.0, 800.0) + prod("p3", 5000.0, 1.0)
    data = FakeData(shop, products=prods, names={"p1": "A", "p2": "B", "p3": "C"})
    llm = FakeLLM(
        {
            "restated_vi": "Sản phẩm giảm mạnh nhất",
            "intents": [
                intent(
                    question_type="status",
                    metric_phrase="products with the biggest decline in revenue",
                    time_phrase="7 days",
                )
            ],
        }
    )
    jev = FakeJev(lambda s, q: full(mode=ch("lookup"), lookup=ch("top_products"), metric=ch("gmv")))
    sink, _ = await go(
        AskRequest(shop_id=SHOP, platform="shopee", as_of=YDAY, text="q"),
        llm=llm,
        jev=jev,
        data=data,
    )
    rows = sink.of("data_answer")[0]["rows"]
    assert [r["label_vi"] for r in rows][:2] == ["B", "A"]  # p3 grew; p2 fell most
    assert rows[0]["value_vi"].startswith("▼ ")


async def test_every_intent_is_answered_even_after_a_clarifying_choice() -> None:
    shop = shop_rows(YDAY - timedelta(days=40), YDAY, gmv=1000.0, orders=3.0)
    data = FakeData(shop)
    two = {
        "restated_vi": "hai câu",
        "intents": [
            intent(
                question_type="status", metric_phrase="how it is going", time_phrase="last 30 days"
            ),
            intent(question_type="status", metric_phrase="orders", time_phrase="last week"),
        ],
    }
    jev = FakeJev(
        lambda s, q: full(
            mode=ch("lookup"),
            lookup=ch("metric_total"),
            metric=ch("gmv"),
            metric_named=nl(0.1),
        )
    )
    r = AskRequest(shop_id=SHOP, platform="shopee", as_of=YDAY, text="q")
    sink, _ = await go(r, llm=FakeLLM(two), jev=jev, data=data)
    nc = sink.of("needs_choice")[0]
    r2 = AskRequest(
        shop_id=SHOP,
        platform="shopee",
        as_of=YDAY,
        choice={"item": "metric", "value": "gmv"},
        pending=nc["pending"],
    )
    sink2, _ = await go(r2, llm=FakeLLM(None), jev=FakeJev(lambda s, q: full()), data=data)
    titles = [a["title_vi"] for a in sink2.of("data_answer")]
    assert len(titles) == 2 and titles[0] != titles[1]


def test_j9_cost_ratio_is_a_percent_and_money_rows_are_not_points() -> None:
    from juli_backend.services.analytics_agent import facts, fmt, present, shopee_labels, writer
    from juli_backend.services.analytics_agent.chains import ChainResult, Finding

    assert fmt.value("cost_ratio", 0.274) == "27.4 %"  # was "0 → 0"
    chain = ChainResult(
        "cost_change",
        "cost_ratio",
        windows.build_windows("last_full_week_vs_week_before", YDAY),
        "explained",
        [
            Finding("shop", "cost_ratio", 0.30, 0.25),
            Finding(
                "product", "Sản phẩm A", 39_139_569.0, 1_000_000.0, 55.0, evidence_ref="product:p1"
            ),
        ],
        [],
        0.8,
    )
    labels = shopee_labels()
    steps = present.path_steps(chain, labels)
    assert steps[0]["value_vi"] == "30.0 %" and "điểm %" in steps[0]["delta"]["text_vi"]
    assert steps[1]["value_vi"] == "39,139,569 đ" and "điểm" not in steps[1]["delta"]["text_vi"]
    text = writer.template_text("Đang tìm hiểu: chi phí", chain.json(labels), labels)
    assert "30.0 %" in text and "mức thay đổi" not in text and "Kết luận" not in text
    assert facts._metric_of(chain.json(labels)["findings"][1], "cost_ratio") == "cost_total"


async def test_j9_existing_card_without_a_code_never_blocks_and_a_star_always_lands() -> None:
    from juli_backend.services.analytics_agent import cards, shopee_labels
    from tests.unit.analytics_agent.fakes import AS_OF, FakeCardEngine
    from tests.unit.analytics_agent.test_cards import explained_chain, jev_ok

    d, c = await explained_chain()
    d.cards = [{"kind": "product_discount", "item_id": "p1", "status": "sent", "change_after": "x"}]
    out = await cards.card_stage(
        chains=[c],
        data=d,
        engine=FakeCardEngine(),
        jev=jev_ok(version="Nhãn không có"),  # Jev names no real version: the best estimable wins
        labels=shopee_labels(),
        as_of=AS_OF,
    )
    ev = out.events[0]
    assert ev["type"] == "card"  # "Đã có thẻ" is shown only with the card's code
    stars = [v["label_vi"] for v in ev["versions"] if v["recommended"]]
    assert stars == ["Vừa"] and "Vừa" in ev["recommendation_vi"]


def test_the_sale_note_is_window_membership_only() -> None:
    """#137 (9): 23/11-28/11 vs 16/11-21/11 holds 25/11 only; 15/11 is in neither window."""
    w = windows.Windows(
        "last_full_week_vs_week_before",
        (date(2026, 11, 23), date(2026, 11, 28)),
        (date(2026, 11, 16), date(2026, 11, 21)),
    )
    assert windows.sale_days_vi(w) == "Ngày sale: 25/11"
    w2 = windows.Windows(
        "last_7d_vs_prev_7d",
        (date(2026, 11, 16), date(2026, 11, 21)),
        (date(2026, 11, 9), date(2026, 11, 14)),
    )
    assert windows.sale_days_vi(w2) == "Ngày sale: 11/11"
