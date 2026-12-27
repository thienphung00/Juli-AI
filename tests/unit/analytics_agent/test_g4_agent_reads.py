"""ETL-G4 t2: Chat answers the five agent-table questions from the typed reads (G4-R2..R9).

Engine-level cases run the whole Chat path on the bank's seeded SQLite shop with agent rows added
(invented ids and figures); unit cases pin the routing phrases, the answer texts (D700 names,
basis line, freshness line), the unknown rules for TikTok and the tool-loop entry."""

from __future__ import annotations

import json
import re
import uuid
from datetime import date, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest

from juli_backend.models.agent_tables import (
    BasketMixDaily,
    OrderValueBandDaily,
    PackPriceDaily,
    ProductPairDaily,
    SalesByHourDaily,
)
from juli_backend.models.ingest import PlatformDailyMetric
from juli_backend.services.analytics_agent import (
    fmt,
    gold_reads,
    labels,
    lookup,
    metric_tools,
    routing,
    tool_loop,
)
from juli_backend.services.analytics_agent.gold_reads import AgentRead, ReadScope, ReadWindow
from juli_backend.services.analytics_agent.labels import shopee_labels
from juli_backend.services.metrics.registry import Platform
from tests.unit.analytics_agent.bank import runner
from tests.unit.analytics_agent.bank.sqlite_data import SqliteServiceData
from tests.unit.analytics_agent.bank.world import build_sqlite, sqlite_factory
from tests.unit.analytics_agent.fakes import AS_OF, FakeData, shop_rows
from tests.unit.analytics_agent.test_routing import ans, intent

D = date(2026, 10, 2)
D2 = date(2026, 10, 3)
WINDOW = ReadWindow(date(2026, 10, 1), date(2026, 10, 7))
L = shopee_labels()

# ------------------------------------------------------------------ seeding the bank's shop


def _row(shop_id: Any, platform: str, day: date) -> dict[str, Any]:
    return {
        "shop_id": shop_id,
        "business_id": None,
        "platform": platform,
        "day": day,
        "derivation_version": "t",
    }


def agent_rows(shop_id: Any, platform: str) -> list[Any]:
    """The same invented day rows on either platform; a TikTok channel is `unknown`."""
    ch_a, ch_b = ("unknown", "unknown") if platform == "tiktok" else ("other", "ttlk")
    r = _row
    return [
        BasketMixDaily(**r(shop_id, platform, D), basket_key="1001:v1×2+1002:×1", channel=ch_a,
                       orders=4, units=12, pack_units=20, gmv=Decimal(800_000), products=2),
        BasketMixDaily(**r(shop_id, platform, D2), basket_key="1001:v2×2+1002:×1", channel=ch_b,
                       orders=1, units=3, pack_units=None, gmv=Decimal(100_000), products=2),
        BasketMixDaily(**r(shop_id, platform, D2), basket_key="1003:×1", channel=ch_a,
                       orders=2, units=2, pack_units=2, gmv=Decimal(60_000), products=1),
        OrderValueBandDaily(**r(shop_id, platform, D), item_id=None, band_floor=50_000, orders=4,
                            multi_product_orders=1, gmv=Decimal(220_000)),
        OrderValueBandDaily(**r(shop_id, platform, D2), item_id=None, band_floor=100_000,
                            orders=2, multi_product_orders=2, gmv=Decimal(300_000)),
        ProductPairDaily(**r(shop_id, platform, D), item_a="1001", item_b="1002", orders=3,
                         gmv=Decimal(90_000)),
        ProductPairDaily(**r(shop_id, platform, D2), item_a="1001", item_b="1002", orders=2,
                         gmv=Decimal(60_000)),
        SalesByHourDaily(**r(shop_id, platform, D), item_id=None, hour=19, channel=ch_a,
                         orders=3, units=4, gmv=Decimal(300_000)),
        SalesByHourDaily(**r(shop_id, platform, D2), item_id=None, hour=19, channel=ch_a,
                         orders=2, units=2, gmv=Decimal(100_000)),
        SalesByHourDaily(**r(shop_id, platform, D2), item_id=None, hour=8, channel=ch_a,
                         orders=1, units=1, gmv=Decimal(30_000)),
        SalesByHourDaily(**r(shop_id, platform, D2), item_id="1001", hour=8, channel=ch_a,
                         orders=1, units=1, gmv=Decimal(30_000)),
        PackPriceDaily(**r(shop_id, platform, D), item_id="1001", variation_id="v1", orders=2,
                       units=4, pack_count=3, pack_source="name", pack_units=12,
                       gmv=Decimal(240_000)),
        PackPriceDaily(**r(shop_id, platform, D2), item_id="1002", variation_id="", orders=1,
                       units=2, pack_count=None, pack_source="unknown", pack_units=None,
                       gmv=Decimal(50_000)),
    ]  # fmt: skip


def ads_hour_rows(shop_id: Any) -> list[Any]:
    now = datetime(2026, 10, 8)
    base: dict[str, Any] = {
        "source": "connector",
        "source_rank": 1,
        "source_version": "0.3.47",
        "confidence": "high",
        "captured_at": now,
        "updated_at": now,
    }
    return [
        PlatformDailyMetric(
            shop_id=shop_id, platform="shopee", dataset="ads_hourly", day=D, item_id="",
            stream="ads", segment="ads_hour_19", order_type="placed", orders=Decimal(2),
            gmv=Decimal(400_000),
            extra={"cost": 40_000}, **base,
        ),
    ]  # fmt: skip


async def seed(factory: Any, shop_id: Any, platform: str) -> None:
    async with factory() as s:
        s.add_all(agent_rows(shop_id, platform))
        if platform == "shopee":
            s.add_all(ads_hour_rows(shop_id))
        await s.commit()


@pytest.fixture(scope="module")
def worlds(tmp_path_factory: pytest.TempPathFactory) -> dict[str, tuple[Path, uuid.UUID]]:
    out = {}
    for name, kw in (("shopee", {}), ("tiktok", {"tiktok": True})):
        path = tmp_path_factory.mktemp(f"g4_{name}") / "shop.sqlite"
        out[name] = (path, build_sqlite(path, **kw))
    return out


async def ask(
    worlds: dict[str, tuple[Path, uuid.UUID]], platform: str, text: str, **slots: Any
) -> tuple[runner.Outcome, dict[str, Any]]:
    """One question through the whole engine; the data answer event comes back with it."""
    path, shop_id = worlds[platform]
    case = {
        "id": "g4",
        "question": text,
        "platform": platform,
        "intents": [{"question_type": "status", "raw_text": text, "time_phrase": "last 7 days",
                     **slots}],
        "jev": {"window": "last_7d_vs_prev_7d"},
    }  # fmt: skip
    async with sqlite_factory(path) as factory:
        data = SqliteServiceData(factory, shop_id, platform=platform)
        out = await runner.ask(factory, data, shop_id, case)
    assert out.error is None, out.error
    [answer] = out.of("data_answer")
    return out, answer


@pytest.fixture(scope="module", autouse=True)
def _seeded(worlds: dict[str, tuple[Path, uuid.UUID]]) -> None:
    import asyncio

    async def go() -> None:
        for platform, (path, shop_id) in worlds.items():
            async with sqlite_factory(path) as factory:
                await seed(factory, shop_id, platform)

    asyncio.run(go())


async def direct(
    worlds: dict[str, tuple[Path, uuid.UUID]], platform: str, kind: str, item: str | None = None
) -> AgentRead:
    """What the typed read returns for the same shop, window and scope as the engine used."""
    path, shop_id = worlds[platform]
    scope = ReadScope(shop_id, Platform(platform), None, item_id=item)
    async with sqlite_factory(path) as factory, factory() as s:
        return await gold_reads.read_agent(s, kind, WINDOW, scope)


# ------------------------------------------------------------------ G4-R2, R3, R4, R8: engine

QUESTIONS = {
    "basket_mix": "Giỏ hàng nào được mua nhiều nhất 7 ngày qua?",
    "order_value_bands": "Đơn theo mức giá trị 7 ngày qua thế nào?",
    "product_pairs": "Sản phẩm nào hay mua kèm nhau trong 7 ngày qua?",
    "sales_by_hour": "Đơn hàng theo giờ 7 ngày qua?",
    "pack_prices": "Giá mỗi đơn vị lẻ 7 ngày qua là bao nhiêu?",
}
TITLES = {
    "basket_mix": "Đơn theo giỏ",
    "order_value_bands": "Đơn theo mức giá trị",
    "product_pairs": "Mua kèm",
    "sales_by_hour": "Đơn theo giờ",
    "pack_prices": "Số lẻ đã bán",
}


@pytest.mark.parametrize("platform", ["shopee", "tiktok"])
@pytest.mark.parametrize("kind", list(QUESTIONS))
async def test_each_question_is_answered_with_names_basis_and_freshness(
    worlds: dict[str, tuple[Path, uuid.UUID]], kind: str, platform: str
) -> None:
    out, answer = await ask(worlds, platform, QUESTIONS[kind])
    assert out.stop_reasons == ["data_answer"]
    assert answer["kind"] == kind
    assert answer["title_vi"] == TITLES[kind]  # D700 names, verbatim
    # the day THE TABLES hold (seeded to 03/10), not the shop gold day (07/10)
    assert answer["fresh_vi"] == "Số liệu đến hết 03/10"
    assert answer["data_through"] == "2026-10-03"
    # no comparison label: an agent answer compares nothing
    assert re.fullmatch(r"\d\d/\d\d–\d\d/\d\d", answer["window_vi"]), answer["window_vi"]
    assert "baseline_moved" not in answer and "sale_vi" not in answer
    assert (
        labels.AGENT_BASIS_VI in answer["notes_vi"] and answer["basis_vi"] == labels.AGENT_BASIS_VI
    )
    assert answer["rows"], "the stored days of the window answer the question"
    assert not [e for e in out.events if e.get("type") == "needs_choice"]


@pytest.mark.parametrize("platform", ["shopee", "tiktok"])
async def test_hour_figures_equal_the_read_function(
    worlds: dict[str, tuple[Path, uuid.UUID]], platform: str
) -> None:
    """G4-R3: the answer's numbers are the typed read's, for the same shop, window and scope."""
    _, answer = await ask(worlds, platform, QUESTIONS["sales_by_hour"])
    read = await direct(worlds, platform, "sales_by_hour")
    busiest = sorted(read.rows, key=lambda r: (-r["orders"], r["hour"]))
    got = [(r["label_vi"], r["value_vi"]) for r in answer["rows"]]
    assert got == [(lookup._hour_vi(r["hour"]), f"{fmt.count(r['orders'])} đơn") for r in busiest]
    assert (read.rows[0]["hour"], read.rows[0]["orders"]) == (8, 1)
    assert [r["orders"] for r in busiest] == [5, 1]  # 19:00 holds D 3 + D2 2


async def test_shopee_hour_answer_shows_ads_beside_the_lines_never_subtracted(
    worlds: dict[str, tuple[Path, uuid.UUID]],
) -> None:
    _, answer = await ask(worlds, "shopee", QUESTIONS["sales_by_hour"])
    top = answer["rows"][0]
    assert top["value_vi"] == "5 đơn"  # the lines' own orders, ads not subtracted
    assert "Quảng cáo Shopee: 2 đơn, GMV 400,000 đ, chi phí 40,000 đ" in top["detail_vi"]
    assert lookup.HOUR_ADS_VI in answer["notes_vi"]
    assert lookup.NO_HOUR_ADS_VI not in answer["notes_vi"]
    other = answer["rows"][1]  # 08:00 has no ads row: nothing added, no 0 either
    assert "Quảng cáo" not in other["detail_vi"]


async def test_tiktok_says_the_channel_and_ads_by_hour_are_unknown(
    worlds: dict[str, tuple[Path, uuid.UUID]],
) -> None:
    """G4-R7: a field TikTok lacks is said unknown, never shown as 0 or guessed."""
    _, hours = await ask(worlds, "tiktok", QUESTIONS["sales_by_hour"])
    assert labels.AGENT_CHANNEL_TIKTOK_VI in hours["notes_vi"]
    assert lookup.NO_HOUR_ADS_TIKTOK_VI in hours["notes_vi"]
    assert "ttlk" not in json.dumps(hours, ensure_ascii=False)
    _, baskets = await ask(worlds, "tiktok", QUESTIONS["basket_mix"])
    assert labels.AGENT_CHANNEL_TIKTOK_VI in baskets["notes_vi"]
    _, shopee = await ask(worlds, "shopee", QUESTIONS["basket_mix"])
    assert any(
        "tiếp thị liên kết" in n and "1 đơn tiếp thị liên kết" in n for n in shopee["notes_vi"]
    )


async def test_basket_rows_equal_the_read_and_merge_variations(
    worlds: dict[str, tuple[Path, uuid.UUID]],
) -> None:
    _, answer = await ask(worlds, "shopee", QUESTIONS["basket_mix"])
    read = await direct(worlds, "shopee", "basket_mix")
    first = read.rows[0]
    assert first["items"] == [("1001", 2), ("1002", 1)] and first["orders"] == 5  # v1 + v2 merged
    row = answer["rows"][0]
    assert row["value_vi"] == "5 đơn"
    assert "GMV 900,000 đ" in row["detail_vi"] and "15 sản phẩm" in row["detail_vi"]
    assert "20 đơn vị lẻ" in row["detail_vi"] and "1 đơn chưa rõ quy cách gói" in row["detail_vi"]
    assert answer["lead_vi"].startswith("7 đơn trong 2 tổ hợp sản phẩm")


async def test_band_answer_has_registry_ratios_and_the_multi_product_line(
    worlds: dict[str, tuple[Path, uuid.UUID]],
) -> None:
    _, answer = await ask(worlds, "shopee", QUESTIONS["order_value_bands"])
    read = await direct(worlds, "shopee", "order_value_bands")
    assert [r["label_vi"] for r in answer["rows"]] == ["50,000 – 100,000 đ", "100,000 – 150,000 đ"]
    assert answer["rows"][0]["detail_vi"].startswith("AOV 55,000 đ")  # the registry aov
    assert read.totals["multi_product_orders"] == 3
    assert any(n.startswith("Đơn nhiều SP: 3 đơn (50.0 %)") for n in answer["notes_vi"])
    assert "Đơn có từ 2 sản phẩm trở lên" in " ".join(answer["notes_vi"])


async def test_pair_and_pack_answers(worlds: dict[str, tuple[Path, uuid.UUID]]) -> None:
    _, pairs = await ask(worlds, "shopee", QUESTIONS["product_pairs"])
    assert pairs["rows"][0]["value_vi"] == "5 đơn" and " + " in pairs["rows"][0]["label_vi"]
    _, packs = await ask(worlds, "shopee", QUESTIONS["pack_prices"])
    priced, unpriced = packs["rows"]
    assert priced["value_vi"] == "20,000 đ / đơn vị lẻ"  # 240,000 over 12 single units
    assert unpriced["value_vi"] == lookup.MISSING  # unknown pack: never priced, never 0
    assert "chưa rõ quy cách gói" in unpriced["detail_vi"]
    assert (
        "2 đơn vị bán chưa rõ quy cách gói, không tính vào giá mỗi đơn vị lẻ." in packs["notes_vi"]
    )


async def test_a_window_without_stored_rows_is_a_stated_gap(
    worlds: dict[str, tuple[Path, uuid.UUID]],
) -> None:
    """Q7: no row in the window = "chưa có dữ liệu", the freshness line kept, never 0 đơn."""
    path, shop_id = worlds["shopee"]
    case = {
        "id": "g4",
        "question": "Đơn theo giờ?",
        "intents": [{"question_type": "status", "raw_text": "Đơn theo giờ?",
                     "time_phrase": "last 7 days"}],
        "jev": {"window": "last_7d_vs_prev_7d"},
        "as_of": "2026-10-07",
    }  # fmt: skip
    async with sqlite_factory(path) as factory:
        data = SqliteServiceData(factory, shop_id)
        async with factory() as s:
            for model in (SalesByHourDaily,):
                await s.execute(model.__table__.delete().where(model.shop_id == shop_id))
            await s.commit()
        out = await runner.ask(factory, data, shop_id, case)
        async with factory() as s:
            await seed_hours_back(s, shop_id)
    [answer] = out.of("data_answer")
    assert answer["rows"] == [] and answer["lead_vi"] == "Chưa có dữ liệu Đơn theo giờ cho kỳ này."
    assert answer["fresh_vi"] == "Số liệu đến hết 07/10"
    assert labels.AGENT_BASIS_VI in answer["notes_vi"]


async def seed_hours_back(s: Any, shop_id: Any) -> None:
    """Put the hour rows the previous test removed back (the module's worlds are shared)."""
    s.add_all([x for x in agent_rows(shop_id, "shopee") if isinstance(x, SalesByHourDaily)])
    await s.commit()


async def test_a_product_hour_answer_says_ads_by_hour_is_shop_level(
    worlds: dict[str, tuple[Path, uuid.UUID]],
) -> None:
    path, shop_id = worlds["shopee"]
    async with sqlite_factory(path) as factory:
        data = SqliteServiceData(factory, shop_id)
        out = await lookup.run_lookup(
            data, L, "sales_by_hour", "gmv", "last_7d_vs_prev_7d", date(2026, 10, 7), item_id="1001"
        )
    assert out["rows"][0]["value_vi"] == "1 đơn"
    assert out["notes_vi"][-1] == lookup.NO_HOUR_ADS_PRODUCT_VI
    assert "Quảng cáo Shopee" not in out["rows"][0]["detail_vi"]


async def test_the_basket_of_a_named_product_stays_the_shop_basket_and_says_so(
    worlds: dict[str, tuple[Path, uuid.UUID]],
) -> None:
    path, shop_id = worlds["shopee"]
    async with sqlite_factory(path) as factory:
        data = SqliteServiceData(factory, shop_id)
        out = await lookup.run_lookup(
            data, L, "basket_mix", "gmv", "last_7d_vs_prev_7d", date(2026, 10, 7), item_id="1001"
        )
    assert lookup.BASKET_PRODUCT_VI in out["notes_vi"]
    assert out["rows"][0]["value_vi"] == "5 đơn"


# ------------------------------------------------------------------ routing (G4-R2)


@pytest.mark.parametrize(
    "text, kind",
    [
        ("Sản phẩm nào hay được mua kèm nhau?", "product_pairs"),
        ("san pham nao thuong mua cung nhau", "product_pairs"),
        ("Đơn hàng theo giờ tuần qua", "sales_by_hour"),
        ("Khung giờ nào bán chạy nhất?", "sales_by_hour"),
        ("Giá mỗi hộp là bao nhiêu?", "pack_prices"),
        ("Giá theo quy cách gói của sản phẩm", "pack_prices"),
        ("Đơn theo mức giá trị thế nào", "order_value_bands"),
        ("Bao nhiêu đơn có từ 2 sản phẩm trở lên?", "order_value_bands"),
        ("Giỏ hàng nào mua nhiều nhất?", "basket_mix"),
        ("Tổ hợp sản phẩm khách hay mua", "basket_mix"),
        ("Basket mix của shop 30 ngày", "basket_mix"),
    ],
)
def test_the_phrases_route_to_the_kind(text: str, kind: str) -> None:
    assert routing.agent_question(intent(question_type="status", raw_text=text)) == kind


@pytest.mark.parametrize(
    "text, slots",
    [
        ("Tỷ lệ thêm vào giỏ hàng là bao nhiêu?", {}),
        ("Mua kèm Deal Sốc có hiệu quả không?", {"entity_phrase": "Mua Kèm Deal Sốc"}),
        ("Tại sao đơn theo giờ giảm?", {"question_type": "why_changed", "asks_why": True}),
        ("Giá thị trường của hộp A", {}),
        ("ROAS hòa vốn break even added basket", {}),
        ("Doanh thu 7 ngày qua", {}),
        ("Đơn hàng hôm qua", {}),
    ],
)
def test_other_questions_keep_their_routes(text: str, slots: dict[str, Any]) -> None:
    it = intent(**({"question_type": "status", "raw_text": text} | slots))
    assert routing.agent_question(it) is None


@pytest.mark.parametrize(
    "text",
    [
        "CTR theo giờ",
        "tỷ lệ chuyển đổi theo giờ",
        "lượt xem theo giờ",
        "ROAS theo giờ",
        "AOV theo giờ",
        "thêm vào giỏ theo giờ",
        "lợi nhuận theo giờ",
        "doanh thu livestream khung giờ tối",
        "doanh thu video theo giờ",
    ],
)
def test_a_metric_or_channel_the_hour_table_does_not_split_keeps_its_old_route(
    text: str,
) -> None:
    """t3 N1: the hour table holds orders, units, GMV and Shopee's ads by hour, all channels."""
    for slots in ({}, {"metric_phrase": text}):
        it = intent(question_type="status", raw_text=text, **slots)
        assert routing.agent_question(it) is None, text


@pytest.mark.parametrize("key", ["ctr", "roas", "aov", "profit", "views"])
def test_a_typed_metric_without_an_hourly_split_does_not_take_the_hour_route(key: str) -> None:
    it = intent(question_type="status", raw_text="theo giờ", metric_key=key)
    assert routing.agent_question(it) is None


@pytest.mark.parametrize(
    "key", ["orders", "gmv", "units", "cost_ads", "channel_gmv_ads", "placed_ad_gmv"]
)
def test_a_typed_hour_metric_still_takes_the_hour_route(key: str) -> None:
    it = intent(question_type="status", raw_text="theo giờ", metric_key=key)
    assert routing.agent_question(it) == "sales_by_hour"


@pytest.mark.parametrize(
    "text, kind",
    [
        ("khách hay mua gì cùng nhau", "product_pairs"),
        ("khách hay mua gì chung", "product_pairs"),
        ("đơn thường mấy sản phẩm", "basket_mix"),
        ("một đơn thường có mấy sản phẩm", "basket_mix"),
        ("mỗi đơn khách mua bao nhiêu món", "basket_mix"),
        ("số sản phẩm mỗi đơn", "basket_mix"),
        ("số sản phẩm trên mỗi đơn", "basket_mix"),
        ("doanh thu mỗi giờ", "sales_by_hour"),
        ("số lượng bán mỗi giờ", "sales_by_hour"),
        ("chi phí quảng cáo theo giờ", "sales_by_hour"),
        ("giá bán mỗi hộp bao nhiêu", "pack_prices"),
        ("giá một hộp", "pack_prices"),
    ],
)
def test_the_common_seller_phrasings_reach_their_kind(text: str, kind: str) -> None:
    """t3 N2."""
    assert routing.agent_question(intent(question_type="status", raw_text=text)) == kind


@pytest.mark.parametrize(
    "text, kind",
    [
        ("giá bán một hộp", "pack_prices"),
        ("giá trên mỗi túi", "pack_prices"),
        ("tiền quảng cáo mỗi giờ", "sales_by_hour"),
        ("sản phẩm nào hay đi cùng nhau", "product_pairs"),
        ("khách mua A thường mua thêm gì", "product_pairs"),
    ],
)
def test_the_second_round_phrasings_reach_their_kind(text: str, kind: str) -> None:
    """t3 round 2 (verify LOW-2)."""
    assert routing.agent_question(intent(question_type="status", raw_text=text)) == kind


@pytest.mark.parametrize(
    "text", ["số người xem theo giờ", "số khách theo giờ", "người mua mới theo giờ"]
)
def test_a_viewer_or_buyer_count_has_no_hourly_split(text: str) -> None:
    it = intent(question_type="status", raw_text=text)
    assert routing.agent_question(it) is None


@pytest.mark.parametrize(
    "text, key",
    [
        ("GMV quảng cáo theo giờ", "channel_gmv_ads"),
        ("doanh số từ quảng cáo theo giờ", "channel_gmv_ads"),
        ("đơn theo giờ không tính đơn hủy", "orders"),
        ("đơn theo giờ không tính đơn hủy", None),
        ("doanh thu theo giờ trừ hoàn tiền", "gmv"),
        ("đơn hàng theo giờ, bỏ đơn hủy", None),
        ("số lượng bán theo giờ không gồm đơn hoàn hàng", "units"),
        ("chi phí quảng cáo theo giờ", "cost_ads"),
        ("số đơn theo giờ chưa tính đơn hủy", "orders"),
        ("đơn theo giờ, đơn hủy không tính", "orders"),
        ("doanh thu theo giờ không hoàn tiền", "gmv"),
        ("doanh thu theo giờ sau hoàn tiền", "gmv"),
        ("giờ nào có nhiều người mua nhất", None),
    ],
)
def test_the_hour_table_answers_these_hour_questions(text: str, key: str | None) -> None:
    """Paid, not cancelled, not refunded: orders, GMV, units and Shopee's ads by hour."""
    slots = {"metric_key": key} if key else {}
    it = intent(question_type="status", raw_text=text, **slots)
    assert routing.agent_question(it) == "sales_by_hour", (text, key)


@pytest.mark.parametrize(
    "text, key",
    [
        ("chi phí chiến dịch theo giờ", "cost_ads_campaign"),  # no campaign split by hour
        ("số đơn hủy theo giờ", None),  # cancelled orders are not in the hour table
        ("hoàn tiền theo giờ", None),
        ("CTR quảng cáo theo giờ", "ctr_ads"),
        ("doanh thu livestream theo giờ", "gmv"),
        ("doanh thu video theo giờ", "gmv"),
    ],
)
def test_the_hour_table_does_not_answer_these_hour_questions(text: str, key: str | None) -> None:
    slots = {"metric_key": key} if key else {}
    it = intent(question_type="status", raw_text=text, **slots)
    assert routing.agent_question(it) is None, (text, key)


@pytest.mark.parametrize("text", ["số món mỗi đơn", "sản phẩm mỗi đơn", "giá 1 cái trung bình"])
def test_the_registry_names_near_the_new_phrasings_keep_their_route(text: str) -> None:
    assert routing.agent_question(intent(question_type="status", raw_text=text)) is None


def test_the_skipped_ads_days_are_counted_in_the_answer() -> None:
    """D715 / D710: a day whose placed rows hold only hour 00 is left out and the line says how
    many."""
    ads = {"hours": [{"hour": 19, "orders": 1, "gmv": 1, "cost": 1}], "days": 1, "days_skipped": 2}
    read = _read("sales_by_hour", ({"hour": 19, "orders": 1, "units": 1, "gmv": 1},), {"orders": 1})
    read = AgentRead(read.kind, read.window, read.scope, read.rows, read.totals, ads, read.last_day)
    notes = lookup._ads_notes(read, "shopee")
    assert notes[-1] == "Bỏ 2 ngày quảng cáo chưa có số liệu theo từng giờ."


def test_decide_answers_by_code_with_the_named_window_or_asks() -> None:
    it = intent(question_type="status", raw_text="Đơn theo giờ?", time_phrase="last 7 days")
    dec = routing.decide(it, ans())
    assert (dec["outcome"], dec["mode"], dec["lookup"]) == ("go", "lookup", "sales_by_hour")
    assert dec["window"] and dec["scope"] == "shop"
    none = routing.decide({**it, "time_phrase": None}, ans())
    assert none["outcome"] == "needs_choice" and none["lookup"] == "sales_by_hour"
    prod = routing.decide(
        {**it, "product_phrase": "áo thun A", "raw_text": "mua kèm áo thun A"}, ans()
    )
    assert prod["lookup"] == "product_pairs" and prod["scope"] == "product"
    basket = routing.decide(
        {**it, "product_phrase": "áo thun A", "raw_text": "giỏ hàng nào"}, ans()
    )
    assert basket["lookup"] == "basket_mix" and basket["scope"] == "shop"


# ------------------------------------------------------------------ the tool loop entry


def _read(kind: str, rows: tuple[dict[str, Any], ...], totals: dict[str, Any]) -> AgentRead:
    scope = ReadScope(uuid.uuid4(), Platform.shopee, None)
    return AgentRead(kind, WINDOW, scope, rows, totals, last_day=AS_OF if rows else None)


class AgentFake(FakeData):
    def __init__(self, read: AgentRead):
        super().__init__(shop_rows(AS_OF, AS_OF, gmv=1.0, orders=1.0))
        self.read = read

    async def agent_read(self, kind: str, a: date, b: date, item: str | None = None) -> AgentRead:
        self.calls.append(f"agent_read:{kind}:{item}")
        return self.read


async def test_the_tool_loop_has_one_agent_tool_with_the_five_kinds() -> None:
    names = [t["name"] for t in tool_loop.tools()]
    assert metric_tools.AGENT_TOOL_NAME in names and "sql_query" not in names
    schema = metric_tools.agent_tool_schema()
    assert schema["input_schema"]["properties"]["kind"]["enum"] == list(gold_reads.AGENT_KINDS)
    assert "Số đơn theo tổ hợp sản phẩm" in schema["description"]


async def test_the_agent_tool_answers_with_the_same_text_and_refuses_a_gap() -> None:
    rows = ({"hour": 19, "orders": 4, "units": 5, "gmv": Decimal(90_000)},)
    data = AgentFake(_read("sales_by_hour", rows, {"orders": 4, "channels": None}))
    sent: list[dict[str, Any]] = []

    async def emit(e: dict[str, Any]) -> None:
        sent.append(e)

    args = {"kind": "sales_by_hour", "start": "2026-11-01", "end": "2026-11-07"}
    got = await metric_tools.run_agent_tool(data, args, AS_OF, emit)
    assert sent and sent[0]["title_vi"] == "Đơn theo giờ"
    assert "19:00–19:59 · 4 đơn" in got["text_vi"] and "Số liệu đến hết 08/11" in got["text_vi"]
    assert labels.AGENT_BASIS_VI in got["text_vi"]
    late = await metric_tools.run_agent_tool(data, {**args, "end": "2026-12-30"}, AS_OF, emit)
    assert late["no_data"] is True and len(sent) == 1
    empty = AgentFake(_read("sales_by_hour", (), {"orders": None}))
    gap = await metric_tools.run_agent_tool(empty, args, AS_OF, emit)
    assert gap["no_data"] and gap["refusal_vi"] == "Chưa có dữ liệu Đơn theo giờ cho kỳ này."
    bad = await metric_tools.run_agent_tool(data, {**args, "kind": "sql_query"}, AS_OF, emit)
    assert "error" in bad


# ------------------------------------------------------------------ G4-R5, R8, R9


SERVICE = Path(gold_reads.__file__).parent


def test_no_view_no_sql_query_no_role_change() -> None:
    """G4-R5 (D670): typed reads only; nothing here creates a view, opens free SQL or grants."""
    for name in ("gold_reads.py", "lookup.py", "metric_tools.py", "labels.py"):
        src = (SERVICE / name).read_text(encoding="utf-8")
        assert not re.search(r"create\s+(or\s+replace\s+)?view|\bgrant\b|create\s+role", src, re.I)
        assert "sql_query" not in src
    reads = (SERVICE / "gold_reads.py").read_text(encoding="utf-8")
    assert not re.search(r"\btext\(|\.execute\(\s*[\"']", reads)  # no free SQL string


def test_every_answer_text_is_an_exact_pinned_string() -> None:
    """The texts the owner approved (D700 and the basis): a change shows here first."""
    assert {k: v[0] for k, v in labels.AGENT_NAMES_VI.items()} == {
        "basket_orders": "Đơn theo giỏ",
        "band_orders": "Đơn theo mức giá trị",
        "band_multi_product_orders": "Đơn nhiều SP",
        "pair_orders": "Mua kèm",
        "hour_orders": "Đơn theo giờ",
        "pack_single_units": "Số lẻ đã bán",
        "orders_at_or_above": "Đơn từ ngưỡng",
    }
    assert labels.AGENT_BASIS_VI == (
        "Cách tính: đơn đã thanh toán, không gồm đơn hủy hoặc hoàn/trả; tổng có thể thấp hơn GMV "
        "của shop vì GMV giữ cả đơn hủy sau khi thanh toán."
    )


async def test_existing_kinds_still_read_the_shop_rows() -> None:
    """G4-R8: an existing kind reads `shop_daily` as before; an agent kind does not."""
    data = AgentFake(_read("sales_by_hour", (), {"orders": None}))
    data.shop = shop_rows(AS_OF - timedelta(days=20), AS_OF, gmv=100.0, orders=2.0)
    await lookup.run_lookup(data, L, "metric_total", "gmv", "last_7d_vs_prev_7d", AS_OF)
    assert "shop_daily:None" in data.calls
    data.calls.clear()
    await lookup.run_lookup(data, L, "sales_by_hour", "gmv", "last_7d_vs_prev_7d", AS_OF)
    assert "shop_daily:None" not in data.calls
    assert "agent_read:sales_by_hour:None" in data.calls


# --------------------------------------------------------- routing never takes a registry name


def _registry_names() -> list[tuple[str, str]]:
    from juli_backend.services.metrics.registry import METRICS

    out: list[tuple[str, str]] = []
    for mid, d in METRICS.items():
        for name in (d.label_vi, d.short_vi, *d.aliases_vi):
            if name:
                out.append((mid, name))
    return out


def test_no_registry_name_or_alias_routes_to_an_agent_kind() -> None:
    names = _registry_names()
    assert len(names) > 100
    taken = []
    for mid, name in names:
        for slots in (
            {"raw_text": name},
            {"metric_key": mid, "metric_phrase": name, "raw_text": f"{name} 7 ngày qua"},
        ):
            it = intent(question_type="status", time_phrase="last 7 days", **slots)
            if routing.agent_question(it) is not None:
                taken.append((mid, name, routing.agent_question(it)))
    assert taken == []


@pytest.mark.parametrize(
    "text",
    [
        "giỏ hàng tăng thêm để hoà vốn",
        "giá trị đơn hàng theo tuần",
        "doanh thu flash sale khung giờ 12h",
        "số giỏ hàng 7 ngày qua",
        "bán được bao nhiêu cái, giá 1 cái trung bình",
    ],
)
def test_the_reported_texts_keep_their_old_route(text: str) -> None:
    it = intent(question_type="status", raw_text=text, time_phrase="last 7 days")
    assert routing.agent_question(it) is None


async def test_the_tool_refusal_names_the_question_in_vietnamese_not_the_kind_id() -> None:
    data = AgentFake(_read("sales_by_hour", (), {"orders": None}))

    async def emit(e: dict[str, Any]) -> None:
        raise AssertionError("a refusal emits no card")

    args = {"kind": "sales_by_hour", "start": "2026-11-01", "end": "2026-12-30"}
    late = await metric_tools.run_agent_tool(data, args, AS_OF, emit)
    assert late["refusal_vi"] == "Juli chưa có số liệu Đơn theo giờ cho 01/11 – 30/12."
    assert "sales_by_hour" not in late["refusal_vi"]


def test_the_basis_is_written_once_and_the_names_come_from_the_registry() -> None:
    from juli_backend.services.metrics.registry import AGENT_TABLE_METRICS

    assert (
        labels.AGENT_NAMES_VI["orders_at_or_above"][1]
        == AGENT_TABLE_METRICS["orders_at_or_above"].label_vi
    )
    assert gold_reads.__doc__ is not None and labels.AGENT_BASIS_VI not in gold_reads.__doc__
    assert set(AGENT_TABLE_METRICS) == {
        "orders_at_or_above",
        "multi_product_share",
        "price_per_pack_unit",
    }
    for m in AGENT_TABLE_METRICS.values():
        assert m.label_vi and m.sources  # a catalogue entry: label, source, unit, rounding
