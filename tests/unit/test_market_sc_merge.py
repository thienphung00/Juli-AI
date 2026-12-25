"""SCA-M1 (spec G-1221-sc-advisor v1 C10 / C13 / M1; D671): Cạnh Tranh merged into market gold.

The chain step ``market`` (one writer, ``features/market/services/market_gold.py``) also reads the
two SHARED Cạnh Tranh tables (``sc_competitor_products``, ``sc_competitor_facts``), never the
per-shop ``sc_competitor_matches``. On the unit substrate (SQLite ``session``: no roles, no RLS,
no advisory lock; the Postgres proof is ``tests/integration/test_market_gold_pg.py``):

- A1: an item in Cạnh Tranh and on the day's I2 cards is one listing / one seller: the I2 card's
  shop type, brand, price and keyword rank win; the seller is tagged ``"source": "both"``;
- A2: an SC-only item is its own group: no brand, no category (left out of the band, counted),
  price in VND through ``core.money.micro_to_vnd``, ``sold_monthly`` NULL, a range or a NULL
  price never errors;
- A3: two shops with different matches give identical gold; the step's code names no per-shop
  Cạnh Tranh table;
- A4: rerun writes nothing; new facts rebuild their read day once;
- A5: a shop with no seeds and the market switch off still merges the SC rows;
- A6: I2-only days are byte-equal to the gold the tip built before this change (golden digest).

Fixtures go through the SCA-B1 ingest function ``services.ingest.sc_advisor.store_competing``.
Every keyword, title, id and price is invented.
"""

from __future__ import annotations

import hashlib
import inspect
import json
import logging
from datetime import date, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy import select

from juli_backend.core.money import micro_to_vnd
from juli_backend.features.market.models.market import MarketProductGroup
from juli_backend.features.market.services import market_gold
from juli_backend.repositories import sc_advisor as sc_repo
from juli_backend.services.ingest import market as ingest_market
from juli_backend.services.ingest.sc_advisor import store_competing
from juli_backend.services.ingest.schemas import ShopeeScCompetingProductRow
from tests.unit.test_shop_chain_market_step import (
    BRAND,
    CAPTURED,
    DAY,
    GOLD_MODELS,
    KW_A,
    KW_B,
    _add,
    _card,
    _count,
    _day_cards,
    _gold,
    _run,
    _seed,
    _shop,
)

REPO = Path(__file__).resolve().parents[2]
#: sha256 of the gold rows (``_gold`` JSON, sorted keys) the deploy tip ``a048597e4`` built for
#: the I3 fixture below, captured BEFORE this change: I2-only days must not move (A6).
I2_ONLY_GOLDEN = "9bf549887819d555ce1465051c3112ead3245967b25658e47d52cf430b972c69"
#: the facts are posted an hour after the cards were collected (naive UTC, as the ingest stores)
SC_POSTED = CAPTURED + timedelta(hours=1)
MICRO = 100_000


@pytest.fixture(autouse=True)
def _market_switch(monkeypatch):
    monkeypatch.setenv(ingest_market.ENV_FLAG, "1")
    monkeypatch.delenv(ingest_market.ENV_SHOPS, raising=False)


def _match(shop: str, item: str, **over: Any) -> ShopeeScCompetingProductRow:
    values: dict[str, Any] = {
        "own_itemid": "1001",
        "shopid": shop,
        "itemid": item,
        "title": f"Sản phẩm tương tự mẫu {item}",
        "image": f"abcdef{item}",
        "price": 45_000 * MICRO,
        "price_min": 45_000 * MICRO,
        "price_max": 45_000 * MICRO,
        "units_sold": 120,
    }
    values.update(over)
    return ShopeeScCompetingProductRow(**values)


async def _post(
    session, shop, rows: list[ShopeeScCompetingProductRow], *, day: date = DAY, posted=SC_POSTED
) -> None:
    await store_competing(
        session,
        shop.id,
        rows,
        read_on=day,
        read_at=posted,
        source_version="0.3.53",
        now=posted,
    )
    await session.flush()


def _digest(gold: dict[str, list[dict[str, Any]]]) -> str:
    return hashlib.sha256(json.dumps(gold, default=str, sort_keys=True).encode()).hexdigest()


async def _groups(session, day: date = DAY) -> list[dict[str, Any]]:
    return [g for g in (await _gold(session))["market_product_groups"] if g["day"] == day]


def _seller_of(groups: list[dict[str, Any]], shop_id: str) -> tuple[dict[str, Any], dict]:
    for group in groups:
        for seller in group["sellers"]:
            if seller["shop_id"] == shop_id:
                return group, seller
    raise AssertionError(f"no seller {shop_id}")


# =========================================================================== micro_to_vnd (Q3)


def test_micro_to_vnd_divides_by_100000_exactly_and_keeps_none():
    assert micro_to_vnd(4_990_000_000) == Decimal("49900")
    assert micro_to_vnd(1_234_567) == Decimal("12.34567")
    assert micro_to_vnd(0) == Decimal("0")
    assert micro_to_vnd(None) is None


# =========================================================================== A1 (C13)


async def test_an_item_in_both_sources_is_one_seller_with_the_i2_values(session):
    shop = await _shop(session)
    await _seed(session, shop, KW_A)
    await _add(session, _day_cards())
    # the brand store's card (pos 1: item 9001, shop 5001, official, 52.000đ) is also matched
    await _post(session, shop, [_match("5001", "9001", price=60_000 * MICRO)])
    ctx = await _run(session, shop)
    assert ctx["market"]["days"] == [DAY.isoformat()]

    groups = await _groups(session)
    store, seller = _seller_of(groups, "5001")
    assert (store["brand"], store["net_size"]) == (BRAND, "750ml")
    assert seller == {
        "shop_id": "5001",
        "shop_type": "official",
        "items": ["9001"],
        "price": "52000.0000",
        "sold_monthly": "10.0000",
        "source": "both",
    }
    assert store["seller_count"] == 3 and store["listing_count"] == 3  # counted once
    (demand,) = (await _gold(session))["market_keyword_demand"]
    assert demand["listing_count"] == 5 and demand["group_count"] == 3
    ranked = {r["group_key"]: r["rank"] for r in demand["group_ranks"]}
    assert ranked[store["group_key"]] == 1  # the I2 keyword rank is still attached


async def test_an_sc_item_with_an_older_i2_listing_takes_its_shop_type_brand_and_category(
    session,
):
    shop = await _shop(session)
    await _seed(session, shop, KW_A)
    await _add(session, _day_cards())
    older = _card(
        KW_B,
        40,
        platform_item_id="8201",
        platform_shop_id="6201",
        brand="Brand Cũ",
        title="Nước rửa chén Brand Cũ 400ml",
        shop_type="official",
        extra={"is_ad": False, "category_path": ["300001", "300009"]},
        collected_at=CAPTURED - timedelta(days=3),
        created_at=CAPTURED - timedelta(days=3),
    )
    await _add(session, [older])
    await _post(session, shop, [_match("6201", "8201", title="tiêu đề khác", price=None)])
    await _run(session, shop)

    group, seller = _seller_of(await _groups(session), "6201")
    assert (group["brand"], group["category_leaf"], group["net_size"]) == (
        "Brand Cũ",
        "300009",
        "400ml",
    )
    assert group["keywords"] == []  # no search page of the day holds it
    assert seller["shop_type"] == "official" and seller["source"] == "sc"
    assert seller["price"] == "45000.0000"  # price NULL: the range's low end (price_min)
    bands = {b["category_leaf"]: b for b in (await _gold(session))["market_category_bands"]}
    assert bands["300009"]["group_count"] == 1


# =========================================================================== A2


async def test_an_sc_only_item_is_its_own_group_in_vnd_with_no_brand_category_or_month(session):
    shop = await _shop(session)
    await _seed(session, shop, KW_A)
    await _add(session, _day_cards())
    await _post(
        session,
        shop,
        [
            _match("6101", "8101", price_max=55_000 * MICRO),  # a range: min < max
            _match("6102", "8102", price=None, price_min=30_000 * MICRO, price_max=None),
            _match(
                "6103",
                "8103",
                title=None,
                image=None,
                price=None,
                price_min=None,
                price_max=None,
                units_sold=None,
            ),  # fmt: skip
        ],
    )
    ctx = await _run(session, shop)
    assert ctx["market"]["no_category"] == 4  # the B9 card's group + three SC-only groups

    groups = await _groups(session)
    ranged, seller = _seller_of(groups, "6101")
    assert ranged["brand"] is None and ranged["category_leaf"] is None
    assert ranged["keywords"] == [] and ranged["sold_monthly"] is None
    assert ranged["price"] == Decimal("45000")  # shown price, never the range's average
    assert seller == {
        "shop_id": "6101",
        "shop_type": None,
        "items": ["8101"],
        "price": "45000.0000",
        "sold_monthly": None,
        "source": "sc",
    }
    low, _ = _seller_of(groups, "6102")
    assert low["price"] == Decimal("30000")
    empty, empty_seller = _seller_of(groups, "6103")
    assert empty["price"] is None and empty_seller["price"] is None  # kept, never dropped
    assert all("units_sold" not in json.dumps(g["sellers"]) for g in groups)  # Q4

    (band,) = (await _gold(session))["market_category_bands"]
    assert (band["category_leaf"], band["group_count"]) == ("300003", 2)  # SC-only: left out
    (demand,) = (await _gold(session))["market_keyword_demand"]
    assert (demand["listing_count"], demand["group_count"]) == (5, 3)  # no keyword for SC


# =========================================================================== A3 (D568)


async def test_two_shops_with_different_matches_give_identical_gold(session):
    shop_a, shop_b = await _shop(session), await _shop(session)
    await _post(session, shop_a, [_match("6301", "8301", own_itemid="1001")])
    await _post(session, shop_b, [_match("6302", "8302", own_itemid="2002", price=None)])

    await _run(session, shop_a)
    by_a = await _gold(session)
    assert {s["shop_id"] for g in by_a["market_product_groups"] for s in g["sellers"]} == {
        "6301",
        "6302",
    }
    assert (await _run(session, shop_b))["market"]["skipped"] is True  # A built the day

    for model in GOLD_MODELS:
        await session.execute(model.__table__.delete())
    await _run(session, shop_b)
    assert await _gold(session) == by_a


def test_the_step_code_names_no_per_shop_competitor_table():
    sources = {
        "market_gold": inspect.getsource(market_gold),
        "ScCompetitorsRepo readers": "\n".join(
            inspect.getsource(getattr(sc_repo.ScCompetitorsRepo, name))
            for name in ("fact_read_days", "newest_facts")
        ),
        "_market": (REPO / "backend/src/juli_backend/jobs/shop_chain.py")
        .read_text("utf-8")
        .split("async def _market(")[1]
        .split("\nasync def ")[0],
    }
    for name, text in sources.items():
        for banned in ("ScCompetitorMatch", "sc_competitor_matches", "ScKeywordSnapshot"):
            assert banned not in text, (name, banned)
    assert "newest_facts" in sources["market_gold"]  # the guard reads the code that reads SC


# =========================================================================== A4 (D602, Q6)


async def test_a_rerun_writes_nothing_and_new_facts_rebuild_their_read_day_once(session, caplog):
    shop = await _shop(session)
    await _post(session, shop, [_match("6401", "8401")])
    first = await _run(session, shop)
    assert first["market"]["days"] == [DAY.isoformat()]
    gold = await _gold(session)
    built = sorted((await session.execute(select(MarketProductGroup.built_at))).scalars())

    caplog.set_level(logging.INFO)
    rerun = await _run(session, shop)
    assert rerun["market"]["skipped"] is True
    assert await _gold(session) == gold
    assert sorted((await session.execute(select(MarketProductGroup.built_at))).scalars()) == built

    later = DAY + timedelta(days=1)  # today (VN) at the chain's NOW
    await _post(
        session,
        shop,
        [_match("6402", "8402")],
        day=later,
        posted=SC_POSTED + timedelta(days=1),
    )
    again = await _run(session, shop)
    assert again["market"]["days"] == [later.isoformat()]  # the read day only
    assert [g for g in (await _gold(session))["market_product_groups"] if g["day"] == DAY] == [
        g for g in gold["market_product_groups"]
    ]
    # the later day's window (7 days up to it) also holds the earlier read
    assert {s["shop_id"] for g in await _groups(session, later) for s in g["sellers"]} == {
        "6401",
        "6402",
    }
    assert (await _run(session, shop))["market"]["skipped"] is True


async def test_a_new_item_read_later_the_same_day_rebuilds_that_day_in_place(session):
    shop = await _shop(session)
    await _post(session, shop, [_match("6501", "8501")])
    await _run(session, shop)
    await _post(
        session,
        shop,
        [_match("6502", "8502", own_itemid="1002")],
        posted=SC_POSTED + timedelta(hours=2),
    )
    ctx = await _run(session, shop)
    assert ctx["market"]["days"] == [DAY.isoformat()]
    assert await _count(session, MarketProductGroup) == 2


# =========================================================================== A5 (C10)


async def test_a_shop_with_no_seeds_and_the_market_switch_off_still_merges(session, monkeypatch):
    monkeypatch.setenv(ingest_market.ENV_FLAG, "0")
    shop = await _shop(session)
    assert ingest_market.enabled(shop.id) is False
    await _post(session, shop, [_match("6601", "8601")])
    ctx = await _run(session, shop)
    assert ctx["market"]["days"] == [DAY.isoformat()]
    (group,) = await _groups(session)
    assert [s["shop_id"] for s in group["sellers"]] == ["6601"]


async def test_a_seeded_shop_with_the_market_switch_off_and_no_listings_merges(
    session, monkeypatch
):
    monkeypatch.setenv(ingest_market.ENV_FLAG, "0")
    shop = await _shop(session)
    await _seed(session, shop, KW_A)
    await _post(session, shop, [_match("6701", "8701")])
    ctx = await _run(session, shop)
    assert ctx["market"]["days"] == [DAY.isoformat()]
    assert await _count(session, MarketProductGroup) == 1
    assert (await _gold(session))["market_keyword_demand"] == []  # no search rows needed


# =========================================================================== A6 (G-REAL)


async def test_an_i2_only_day_is_byte_equal_to_the_gold_built_before_the_merge(session):
    shop = await _shop(session)
    await _seed(session, shop, KW_A)
    await _add(session, [*_day_cards(KW_A), *_day_cards(KW_B, start=11)])
    await _run(session, shop)
    assert _digest(await _gold(session)) == I2_ONLY_GOLDEN


async def test_facts_outside_the_seven_day_window_leave_the_i2_day_unchanged(session):
    shop = await _shop(session)
    await _seed(session, shop, KW_A)
    await _add(session, [*_day_cards(KW_A), *_day_cards(KW_B, start=11)])
    old = DAY - timedelta(days=7)  # the window of DAY is DAY-6 .. DAY
    await _post(session, shop, [_match("6801", "8801")], day=old, posted=SC_POSTED - timedelta(7))
    ctx = await _run(session, shop)
    assert ctx["market"]["days"] == [old.isoformat(), DAY.isoformat()]
    gold = await _gold(session)
    only_day = {t: [r for r in rows if r["day"] == DAY] for t, rows in gold.items()}
    assert _digest(only_day) == I2_ONLY_GOLDEN
    (old_group,) = [g for g in gold["market_product_groups"] if g["day"] == old]
    assert old_group["sellers"][0]["shop_id"] == "6801"
