"""``market_search`` (P92 B-10) through the ingest gateway, SQLite. Every value is synthetic.

The Connector posts page 1 of a public Shopee search for one of the shop's keywords; the gateway
refuses a keyword that is not one of the shop's seeds, keeps ads out of the statistics and writes
the shared public lane (``market_listing_snapshots`` / ``market_keyword_snapshots``).
"""

from __future__ import annotations

import uuid
from datetime import UTC, date, datetime
from decimal import Decimal
from typing import Any

import pytest
from sqlalchemy import select

from juli_backend.models.market import MarketKeywordSnapshot, MarketListingSnapshot
from juli_backend.models.shop_keywords import ShopKeywordSeed
from juli_backend.services.ingest import market
from juli_backend.services.ingest.gateway import IngestRejected
from juli_backend.services.ingest.rate_limit import InMemoryRateGate, set_ingest_rate_gate
from juli_backend.services.market_stats import median, percentile
from juli_backend.services.privacy.payload_allowlist import allowlist_payload, ingest_endpoint
from tests.support.api import client_for
from tests.unit.test_ingest_gateway import _paired_client, _shopee_tenant
from tests.unit.test_shopee_file_datasets import _ingest, _shop

KW = "găng tay cao su"
KEYWORDS_URL = "/v1/ingest/market/keywords"
POST_URL = "/v1/ingest/shopee/market_search"
#: batch-1201-c M1: the first Connector that reads Shopee's current search answer.
SUPPORTED = "0.3.38"
#: The answer Connector 0.3.37 already treats as "nothing to read" (``plan.enabled !== true``).
NOTHING_TO_READ = {
    "enabled": False,
    "max_per_product": 3,
    "products": [],
    "due_keywords": [],
    "last_collected": {},
    # ETL-I4 phase 2 (Q240): the ShopeeAnalytics reader's switch and list are off too
    "sa_enabled": False,
    "sa_due_keywords": [],
    # ETL-I4 keyword half (Q249): the keyword-page reader's switch and list are off too
    "sa_keyword_enabled": False,
    "sa_keyword_due": [],
    # GAP-i2-category-competitors (D753): no category pages to read either
    "categories": [],
    # SCA-B1 (D654): the Seller Centre advisor reads are off below Connector 0.3.53, whatever the
    # market switch says (D567), so every computer these tests name gets them off
    "sc_enabled": False,
    "sc_due_items": [],
    "sc_keywords_due": False,
}


@pytest.fixture(autouse=True)
def gate_and_switch(monkeypatch):
    set_ingest_rate_gate(InMemoryRateGate())
    monkeypatch.setenv(market.ENV_FLAG, "1")
    monkeypatch.delenv(market.ENV_SHOPS, raising=False)
    yield
    set_ingest_rate_gate(None)


def _card(pos: int, price: int, **over: Any) -> dict[str, Any]:
    row = {
        "keyword": KW,
        "sort": "relevancy",
        "page": 1,
        "pos": pos,
        "item_id": str(9000 + pos),
        "shop_id": str(500 + pos),
        "shop_title": f"Shop {pos}",
        "title": f"Găng tay cao su hộp 100 cái {pos}",
        "price": price,
        "sold_monthly": 100 * pos,
    }
    row.update(over)
    return row


def _body(rows: list[dict[str, Any]]) -> dict[str, Any]:
    return {
        "source": "extension",
        # batch-1201-c M1: was "0.3.5"; a post from a Connector below 0.3.38 is now refused
        "source_version": SUPPORTED,
        "captured_at": "2026-10-30T09:30:00+07:00",
        "period": {"start": "2026-10-30", "end": "2026-10-30", "granularity": "period"},
        "rows": rows,
    }


async def _seed(session, shop, keyword: str = KW, item: str = "1001", role: str = "chinh"):
    session.add(
        ShopKeywordSeed(
            id=uuid.uuid4(),
            shop_id=shop.id,
            platform="shopee",
            keyword=keyword,
            pattern="common_phrase",
            item_ids=[item],
            role=role,
            item_scope=item,
        )
    )
    await session.flush()


async def test_cards_and_keyword_summary_land_in_the_public_lane(session):
    shop = await _shop(session)
    await _seed(session, shop)
    rows = [
        _card(1, 100_000),
        _card(2, 120_000, price_before_discount=150_000, discount_pct=20),
        _card(3, 80_000, price_min=80_000, price_max=95_000),
        _card(4, 5_000, is_ad=True),
    ]
    result = await _ingest(session, shop, "market_search", _body(rows))
    assert result.rows == 4
    cards = (await session.execute(select(MarketListingSnapshot))).scalars().all()
    assert len(cards) == 4
    by_pos = {c.pos: c for c in cards}
    assert by_pos[3].extra["price_max"] == 95000.0
    assert by_pos[4].extra["is_ad"] is True
    assert by_pos[1].collector == "extension"
    assert by_pos[1].platform_shop_id == "501"
    summary = (await session.execute(select(MarketKeywordSnapshot))).scalar_one()
    assert summary.collected_on == date(2026, 10, 30)
    assert summary.n_cards == 3  # the ad is left out of every statistic
    assert summary.median_price_page1 == Decimal("100000")
    assert summary.share_discounted == Decimal("0.3333")
    assert summary.sold_monthly_median == Decimal("200")


async def test_a_keyword_that_is_not_the_shops_seed_is_refused(session):
    shop = await _shop(session)
    await _seed(session, shop)
    with pytest.raises(IngestRejected) as err:
        await _ingest(session, shop, "market_search", _body([_card(1, 1000, keyword="khác")]))
    assert err.value.code == "market_keyword_unknown"
    assert (await session.execute(select(MarketListingSnapshot))).first() is None


async def test_an_excluded_seed_is_not_searchable(session):
    shop = await _shop(session)
    await _seed(session, shop, role="loai_tru")
    with pytest.raises(IngestRejected):
        await _ingest(session, shop, "market_search", _body([_card(1, 1000)]))


async def test_the_server_switch_and_shop_list_gate_the_dataset(session, monkeypatch):
    shop = await _shop(session)
    await _seed(session, shop)
    monkeypatch.setenv(market.ENV_SHOPS, str(uuid.uuid4()))
    with pytest.raises(IngestRejected) as err:
        await _ingest(session, shop, "market_search", _body([_card(1, 1000)]))
    assert err.value.code == "market_search_disabled"
    monkeypatch.setenv(market.ENV_SHOPS, str(shop.id))
    assert (await _ingest(session, shop, "market_search", _body([_card(1, 1000)]))).rows == 1
    monkeypatch.setenv(market.ENV_FLAG, "0")
    assert market.enabled(shop.id) is False


async def test_the_row_model_refuses_bad_cards(session):
    shop = await _shop(session)
    await _seed(session, shop)
    for bad in (
        _card(1, 1000, price_min=9000, price_max=1000),
        _card(1, -5),
        _card(0, 1000),
        {**_card(1, 1000), "buyer": "x"},
    ):
        with pytest.raises(IngestRejected):
            await _ingest(session, shop, "market_search", _body([bad]))
    with pytest.raises(IngestRejected):  # duplicate card key
        await _ingest(session, shop, "market_search", _body([_card(1, 1000), _card(1, 2000)]))


async def test_a_repost_is_a_duplicate_and_writes_nothing_twice(session):
    shop = await _shop(session)
    await _seed(session, shop)
    body = _body([_card(1, 1000), _card(2, 2000)])
    await _ingest(session, shop, "market_search", body)
    again = await _ingest(session, shop, "market_search", body)
    assert again.duplicate is True
    assert len((await session.execute(select(MarketListingSnapshot))).scalars().all()) == 2


async def test_main_keywords_per_product_core_first_and_due_weekly(session):
    shop = await _shop(session)
    for kw, role in (("a", "phu"), ("b", "chinh"), ("c", "phu"), ("d", "chinh"), ("e", "loai_tru")):
        await _seed(session, shop, keyword=kw, role=role)
    picked = (await market.shop_keywords(session, shop.id))["1001"]
    assert picked == ["b", "d", "a"]
    today = date(2026, 11, 5)
    last = {"b": date(2026, 11, 1), "d": date(2026, 10, 29)}
    assert market.due(picked, last, today) == ["d", "a"]


def test_raw_copy_keeps_listed_fields_only():
    body = _body([_card(1, 1000)])
    body["rows"][0]["extra"] = {"n": 1, "text": "x"}
    kept = allowlist_payload("shopee", ingest_endpoint("market_search"), body)
    assert kept["rows"][0]["title"].startswith("Găng tay")
    assert kept["rows"][0]["extra"] == {"n": 1}


def test_percentiles_interpolate():
    assert percentile([], 0.5) is None
    assert median([10, 20, 30, 40]) == 25
    assert percentile([10, 20, 30, 40, 50], 0.25) == 20
    assert percentile([7], 0.9) == 7


async def test_an_older_read_uploaded_later_does_not_replace_the_days_summary(session):
    """C5d: two computers read the same keyword the same day; the newest capture wins."""
    shop = await _shop(session)
    await _seed(session, shop)
    newer = {**_body([_card(1, 1000), _card(2, 3000)]), "captured_at": "2026-10-30T09:00:00+07:00"}
    older = {**_body([_card(1, 9000)]), "captured_at": "2026-10-30T08:00:00+07:00"}
    await _ingest(session, shop, "market_search", newer)
    await _ingest(session, shop, "market_search", older)
    summary = (await session.execute(select(MarketKeywordSnapshot))).scalar_one()
    await session.refresh(summary)
    assert summary.n_cards == 2
    assert summary.median_price_page1 == Decimal("2000")
    newest = {**_body([_card(1, 5000)]), "captured_at": "2026-10-30T09:30:00+07:00"}
    await _ingest(session, shop, "market_search", newest)
    await session.refresh(summary)
    assert summary.n_cards == 1
    assert summary.median_price_page1 == Decimal("5000")


# -- batch-1204 T3: the category (catid) of a card and of a keyword ------------------------------


async def _category_of(session) -> tuple[dict[int, Any], Any]:
    cards = (await session.execute(select(MarketListingSnapshot))).scalars().all()
    summary = (await session.execute(select(MarketKeywordSnapshot))).scalar_one()
    return {c.pos: c.category for c in cards}, summary.category


async def test_t3_2_listing_row_keeps_its_own_catid_ads_too_and_keyword_votes_without_ads(session):
    shop = await _shop(session)
    await _seed(session, shop)
    rows = [
        _card(1, 1000, category="100002"),
        _card(2, 1000, category="100001"),
        _card(3, 1000, category="100001"),
        _card(4, 1000),  # states none: no vote
        _card(5, 1000, is_ad=True, category="100009"),  # an ad: its own row, no vote
        _card(6, 1000, is_ad=True, category="100009"),
        _card(7, 1000, is_ad=True, category="100009"),
    ]
    await _ingest(session, shop, "market_search", _body(rows))
    per_card, keyword = await _category_of(session)
    assert per_card == {
        1: "100002",
        2: "100001",
        3: "100001",
        4: None,
        5: "100009",
        6: "100009",
        7: "100009",
    }
    assert keyword == "100001"  # most common among the non-ad cards; the three ads do not count


async def test_t3_2_a_tie_goes_to_the_catid_of_the_lowest_position(session):
    shop = await _shop(session)
    await _seed(session, shop)
    rows = [
        _card(1, 1000),
        _card(2, 1000, category="200"),
        _card(3, 1000, category="100"),
        _card(4, 1000, category="100"),
        _card(5, 1000, category="200"),
    ]
    await _ingest(session, shop, "market_search", _body(rows))
    assert (await _category_of(session))[1] == "200"  # 100 and 200 tie 2-2; pos 2 < pos 3


async def test_t3_2_no_card_with_a_catid_leaves_the_keyword_empty(session):
    shop = await _shop(session)
    await _seed(session, shop)
    rows = [_card(1, 1000), _card(2, 1000), _card(3, 1000, is_ad=True, category="100009")]
    await _ingest(session, shop, "market_search", _body(rows))
    per_card, keyword = await _category_of(session)
    assert per_card == {1: None, 2: None, 3: "100009"}
    assert keyword is None


async def test_t3_2_a_repost_of_the_same_card_updates_the_category(session):
    shop = await _shop(session)
    await _seed(session, shop)
    # the first read comes from a Connector that sent no category
    await _ingest(session, shop, "market_search", _body([_card(1, 1000), _card(2, 2000)]))
    assert await _category_of(session) == ({1: None, 2: None}, None)
    # the same cards again (same key and capture time), now with it
    again = _body([_card(1, 1000, category="300"), _card(2, 2000, category="300")])
    await _ingest(session, shop, "market_search", again)
    per_card, keyword = await _category_of(session)
    assert per_card == {1: "300", 2: "300"}
    assert keyword == "300"
    # and a later correction replaces it
    fixed = _body([_card(1, 1000, category="400"), _card(2, 2000, category="400")])
    await _ingest(session, shop, "market_search", fixed)
    per_card, keyword = await _category_of(session)
    assert (per_card, keyword) == ({1: "400", 2: "400"}, "400")


async def test_t3_2_a_post_without_a_category_never_clears_a_stored_one(session):
    shop = await _shop(session)
    await _seed(session, shop)
    await _ingest(
        session, shop, "market_search", _body([_card(1, 1000, category="300"), _card(2, 2000)])
    )
    # the same cards again from a Connector that sends no category (a changed price makes it a
    # new body, the card keys are the same)
    await _ingest(session, shop, "market_search", _body([_card(1, 1100), _card(2, 2100)]))
    per_card, keyword = await _category_of(session)
    assert per_card == {1: "300", 2: None}
    assert keyword == "300"
    cards = (await session.execute(select(MarketListingSnapshot))).scalars().all()
    assert {c.pos: c.price for c in cards} == {1: Decimal("1100"), 2: Decimal("2100")}


async def test_t3_2_a_category_that_is_not_a_digit_string_is_refused(session):
    shop = await _shop(session)
    await _seed(session, shop)
    for bad in ("abc", "", "1 2", -5, "9" * 33):
        with pytest.raises(IngestRejected) as refused:
            await _ingest(session, shop, "market_search", _body([_card(1, 1000, category=bad)]))
        assert refused.value.status == 422, bad


async def test_t3_3_our_item_is_matched_to_its_category_by_item_id_or_not_at_all(session):
    shop = await _shop(session)
    await _seed(session, shop)
    rows = [
        _card(1, 1000, category="111"),
        _card(2, 1000, category="222"),
        _card(3, 1000),  # states no category
    ]
    await _ingest(session, shop, "market_search", _body(rows))
    # an item that is in the stored results: its category
    assert await market.category_of_item(session, item_id="9001", shop_id="501") == "111"
    assert await market.category_of_item(session, item_id="9002", shop_id="502") == "222"
    # an item that is not in them, a card that states none, another shop's item id: none, no guess
    assert await market.category_of_item(session, item_id="123456", shop_id="501") is None
    assert await market.category_of_item(session, item_id="9003", shop_id="503") is None
    assert await market.category_of_item(session, item_id="9001", shop_id="999") is None


# -- batch-1201-c M1: only Connector 0.3.38 or newer gets keywords or posts them ------------------


async def _computer(session, *, role: str | None = "chinh"):
    """A shop with one seed and a paired token (no label: it may call without a version)."""
    user, shop = await _shopee_tenant(session)
    await _seed(session, shop, role=role)
    await session.commit()
    app, code = await _paired_client(session, shop, user)
    return shop, app, code


async def _auth(ext, code: str) -> dict[str, str]:
    paired = await ext.post("/v1/ingest/pair", json={"code": code, "platform": "shopee"})
    assert paired.status_code == 200, paired.text
    return {"Authorization": f"Bearer {paired.json()['token']}"}


def _version(value: str | None) -> dict[str, str]:
    return {} if value is None else {"X-Connector-Version": value}


def _live(body: dict[str, Any]) -> dict[str, Any]:
    return {**body, "captured_at": datetime.now(UTC).isoformat()}


@pytest.mark.parametrize(
    "version",
    ["0.3.37", "0.3.31", None, "", "abc", "0.3", "latest"],
    ids=["0.3.37", "0.3.31", "missing", "empty", "word", "two-part", "latest"],
)
async def test_an_older_or_unnamed_computer_gets_no_keyword(session, monkeypatch, version):
    monkeypatch.delenv(market.ENV_FLAG, raising=False)  # on by default: nothing to flip by hand
    _shop_row, app, code = await _computer(session)
    async with client_for(app) as ext:
        auth = await _auth(ext, code)
        res = await ext.get(KEYWORDS_URL, headers={**auth, **_version(version)})
    assert res.status_code == 200, res.text
    assert res.json() == NOTHING_TO_READ


@pytest.mark.parametrize("version", ["0.3.38", "0.3.39", "0.4.0", "1.0.0"])
async def test_connector_0338_or_newer_gets_the_keywords(session, monkeypatch, version):
    monkeypatch.delenv(market.ENV_FLAG, raising=False)
    _shop_row, app, code = await _computer(session)
    async with client_for(app) as ext:
        auth = await _auth(ext, code)
        res = await ext.get(KEYWORDS_URL, headers={**auth, **_version(version)})
    assert res.status_code == 200, res.text
    assert res.json()["enabled"] is True
    assert res.json()["products"] == [{"item_id": "1001", "keywords": [KW]}]
    assert res.json()["due_keywords"] == [KW]


@pytest.mark.parametrize("off", ["switch", "allowlist"])
async def test_the_off_switches_still_hold_for_a_supported_computer(session, monkeypatch, off):
    if off == "switch":
        monkeypatch.setenv(market.ENV_FLAG, "0")
    else:
        monkeypatch.setenv(market.ENV_SHOPS, str(uuid.uuid4()))
    _shop_row, app, code = await _computer(session)
    async with client_for(app) as ext:
        auth = await _auth(ext, code)
        res = await ext.get(KEYWORDS_URL, headers={**auth, **_version(SUPPORTED)})
    assert res.json() == NOTHING_TO_READ


@pytest.mark.parametrize("version", ["0.3.37", "0.3.5", "loader"])
async def test_a_market_post_below_0338_is_refused_and_stores_nothing(session, version):
    shop = await _shop(session)
    await _seed(session, shop, role=None)
    body = {**_body([_card(1, 1000)]), "source_version": version}
    with pytest.raises(IngestRejected) as err:
        await _ingest(session, shop, "market_search", body)
    assert (err.value.status, err.value.code) == (403, "market_search_version")
    assert (await session.execute(select(MarketListingSnapshot))).first() is None
    assert (await session.execute(select(MarketKeywordSnapshot))).first() is None
    seed = (await session.execute(select(ShopKeywordSeed))).scalar_one()
    assert seed.role is None  # a refused post stores no role either


@pytest.mark.parametrize("version", ["0.3.38", "0.4.0"])
async def test_a_market_post_from_0338_or_newer_is_stored_with_its_role(session, version):
    shop = await _shop(session)
    await _seed(session, shop, role=None)
    body = {**_body([_card(1, 1000)]), "source_version": version}
    assert (await _ingest(session, shop, "market_search", body)).rows == 1
    seed = (await session.execute(select(ShopKeywordSeed))).scalar_one()
    assert seed.role == "chinh"


@pytest.mark.parametrize("header", ["0.3.37", "0.3.38"], ids=["live-post", "queued-then-upgraded"])
async def test_the_refusal_leaves_the_rest_of_a_0337_run_working(session, header):
    """0.3.37 ends or stops work on 401, 426, consent_required and dataset_in_drift, and queues
    429 / 5xx for a retry: the refusal is none of those, and the same token goes on posting. A post
    0.3.37 queued and a newer version sends later is refused by the body's own version."""
    shop, app, code = await _computer(session)
    old = _live({**_body([_card(1, 1000)]), "source_version": "0.3.37"})
    async with client_for(app) as ext:
        auth = {**await _auth(ext, code), **_version(header)}
        refused = await ext.post(POST_URL, json=old, headers=auth)
        assert refused.status_code == 403, refused.text
        assert refused.json()["detail"]["code"] == "market_search_version"
        other = _live(
            {
                "source": "extension",
                "source_version": "0.3.37",
                "period": {"start": "2026-10-01", "end": "2026-10-01", "granularity": "day"},
                "order_type": "confirmed",
                "rows": [
                    {
                        "date": "2026-10-01",
                        "source": "psd_label_product_card",
                        "product_impressions": 10,
                    }
                ],
            }
        )
        after = await ext.post("/v1/ingest/shopee/traffic_overview", json=other, headers=auth)
        assert after.status_code == 200, after.text
    assert (await session.execute(select(MarketListingSnapshot))).first() is None
