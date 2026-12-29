"""SCA-U1 (spec G-1221-sc-advisor v1 C14; D671 Q1, Q2, Q4, Q5): the market price block counts the
Cạnh Tranh matches of the own product as extra cards of the same per-unit pool.

- a match enters the pool with its stored price (micro-units -> VND, ``core.money``), the same
  unit filter, no word-similarity filter (Shopee matched it), and is dropped when the pool
  already holds its item id or its gold product group (U1-A2);
- a search-only product gives exactly the payload it gave before (golden, U1-A3);
- a missing price or sold stays ``None`` (dash), never 0 (U1-A4); the seller sees aggregates
  only (U1-A5); the sample shop's matches reach the Demo route with no Shopee call (U1-A6);
- the reads are counted (U1-A7), Chat answers the same numbers (U1-A8), and another shop's
  matches never appear (U1-A9; the RLS half is ``tests/integration/test_market_price_sc_pg.py``).

SQLite. Every id, title and price is invented.
"""

from __future__ import annotations

import hashlib
import inspect
import json
import uuid
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from typing import Any

import httpx
import pytest
from sqlalchemy import delete
from sqlalchemy.ext.asyncio import async_sessionmaker

from juli_backend.core.ops_access import OpsRoleMissing
from juli_backend.features.market.facade import (
    CompetitorPinsRepo,
    MarketGroupsReadRepo,
    MarketProductGroup,
)
from juli_backend.integrations.shopee.client import ShopeeClient
from juli_backend.models.sc_advisor import ScReadLog
from juli_backend.models.shop_keywords import ShopKeywordSeed
from juli_backend.repositories.sc_advisor import (
    ScCompetitorMatchesRepo,
    ScCompetitorsRepo,
    ScReadLogRepo,
)
from juli_backend.services.analytics_agent.data_service import ServiceData
from juli_backend.services.ingest.sc_advisor import COMPETING, store_competing
from juli_backend.services.ingest.schemas import ShopeeScCompetingProductRow
from juli_backend.services.shopee_builder import market_price as mp
from tests.domains.market_forecast.test_shopee_market_price import (
    CAPTURED,
    KW,
    TODAY,
    _capture,
    _cards,
    _compute,
    _forbidden_keys,
)
from tests.support.api import authenticate, build_app, client_for
from tests.support.shopee_reco import AS_OF, seed_reco_shop
from tests.support.sql_counter import SqlCounter

MICRO = 100_000
READ_ON = date(2026, 11, 4)  # the Cạnh Tranh read: one day after the search capture
NOW = datetime(2026, 11, 5, 3, 0)  # 10:00 VN on TODAY


def _sc(
    item: str,
    title: str | None,
    price: int | None,
    *,
    rank: int = 1,
    price_min: int | None = None,
    price_max: int | None = None,
    units_sold: int | None = 50,
    read_on: date = READ_ON,
) -> mp.CompetitorCard:
    def vnd(v: int | None) -> Decimal | None:
        return None if v is None else Decimal(v)

    return mp.CompetitorCard(
        item_id=item,
        shop_id="88" + item[-2:],
        title=title,
        price=vnd(price),
        price_min=vnd(price_min),
        price_max=vnd(price_max),
        units_sold=units_sold,
        rank=rank,
        read_on=read_on,
    )


# ------------------------------------------------------------------ U1-A3 golden (search only)

#: sha256 of the payloads on the base commit (cd7bd05ff), before any SCA-U1 edit.
GOLDEN_COMPUTE = "1ff1a2d78e8e88a103c13a8da442d6db741f781c6fbe289623fe62648e7f8053"
GOLDEN_SERVICE = "f063b5d594f7b0d052cc8b4e048729cda8da3c80ea510515f9b256db6ceef750"


#: Keys the pins batch (D735, D737) adds to a pool card (exact names; the keyword row's n_ads is
#: stripped in _digest); everything else of a search-only payload stays byte-equal to the base.
_NEW_CARD_KEYS = ("why", "collected_on", "keyword")


def _strip_pins_keys(value: Any) -> Any:
    if isinstance(value, dict):
        out = {k: _strip_pins_keys(v) for k, v in value.items()}
        if "item_id" in out and "price_per_unit" in out and "position" in out:  # a pool card
            out = {k: v for k, v in out.items() if k not in _NEW_CARD_KEYS}
        return out
    if isinstance(value, list):
        return [_strip_pins_keys(v) for v in value]
    return value


def _digest(payloads: list[Any]) -> str:
    """The base-commit digest of the payloads without the D699 flag, which a search-only
    payload must carry as False, and without each keyword row's ad count (S1 2026-12-27; its
    value is pinned in test_shopee_market_price.py): the two keys added since the base."""
    plain = []
    for payload in payloads:
        if isinstance(payload, dict) and "competitors_counted" in payload:
            assert payload["competitors_counted"] is False
            payload = {k: v for k, v in payload.items() if k != "competitors_counted"}
        if isinstance(payload, dict) and payload.get("keywords"):
            rows = []
            for row in payload["keywords"]:
                assert 0 <= row["n_ads"] <= row["n_cards"]
                rows.append({k: v for k, v in row.items() if k != "n_ads"})
            payload = {**payload, "keywords": rows}
        plain.append(payload)
    text = json.dumps(_strip_pins_keys(plain), ensure_ascii=False, default=str)
    return hashlib.sha256(text.encode()).hexdigest()


def _search_only_payloads() -> list[dict[str, Any]]:
    cards = _cards()
    return [
        _compute(),
        _compute(
            variation_rows=[{"variation_id": "", "selling_price": 250_000, "pack_count": 3}],
            draft_price=240_000,
        ),  # fmt: skip
        _compute(today=date(2026, 11, 20)),
        _compute(keywords=[]),
        _compute(captures={}),
        _compute(cards=cards[:2]),
        _compute(closest=False),
        _compute(
            keywords=[KW, "rửa chén"],
            captures={KW: (CAPTURED, cards), "rửa chén": (datetime(2026, 10, 1), cards[:3])},
        ),
    ]


def test_u1_a3_a_search_only_compute_is_byte_equal_to_before():
    assert _digest(_search_only_payloads()) == GOLDEN_COMPUTE


def test_the_golden_strip_drops_only_the_ad_count_key():
    """The strip is the exact key ``n_ads``: its value may change, any other field of the same
    keyword row still breaks the digest (a strip must not loosen the guard)."""
    payloads = _search_only_payloads()
    rows = payloads[0]["keywords"]
    assert rows and "n_ads" in rows[0]
    rows[0]["n_ads"] = rows[0]["n_cards"]
    assert _digest(payloads) == GOLDEN_COMPUTE
    for key in [k for k in rows[0] if k != "n_ads"]:
        changed = _search_only_payloads()
        row = changed[0]["keywords"][0]
        row[key] = (row[key] + 1) if isinstance(row[key], int) else f"{row[key]}x"
        assert _digest(changed) != GOLDEN_COMPUTE, key
    extra = _search_only_payloads()
    extra[0]["keywords"][0]["n_ads_shown"] = 0  # a look-alike key is not stripped
    assert _digest(extra) != GOLDEN_COMPUTE


@pytest.fixture
async def reco(session):
    seeded = await seed_reco_shop(session)
    session.add(
        ShopKeywordSeed(
            id=uuid.uuid4(),
            shop_id=seeded.shop_id,
            platform="shopee",
            keyword=KW,
            pattern="common_phrase",
            item_ids=["1002"],
            role="chinh",
            item_scope="1002",
        )
    )
    await session.commit()
    return seeded


async def _service(session, shop_id, *, closest: bool = True, item: str = "1002") -> dict:
    return await mp.market_price(
        session,
        shop_id,
        item,
        variation_id=None,
        draft_price=70_000,
        as_of=AS_OF,
        now=NOW,
        closest=closest,
    )


async def test_u1_a3_a_search_only_service_payload_is_byte_equal_to_before(session, reco):
    before = await _service(session, reco.shop_id)  # no capture: no_capture
    await _capture(session)
    full = await _service(session, reco.shop_id)
    lite = await _service(session, reco.shop_id, closest=False)
    payloads = [before, full, mp.seller_view(full), lite, mp.seller_view(lite)]
    assert _digest(payloads) == GOLDEN_SERVICE


# ------------------------------------------------------------------ the pool (pure)


def _ml_matches() -> list[mp.CompetitorCard]:
    return [
        _sc("8801001", "Nước rửa chén sả chanh 500ml", 70_000, rank=1, units_sold=120),
        # a range with no shown price: the per-unit price uses the low end; sold not given
        _sc(
            "8801002",
            "Nước rửa chén 1 lít",
            None,
            rank=2,
            price_min=150_000,
            price_max=170_000,
            units_sold=None,
        ),  # fmt: skip
    ]


def test_u1_a1_matches_join_the_pool_with_the_same_statistics():
    out = _compute(competitors=_ml_matches())
    market = out["market"]
    # search 80 000, 90 000, 80 000, 100 000 + Cạnh Tranh 70 000 and 75 000 (per 500 ml)
    assert market["n_similar"] == 6
    assert (market["median"], market["p25"], market["p75"]) == (80_000, 76_250, 87_500)
    assert market["average"] == 82_500 and market["position"] == "above_p75"
    sc = [c for c in out["closest"] if c.get("source") == "sc"]
    assert [c["item_id"] for c in out["closest"][:2]] == ["8801001", "8801002"]  # rank first
    assert sc[0] | {"similarity": None} == {
        "item_id": "8801001",
        "shop_title": None,
        "price": 70_000.0,
        "price_min": None,
        "name": "Nước rửa chén sả chanh 500ml",
        "shop_name": None,
        "price_max": None,
        "pack_count": 1,
        "quantity": 500.0,
        "price_per_unit": 70_000,
        "sold_monthly": None,
        "sold_lifetime": None,
        "position": 1,
        "is_ad": False,
        "similarity": None,
        "units_sold": 120,
        "source": "sc",
        "why": None,  # not a search card: neither top nor pin
        "collected_on": "2026-11-04",  # the read day of the match
    }
    ranged = sc[1]
    assert ranged["price"] is None and ranged["units_sold"] is None  # dash, never 0
    assert (ranged["price_min"], ranged["price_max"], ranged["price_per_unit"]) == (
        150_000.0,
        170_000.0,
        75_000,
    )
    assert all("source" not in c for c in out["closest"] if c not in sc)
    assert out["note"] == mp.NOTE_SC and out["competitors_counted"] is True
    # the search rows keep the page-1 numbers; Cạnh Tranh adds no keyword row
    assert [k["n_similar"] for k in out["keywords"]] == [4]


def test_the_cạnh_tranh_note_is_the_owners_text():
    # owner D691: the clause after the semicolon is dropped for the Cạnh Tranh note only
    assert mp.NOTE_SC == (
        "Giá các gian hàng khác trên trang 1 kết quả tìm kiếm công khai và trong mục Sản phẩm "
        "cạnh tranh của Shopee, quy về cùng đơn vị."
    )
    assert mp.NOTE.endswith("chỉ là bối cảnh, không phải căn cứ tạo thẻ giá.")


def test_u1_a1_the_newest_read_of_any_source_dates_the_block():
    out = _compute(competitors=_ml_matches())
    assert out["collected_on"] == "2026-11-04" and out["age_days"] == 1
    older = _compute(competitors=[_sc("8801001", "Nước rửa chén 500ml", 70_000,
                                      read_on=date(2026, 11, 1))])  # fmt: skip
    assert older["collected_on"] == "2026-11-03"  # the capture is newer


def test_u1_a2_an_item_already_in_the_pool_is_counted_once():
    dup = _sc("7001", "Nước rửa chén hương chanh 500ml", 60_000)  # page-1 card 7001
    out = _compute(competitors=[dup])
    assert out["market"]["n_similar"] == 4 and out["market"]["median"] == 85_000
    assert out["note"] == mp.NOTE


def test_u1_a2_an_item_of_a_product_group_already_in_the_pool_is_dropped():
    same_product = _sc("8801003", "Nước rửa chén 500ml chính hãng", 60_000, rank=1)
    twin = _sc("8801004", "Nước rửa chén 500ml", 61_000, rank=2)
    other = _sc("8801005", "Nước rửa chén 500ml", 62_000, rank=3)
    groups = {
        "7002": frozenset({"g-dish"}),
        "8801003": frozenset({"g-dish"}),  # same group as page-1 card 7002
        "8801004": frozenset({"g-twin"}),
        "8801005": frozenset({"g-twin"}),  # same group as the better-ranked match 8801004
    }
    out = _compute(competitors=[same_product, twin, other], groups=groups)
    ids = {c["item_id"] for c in out["closest"]}
    assert out["market"]["n_similar"] == 5
    assert "8801004" in ids and not ids & {"8801003", "8801005"}


def test_u1_a2_three_matches_and_no_search_data_make_the_block_available():
    matches = [
        _sc("8801001", "Nước rửa chén 500ml", 70_000, rank=1),
        _sc("8801002", "Nước rửa chén 500ml", 80_000, rank=2),
        _sc("8801003", "Nước rửa chén 1 lít", 180_000, rank=3),  # 90 000 per 500 ml
    ]
    for args in ({"keywords": []}, {"captures": {}}):
        out = _compute(competitors=matches, **args)
        assert out["available"] is True and out["reason"] is None
        assert out["market"]["n_similar"] == 3 and out["market"]["median"] == 80_000
        assert out["keyword"] is None and out["keywords"] == []
        assert out["collected_on"] == "2026-11-04" and out["unit"]["key"] == "ml"
    two = _compute(competitors=matches[:2], keywords=[])
    assert two["available"] is False and two["reason"] == "no_similar"
    assert two["n_similar"] == 2 and two["market"] is None and two["note"] == mp.NOTE_SC


def test_u1_a4_no_match_keeps_todays_absent_states():
    assert _compute(keywords=[], competitors=[])["reason"] == "no_keyword"
    assert _compute(captures={}, competitors=[])["reason"] == "no_capture"


def test_u1_a4_a_match_without_any_price_or_another_unit_is_not_counted():
    out = _compute(
        keywords=[],
        competitors=[
            _sc("8801001", "Nước rửa chén 500ml", None, rank=1),  # no price at all
            _sc("8801002", "Nước rửa chén 500ml", 0, rank=2),  # 0 is no price
            _sc("8801003", "Găng tay cao su hộp 100 cái", 50_000, rank=3),  # another unit
            _sc("8801004", None, 70_000, rank=4),  # no title: unit "item", not "ml"
        ],
    )
    # nothing counted: exactly the search-only payload (no keyword), not a "no_similar"
    assert out == _compute(keywords=[], competitors=[])
    assert out["reason"] == "no_keyword" and out["note"] == mp.NOTE


def test_an_uncounted_match_never_moves_the_date_or_the_reason():
    """A newer Cạnh Tranh read whose cards all drop must not make an old capture look fresh."""
    dropped = [_sc("8801003", "Găng tay cao su hộp 100 cái", 50_000, read_on=TODAY)]
    stale_day = TODAY + timedelta(days=30)
    assert _compute(competitors=dropped, today=stale_day) == _compute(today=stale_day)
    assert _compute(competitors=dropped, captures={}) == _compute(captures={})


def test_a_match_with_no_unit_counts_for_a_product_with_no_unit():
    name = "Găng tay cao su dày dặn không mùi"
    matches = [_sc(f"880100{n}", f"Sản phẩm tương tự {n}", 60_000 + n * 1_000, rank=n)
               for n in (1, 2, 3)]  # fmt: skip
    out = _compute(name=name, keywords=[], competitors=matches + [_sc("8801009", None, 99_000)])
    assert out["available"] is True and out["unit"]["key"] == "item"
    assert out["market"]["n_similar"] == 4  # the untitled match is an "item" too


def test_u1_a5_the_seller_view_carries_no_row_title_shop_or_competitor_id():
    out = mp.seller_view(_compute(competitors=_ml_matches()))
    assert _forbidden_keys(out) == set()
    text = json.dumps(out, ensure_ascii=False)
    for leak in ("8801001", "8801002", "sả chanh", "units_sold", "source", "88"):
        assert leak not in text.replace(str(out["market"]["median"]), ""), leak
    assert out["market"]["n_similar"] == 6 and out["note"] == mp.NOTE_SC


# ------------------------------------------------------------------ readers


async def _post(session, shop_id, rows, *, read_on=READ_ON, own="1002"):
    read_at = datetime.combine(read_on, datetime.min.time()) + timedelta(hours=2)
    await store_competing(
        session,
        shop_id,
        [ShopeeScCompetingProductRow(own_itemid=own, **r) for r in rows],
        read_on=read_on,
        read_at=read_at,
        source_version="0.3.53",
        now=read_at,
    )
    await session.commit()


def _match(item: str, title: str | None, price: int | None, **over: Any) -> dict[str, Any]:
    return {
        "shopid": "8800" + item[-2:],
        "itemid": item,
        "title": title,
        "image": None,
        "price": None if price is None else price * MICRO,
        "price_min": None,
        "price_max": None,
        "units_sold": 40,
    } | over


async def test_the_matches_reader_reads_the_newest_week_of_this_shop_only(session, reco):
    other = await seed_reco_shop(session)
    await _post(session, reco.shop_id, [_match("8801001", "A 500ml", 70_000)],
                read_on=date(2026, 10, 26))  # fmt: skip
    await _post(session, reco.shop_id, [_match("8801002", "B 500ml", 71_000),
                                        _match("8801003", "C 500ml", 72_000)])  # fmt: skip
    await _post(session, other.shop_id, [_match("8801009", "Z 500ml", 10_000)])
    rows = await ScCompetitorMatchesRepo(session).newest_week(reco.shop_id, "1002")
    assert [(r.competitor_item_id, r.rank, r.collected_on) for r in rows] == [
        ("8801002", 1, READ_ON),
        ("8801003", 2, READ_ON),
    ]
    assert await ScCompetitorMatchesRepo(session).newest_week(reco.shop_id, "1003") == []


async def test_the_facts_reader_takes_the_newest_fact_up_to_today_with_its_title(session, reco):
    await _post(session, reco.shop_id, [_match("8801001", "A 500ml", 70_000)],
                read_on=date(2026, 10, 26))  # fmt: skip
    await _post(session, reco.shop_id, [_match("8801001", None, 75_000, units_sold=None)])
    await _post(session, reco.shop_id, [_match("8801001", None, 99_000)],
                read_on=date(2026, 11, 20))  # fmt: skip
    facts = await ScCompetitorsRepo(session).newest_facts_for(
        [("880001", "8801001"), ("880009", "8801009")], until=TODAY
    )
    fact = facts[("880001", "8801001")]
    assert (fact.collected_on, fact.price, fact.units_sold, fact.title) == (
        READ_ON,
        75_000 * MICRO,
        None,
        "A 500ml",
    )
    assert ("880009", "8801009") not in facts
    assert await ScCompetitorsRepo(session).newest_facts_for([], until=TODAY) == {}


def _group(key: str, day: date, *items_per_seller: list[str]) -> MarketProductGroup:
    sellers = [
        {"shop_id": f"77{n}", "shop_type": None, "items": items, "price": None,
         "sold_monthly": None}
        for n, items in enumerate(items_per_seller)
    ]  # fmt: skip
    return MarketProductGroup(
        id=uuid.uuid4(),
        platform="shopee",
        day=day,
        group_key=key,
        model="m",
        pack_count=1,
        listing_count=sum(len(i) for i in items_per_seller),
        seller_count=len(sellers),
        sellers=sellers,
        keywords=[],
        input_created_max=NOW,
        built_at=NOW,
    )


async def test_the_gold_reader_maps_item_ids_to_their_group_keys(session):
    session.add_all(
        [
            _group("g-dish", TODAY, ["7002"], ["8801003", "8801004"]),
            _group("g-dish-sc", TODAY - timedelta(days=3), ["8801003"]),
            _group("g-old", TODAY - timedelta(days=40), ["7002"]),
            _group("g-other", TODAY, ["5555"]),
        ]
    )
    await session.commit()
    found = await MarketGroupsReadRepo(session).group_keys_by_item(
        ["7002", "8801003", "9999"], platform="shopee", since=TODAY - timedelta(days=35)
    )
    assert found == {"7002": frozenset({"g-dish"}), "8801003": frozenset({"g-dish", "g-dish-sc"})}
    assert (
        await MarketGroupsReadRepo(session).group_keys_by_item([], platform="shopee", since=TODAY)
        == {}
    )


# ------------------------------------------------------------------ the service and the routes


async def _stored_matches(session, shop_id, *, gold_day: date = TODAY - timedelta(days=2)) -> None:
    await _post(
        session,
        shop_id,
        [
            _match("8801001", "Nước rửa chén sả chanh 500ml", 70_000, units_sold=120),
            _match(
                "8801002",
                "Nước rửa chén 1 lít",
                None,
                price_min=150_000 * MICRO,
                price_max=170_000 * MICRO,
                units_sold=None,
            ),  # fmt: skip
            _match("7001", "Nước rửa chén hương chanh 500ml", 60_000),  # on page 1 already
            _match("8801003", "Nước rửa chén 500ml chính hãng", 60_000),  # 7002's group
            _match("8801004", "Găng tay cao su hộp 100 cái", 50_000),  # another unit
        ],
    )
    session.add(_group("g-dish", gold_day, ["7002"], ["8801003"]))
    await session.commit()


async def test_u1_a1_the_ops_payload_shows_the_stored_matches(session, reco):
    await _capture(session)
    await _stored_matches(session, reco.shop_id)
    out = await _service(session, reco.shop_id)
    assert out["available"] is True and out["market"]["n_similar"] == 6
    assert out["market"]["median"] == 80_000 and out["market"]["average"] == 82_500
    sc = {c["item_id"]: c for c in out["closest"] if c.get("source") == "sc"}
    assert set(sc) == {"8801001", "8801002"}
    assert (sc["8801001"]["price"], sc["8801001"]["units_sold"]) == (70_000.0, 120)
    assert (sc["8801002"]["price"], sc["8801002"]["price_min"], sc["8801002"]["units_sold"]) == (
        None,
        150_000.0,
        None,
    )
    assert out["collected_on"] == "2026-11-04" and out["note"] == mp.NOTE_SC
    assert out["reason_text"] is None


async def test_u1_a7_the_reads_are_stored_rows_counted_per_lookup(engine, session, reco):
    await _capture(session)

    def per_table(seen) -> dict[str, int]:
        tables = (
            "sc_competitor_matches",
            "sc_read_log",
            "sc_competitor_facts",
            "market_product_groups",
            "shop_competitor_pins",
        )
        return {t: sum(t in e for e in seen.events) for t in tables}

    counter = SqlCounter.attach(engine)
    try:
        with counter.measure() as search_only:
            await _service(session, reco.shop_id)
        await _stored_matches(session, reco.shop_id)
        with counter.measure() as with_matches:
            await _service(session, reco.shop_id)
    finally:
        counter.detach()
    # search only: the pins and the matches (one statement each); the shared tables hold the
    # groups (one read: the cut ranks by product group, P8), no facts, no read log
    assert per_table(search_only) == {
        "sc_competitor_matches": 1,
        "sc_read_log": 0,
        "sc_competitor_facts": 0,
        "market_product_groups": 1,
        "shop_competitor_pins": 1,
    }, search_only.describe()
    # with matches: matches, products + facts (one joined statement), groups
    assert per_table(with_matches) == {
        "sc_competitor_matches": 1,
        "sc_read_log": 1,
        "sc_competitor_facts": 1,
        "market_product_groups": 1,
        "shop_competitor_pins": 1,
    }, with_matches.describe()
    # only the read log and the facts are added: the groups read is the search part's own
    assert with_matches.statements - search_only.statements == 2, with_matches.describe()


async def test_p8_one_pins_read_and_one_group_read_per_call_with_a_pinned_earlier_card(
    engine, session, reco
):
    await _capture(session)
    await CompetitorPinsRepo(session).set_action(
        shop_id=reco.shop_id,
        platform="shopee",
        platform_shop_id="9001",
        platform_item_id=None,
        action="pin",
        set_by=None,
    )
    await session.commit()
    counter = SqlCounter.attach(engine)
    try:
        with counter.measure() as seen:
            out = await _service(session, reco.shop_id)
    finally:
        counter.detach()
    reads = {
        t: sum(t in e for e in seen.events)
        for t in ("shop_competitor_pins", "market_product_groups", "market_listing_snapshots")
    }
    # pins 1, groups 1; the captures: newest day + its cards + the pins' earlier cards = 3, plus
    # ETL-I2's one read of the product's own leaf-category page (migration 173) = 4
    assert reads == {
        "shop_competitor_pins": 1,
        "market_product_groups": 1,
        "market_listing_snapshots": 4,
    }, seen.describe()
    assert out["available"] is True


async def test_u1_a5_the_demo_route_gives_the_seller_the_changed_aggregates_only(session, reco):
    await _capture(session)
    # the Demo route reads the clock: the gold row sits on today's date so the 35-day read sees it
    await _stored_matches(session, reco.shop_id, gold_day=datetime.now(UTC).date())
    app = build_app(session)
    authenticate(app, user=reco.user, shop=reco.shop)
    async with client_for(app) as client:
        r = await client.get(f"/v1/demo/shopee/products/1002/market-price?as_of={AS_OF}")
    app.dependency_overrides.clear()
    body = r.json()
    assert r.status_code == 200 and body["market"]["n_similar"] == 6
    assert set(body["market"]) == set(mp.SELLER_MARKET_KEYS)
    assert _forbidden_keys(body) == set()
    text = r.text
    for leak in ("8801001", "8801002", "sả chanh", "units_sold", '"source"'):
        assert leak not in text, leak


async def test_u1_a8_chat_answers_the_numbers_of_the_route(engine, session, reco):
    await _capture(session)
    await _stored_matches(session, reco.shop_id)
    route = mp.seller_view(await _service(session, reco.shop_id, closest=False))
    chat = await ServiceData(
        async_sessionmaker(engine, expire_on_commit=False), reco.shop_id, now=lambda: NOW
    ).market_price("1002")
    assert chat is not None
    assert chat["market"] == route["market"] and chat["market"]["n_similar"] == 6
    assert chat["collected_on"] == route["collected_on"] == "2026-11-04"


async def test_u1_a9_another_shops_matches_never_reach_this_shops_block(session, reco):
    await _capture(session)
    other = await seed_reco_shop(session)
    await _stored_matches(session, other.shop_id)  # the same own item id, another shop
    out = await _service(session, reco.shop_id)
    assert out["market"]["n_similar"] == 4 and out["note"] == mp.NOTE
    assert all("source" not in c for c in out["closest"])


async def _post_marker(session, shop_id, *, code: int, read_on: date) -> None:
    """A read of the product that found nothing (code 0: ``empty``) or was refused."""
    await _post(session, shop_id, [{"code": code}], read_on=read_on)


async def test_u1_a4_an_ok_read_counts_its_matches(session, reco):
    await _stored_matches(session, reco.shop_id)  # one logged ``ok`` read
    out = await _service(session, reco.shop_id)
    # no capture: 7001 and 8801003 count too (no search card holds them); the glove is out
    assert out["available"] is True and out["market"]["n_similar"] == 4
    assert out["note"] == mp.NOTE_SC and out["reason_text"] is None


@pytest.mark.parametrize(("code", "outcome"), [(0, "empty"), (7, "refused")])
async def test_u1_a4_a_newer_non_ok_read_blanks_the_older_matches(session, reco, code, outcome):
    await _post(session, reco.shop_id, [_match(f"880100{n}", "Nước rửa chén 500ml", 70_000 + n)
                                        for n in (1, 2, 3)])  # fmt: skip
    assert (await _service(session, reco.shop_id))["available"] is True  # 3 matches, ok read
    await _post_marker(session, reco.shop_id, code=code, read_on=READ_ON + timedelta(days=7))
    newest = await ScReadLogRepo(session).newest_outcome(reco.shop_id, COMPETING, "1002")
    assert newest == outcome
    out = await _service(session, reco.shop_id)
    # the newest read found nothing / was refused: "chưa có dữ liệu", no new key
    assert out["available"] is False and out["reason"] == "no_capture"
    assert out["market"] is None and out["note"] == mp.NOTE
    assert set(out) == set(await _service(session, (await seed_reco_shop(session)).shop_id))
    # with a capture, the block is the search part alone
    await _capture(session)
    out = await _service(session, reco.shop_id)
    assert out["market"]["n_similar"] == 4 and all("source" not in c for c in out["closest"])


async def test_u1_a4_matches_with_no_logged_read_still_count(session, reco):
    """No read log at all (rows stored outside a logged read, e.g. a backfill): the stored
    matches are data and count, the behaviour before this check (G-NOBLOCK)."""
    await _post(session, reco.shop_id, [_match(f"880100{n}", "Nước rửa chén 500ml", 70_000 + n)
                                        for n in (1, 2, 3)])  # fmt: skip
    await session.execute(delete(ScReadLog).where(ScReadLog.shop_id == reco.shop_id))
    await session.commit()
    out = await _service(session, reco.shop_id)
    assert out["available"] is True and out["market"]["n_similar"] == 3


async def test_a_refused_shared_read_leaves_the_search_part_as_it_was(session, reco, monkeypatch):
    await _capture(session)
    await _stored_matches(session, reco.shop_id)

    async def refused(self, keys, *, until):
        raise OpsRoleMissing("juli_app")

    monkeypatch.setattr(ScCompetitorsRepo, "newest_facts_for", refused)
    out = await _service(session, reco.shop_id)
    assert out["available"] is True and out["market"]["n_similar"] == 4
    assert out["note"] == mp.NOTE


def _parameters(fn) -> list[tuple[str, object]]:
    return [(p.name, p.kind) for p in inspect.signature(fn).parameters.values()]


@pytest.fixture
def shopee_spy(monkeypatch):
    """Every Shopee client call and every real outbound HTTP request (C11). The in-process
    ASGI transport of the test client is not a network call, so ``AsyncClient.send`` stays."""
    calls: list[str] = []

    async def call(self, path, *, params=None, body=None):
        calls.append(path)
        raise AssertionError(f"the sample shop must never call Shopee ({path})")

    async def handle_async_request(self, request):
        calls.append(str(request.url))
        raise AssertionError(f"the sample shop must never reach the network ({request.url})")

    assert _parameters(call) == _parameters(ShopeeClient.call)
    assert _parameters(handle_async_request) == _parameters(
        httpx.AsyncHTTPTransport.handle_async_request
    )
    monkeypatch.setattr(ShopeeClient, "call", call)
    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", handle_async_request)
    return calls


@pytest.mark.timeout(180)
async def test_u1_a6_the_sample_shops_matches_reach_the_demo_route_with_no_shopee_call(
    engine, shopee_spy
):
    from juli_backend.database import Shop
    from juli_backend.database.tenant_context import with_shop_scope
    from juli_backend.services.sample_shop import loader as sample_loader
    from juli_backend.services.sample_shop import sc_advisor as sample_sc
    from juli_backend.services.sample_shop.catalog import PRODUCTS
    from juli_backend.services.sample_shop.generator import generate
    from tests.support.builders import make_user

    end, now = date(2026, 11, 10), datetime(2026, 11, 11, 3, 0)
    factory = async_sessionmaker(engine, expire_on_commit=False)
    report = await sample_loader.load(factory, generate(end), now=now)
    # the fixture's match titles state no unit: they compare with a product that states none
    gloves = PRODUCTS[3]
    n_matches = sample_sc.MATCHES_PER_PRODUCT[3]
    async with factory() as session:
        async with with_shop_scope(session, report.shop_id):
            full = await mp.market_price(
                session, report.shop_id, gloves.item_id, variation_id=None,
                draft_price=None, as_of=end, now=now,
            )  # fmt: skip
        await session.commit()
    sc_rows = [c for c in full["closest"] if c.get("source") == "sc"]
    assert len(sc_rows) == n_matches and full["available"] is True
    assert {c["units_sold"] for c in sc_rows} == {400 // m for m in range(1, n_matches + 1)}
    assert full["collected_on"] == sample_sc.read_on_for(end).isoformat()

    async with factory() as session:
        shop = await session.get(Shop, report.shop_id)
        user = await make_user(session)
        app = build_app(session)
        authenticate(app, user=user, shop=shop)
        async with client_for(app) as client:
            r = await client.get(
                f"/v1/demo/shopee/products/{gloves.item_id}/market-price?as_of={end}"
            )
        app.dependency_overrides.clear()
    assert r.status_code == 200, r.text
    assert r.json()["market"] == mp.seller_view(full)["market"]
    assert r.json()["market"]["n_similar"] >= n_matches
    assert shopee_spy == []


async def test_d699_the_seller_view_carries_only_the_yes_no_flag(session, reco):
    await _capture(session)
    await _stored_matches(session, reco.shop_id)
    full = await _service(session, reco.shop_id)
    seller = mp.seller_view(full)
    assert full["competitors_counted"] is True
    assert seller["competitors_counted"] is True
    assert "closest" not in seller
