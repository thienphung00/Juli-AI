"""ETL-I4 phase 2 (D601, Q236, Q240; ADR-126 "The post contract"): the server side of the
Connector's ShopeeAnalytics (SA) market reader, SQLite. Every value is invented; the post's shape
follows the 2026-12-23 capture (the Connector's ``sa-market/market_index.json`` fixture).

- ``POST /v1/ingest/shopee/shopeeanalytics_market``: an ``ok`` post for one of the shop's own seeds
  lands ONE ``market_upload_raw`` row (source ``shopeeanalytics_market``, origin ``connector``)
  through ``raw_intake.store_raw``; a second post of the same keyword on the same day is the
  same row; ``blocked`` / ``drift`` / ``error`` store nothing; a foreign keyword, an older
  Connector, a switched-off shop and an unknown shape are refused and store nothing.
- ``GET /v1/ingest/market/keywords`` gains ``sa_enabled`` and ``sa_due_keywords``.

The Ops-only role path (``ops_role``) is a no-op on SQLite:
``tests/integration/test_sa_market_pg.py`` runs the same write and read as ``juli_app`` on Postgres.
"""

from __future__ import annotations

import copy
import json
import uuid
from datetime import UTC, date, datetime, timedelta
from typing import Any

import pytest
from pydantic import ValidationError
from sqlalchemy import func, select

from juli_backend.features.market.models.market import MarketUploadRaw
from juli_backend.features.market.services import raw_intake
from juli_backend.models.shop_keywords import ShopKeywordSeed
from juli_backend.services.ingest import market
from juli_backend.services.ingest import shopeeanalytics_market as sa
from juli_backend.services.ingest.gateway import IngestRejected
from juli_backend.services.ingest.rate_limit import InMemoryRateGate, set_ingest_rate_gate
from juli_backend.services.ingest.schemas import SaMarketPost
from juli_backend.services.privacy.payload_allowlist import FORBIDDEN_KEY_FRAGMENTS
from tests.support.api import client_for
from tests.support.builders import make_tenant
from tests.unit.test_ingest_gateway import _paired_client, _shopee_tenant
from tests.unit.test_shopee_file_datasets import _shop

KW = "bình giữ nhiệt test"
OTHER = "nồi chiên test"
DAY = date(2026, 12, 23)
NOW = datetime(2026, 12, 23, 5, 0, 0)  # naive UTC, 12:00 GMT+7
POST_URL = "/v1/ingest/shopee/shopeeanalytics_market"
KEYWORDS_URL = "/v1/ingest/market/keywords"
SA_FIRST = "0.3.48"


@pytest.fixture(autouse=True)
def gate_and_switches(monkeypatch):
    set_ingest_rate_gate(InMemoryRateGate())
    monkeypatch.delenv(market.ENV_FLAG, raising=False)
    monkeypatch.delenv(market.ENV_SHOPS, raising=False)
    monkeypatch.delenv(sa.ENV_FLAG, raising=False)
    yield
    set_ingest_rate_gate(None)


def _row(n: int, **over: Any) -> dict[str, Any]:
    row: dict[str, Any] = {
        "itemId": str(2_000_000_000 + n),
        "shopId": str(1_000_000 + n),
        "shopName": f"Cửa hàng thử {n}",
        "productName": f"Bình giữ nhiệt thử {n}",
        "productLink": f"https://shopee.vn/product/{1_000_000 + n}/{2_000_000_000 + n}",
        "catId": "100001",
        "catL1": "Nhà cửa & Đời sống",
        "imageUrl": f"https://example.invalid/img/{n}.jpg",
        "price": 150_000 + n,
        "priceMin": 140_000,
        "priceMax": 160_000,
        "priceCv": 0.05,
        "sold30d": 40 + n,
        "sold7d": None,
        "historicalSold": None,
        "revenue30d": 6_000_000,
        "revenueAll": 90_000_000,
        "sales": 3,
        "salesWindow": "30d",
        "rating": 4.8,
        "commissionRate": 0.06,
        "daysTracked": 120,
        "growth": 0,
    }
    row.update(over)
    return row


def _post(keyword: str = KW, *, outcome: str = "ok", **over: Any) -> dict[str, Any]:
    body: dict[str, Any] = {
        "dataset": "shopeeanalytics_market",
        "keyword": keyword,
        "collected_at": DAY.isoformat(),
        "captured_at": "2026-12-23T03:00:00.000Z",
        "source_version": SA_FIRST,
        "outcome": outcome,
        "data": None,
    }
    if outcome == "ok":
        body["data"] = {
            "sanPham": [_row(1), _row(2)],
            "toanCanh": {"soSanPham": 20, "soShop": 18, "giaTrungBinh": 152_000},
            "topShop": [{"shop_id": "1000001", "shop_name": "Cửa hàng thử 1", "rv": 1, "c": 2}],
            "tuKhoa": {
                "goc": keyword,
                "chuanHoa": keyword,
                "mucKhop": "phrase",
                "daNoiLong": False,
            },
            "phanTrang": {"limit": 20, "offset": 0, "sapXep": "revenue_all"},
        }
    else:
        body["reason"] = "captcha"
    body.update(over)
    return body


async def _seed(session, shop, keyword: str = KW, item: str = "1001", role: str | None = "chinh"):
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


async def _ingest(session, shop, body: dict[str, Any], *, now: datetime = NOW):
    return await sa.ingest(
        session, shop_id=shop.id, post=SaMarketPost.model_validate(body), now=now
    )


async def _raw(session) -> list[MarketUploadRaw]:
    return list(
        (
            await session.execute(select(MarketUploadRaw).execution_options(populate_existing=True))
        ).scalars()
    )


def _keys(value: Any) -> set[str]:
    if isinstance(value, dict):
        return set(value) | {k for v in value.values() for k in _keys(v)}
    if isinstance(value, list):
        return {k for v in value for k in _keys(v)}
    return set()


# -- A1: an ok post lands one raw row through store_raw ------------------------------------------


async def test_an_ok_post_for_an_own_seed_lands_one_connector_row(session):
    shop = await _shop(session)
    await _seed(session, shop)
    result = await _ingest(session, shop, _post())
    assert (result.outcome, result.stored, result.duplicate, result.rows) == ("ok", True, False, 2)
    (row,) = await _raw(session)
    assert row.id == result.raw_id
    assert (row.platform, row.source, row.origin) == (
        "shopee",
        "shopeeanalytics_market",
        "connector",
    )
    assert (row.collected_on, row.keyword, row.row_count) == (DAY, KW, 2)
    assert row.uploaded_by is None and row.file_name is None
    assert row.file_sha256 == sa.raw_key(KW, DAY)


async def test_the_same_keyword_on_the_same_day_is_one_row_even_from_another_computer(session):
    shop = await _shop(session)
    await _seed(session, shop)
    first = await _ingest(session, shop, _post())
    again = await _ingest(session, shop, _post())
    reread = _post(captured_at="2026-12-23T08:00:00.000Z")
    reread["data"]["sanPham"][0]["price"] = 149_000
    later = await _ingest(session, shop, reread)
    assert again.duplicate is True and again.raw_id == first.raw_id
    assert later.duplicate is True and later.raw_id == first.raw_id
    assert len(await _raw(session)) == 1
    # the key folds the keyword, so a differently-cased copy is the same read
    assert sa.raw_key(KW.upper(), DAY) == sa.raw_key(KW, DAY)
    assert sa.raw_key(KW, DAY + timedelta(days=1)) != sa.raw_key(KW, DAY)


async def test_the_connector_row_goes_through_store_raw(session, monkeypatch):
    calls: list[dict[str, Any]] = []
    real = raw_intake.store_raw

    async def spy(session_, **kwargs):
        calls.append(kwargs)
        return await real(session_, **kwargs)

    monkeypatch.setattr(raw_intake, "store_raw", spy)
    shop = await _shop(session)
    await _seed(session, shop)
    await _ingest(session, shop, _post())
    assert len(calls) == 1
    assert calls[0]["origin"] == "connector" and calls[0]["source"] == "shopeeanalytics_market"


async def test_store_raw_keeps_upload_as_its_default_origin_and_refuses_an_unknown_one(session):
    stored = await raw_intake.store_raw(
        session,
        source="shopeeanalytics_market",
        collected_on=DAY,
        keyword="csv",
        uploaded_by=uuid.uuid4(),
        file_name="thi-truong-csv-2026-12-23.csv",
        file_sha256="a" * 64,
        rows=[],
        now=NOW,
    )
    assert (await session.get(MarketUploadRaw, stored.id)).origin == "upload"
    with pytest.raises(ValueError):
        await raw_intake.store_raw(
            session,
            source="shopeeanalytics_market",
            origin="scraper",
            collected_on=DAY,
            keyword="x",
            uploaded_by=None,
            file_name=None,
            file_sha256="b" * 64,
            rows=[],
            now=NOW,
        )


# -- G-REAL / privacy cut: the stored rows ---------------------------------------------------------


async def test_stored_rows_keep_nulls_and_the_untracked_rule_and_use_the_csv_vocabulary(session):
    shop = await _shop(session)
    await _seed(session, shop)
    body = _post()
    body["data"]["sanPham"] = [
        _row(1),
        # untracked: the Connector already sent null for the page's 0 history prices
        _row(2, daysTracked=0, priceMin=None, priceMax=None, priceCv=None, growth=None),
        # tracked with a real 0
        _row(3, priceCv=0, growth=0, sold30d=0, revenue30d=0),
    ]
    await _ingest(session, shop, body)
    (row,) = await _raw(session)
    tracked, untracked, zero = row.rows
    # the CSV's own keys for the shared columns (t3 reads both through one reader)
    assert tracked["title"] == "Bình giữ nhiệt thử 1"
    assert tracked["shop"] == "Cửa hàng thử 1"
    assert tracked["link"] == "https://shopee.vn/product/1000001/2000000001"
    assert (tracked["platform_shop_id"], tracked["platform_item_id"]) == ("1000001", "2000000001")
    assert (tracked["price"], tracked["sold_30d"], tracked["revenue_30d"]) == (
        150_001,
        41,
        6_000_000,
    )
    assert (tracked["rating"], tracked["days_tracked"]) == (4.8, 120)
    # the SA-only fields in snake_case, values unchanged
    assert (tracked["price_min"], tracked["price_max"], tracked["price_cv"]) == (
        140_000,
        160_000,
        0.05,
    )
    assert tracked["sold_7d"] is None and tracked["historical_sold"] is None
    assert (tracked["cat_id"], tracked["cat_l1"], tracked["sales_window"]) == (
        "100001",
        "Nhà cửa & Đời sống",
        "30d",
    )
    assert (tracked["commission_rate"], tracked["growth"], tracked["revenue_all"]) == (
        0.06,
        0,
        90_000_000,
    )
    assert untracked["days_tracked"] == 0
    assert untracked["price_min"] is None and untracked["price_max"] is None
    assert untracked["price_cv"] is None and untracked["growth"] is None
    assert (zero["price_cv"], zero["growth"], zero["sold_30d"], zero["revenue_30d"]) == (0, 0, 0, 0)


async def test_the_server_applies_the_untracked_rule_too(session):
    """A Connector that sent the page's 0 on an untracked row still stores null (defence)."""
    shop = await _shop(session)
    await _seed(session, shop)
    body = _post()
    body["data"]["sanPham"] = [_row(1, daysTracked=0, priceMin=0, priceMax=0, priceCv=0)]
    await _ingest(session, shop, body)
    (stored,) = (await _raw(session))[0].rows
    assert (stored["price_min"], stored["price_max"], stored["price_cv"]) == (None, None, None)
    assert stored["days_tracked"] == 0


async def test_unknown_fields_are_dropped_and_no_stored_key_is_a_forbidden_one(session):
    shop = await _shop(session)
    await _seed(session, shop)
    body = _post()
    body["data"]["sanPham"][0]["sellerInternalScore"] = 7
    body["data"]["sanPham"][0]["phone"] = "0900000000"
    body["data"]["sanPham"][0]["shop_name"] = "snake twin"
    body["data"]["mauPhanTich"] = [{"shop_id": "1", "price": 1}]
    await _ingest(session, shop, body)
    (row,) = await _raw(session)
    stored_keys = _keys(row.rows)
    assert "sellerInternalScore" not in stored_keys and "phone" not in stored_keys
    assert "mauPhanTich" not in json.dumps(row.rows)
    assert "0900000000" not in json.dumps(row.rows, ensure_ascii=False)
    assert not any(f in k.lower() for k in stored_keys for f in FORBIDDEN_KEY_FRAGMENTS)
    assert set(row.rows[0]) == set(sa.STORED_ROW_KEYS)


# -- A2: refused, nothing stored -------------------------------------------------------------------


async def test_a_keyword_that_is_not_the_shops_seed_is_refused(session):
    shop = await _shop(session)
    await _seed(session, shop)
    with pytest.raises(IngestRejected) as err:
        await _ingest(session, shop, _post(OTHER))
    assert (err.value.status, err.value.code) == (422, "market_keyword_unknown")
    assert await _raw(session) == []


async def test_an_excluded_seed_and_another_shops_seed_are_refused(session):
    shop = await _shop(session)
    other = await _shop(session)
    await _seed(session, shop, role="loai_tru")
    await _seed(session, other, keyword=OTHER)
    for keyword in (KW, OTHER):
        with pytest.raises(IngestRejected) as err:
            await _ingest(session, shop, _post(keyword))
        assert err.value.code == "market_keyword_unknown"
    assert await _raw(session) == []


async def test_the_seed_match_folds_case_and_spaces(session):
    shop = await _shop(session)
    await _seed(session, shop)
    result = await _ingest(session, shop, _post("  BÌNH  giữ nhiệt TEST "))
    assert result.stored is True


@pytest.mark.parametrize("version", ["0.3.47", "0.3.38", "0.2.99", "loader"])
async def test_a_post_from_a_connector_before_0348_is_refused(session, version):
    shop = await _shop(session)
    await _seed(session, shop)
    with pytest.raises(IngestRejected) as err:
        await _ingest(session, shop, _post(source_version=version))
    assert (err.value.status, err.value.code) == (403, "sa_market_version")
    assert await _raw(session) == []


@pytest.mark.parametrize("version", ["0.3.48", "0.3.51", "0.4.0"])
async def test_a_post_from_0348_or_newer_is_stored(session, version):
    shop = await _shop(session)
    await _seed(session, shop)
    assert (await _ingest(session, shop, _post(source_version=version))).stored is True


@pytest.mark.parametrize("off", ["sa_switch", "market_switch", "shop_list"])
async def test_the_switches_refuse_the_post(session, monkeypatch, off):
    shop = await _shop(session)
    await _seed(session, shop)
    if off == "sa_switch":
        monkeypatch.setenv(sa.ENV_FLAG, "off")
    elif off == "market_switch":
        monkeypatch.setenv(market.ENV_FLAG, "0")
    else:
        monkeypatch.setenv(market.ENV_SHOPS, str(uuid.uuid4()))
    with pytest.raises(IngestRejected) as err:
        await _ingest(session, shop, _post())
    assert (err.value.status, err.value.code) == (403, "sa_market_disabled")
    assert await _raw(session) == []


async def test_a_shop_without_service_consent_is_refused(session):
    _, shop = await make_tenant(session, platform="shopee", tiktok_shop_id=None)
    await _seed(session, shop)
    with pytest.raises(IngestRejected) as err:
        await _ingest(session, shop, _post())
    assert (err.value.status, err.value.code) == (403, "consent_required")
    assert await _raw(session) == []


async def test_a_collected_day_in_the_future_is_refused(session):
    shop = await _shop(session)
    await _seed(session, shop)
    with pytest.raises(IngestRejected) as err:
        await _ingest(session, shop, _post(collected_at="2026-12-25"))
    assert err.value.code == "collected_in_future"
    assert await _raw(session) == []


def _mutations() -> dict[str, dict[str, Any]]:
    ok = _post()
    no_rows = copy.deepcopy(ok)
    no_rows["data"]["sanPham"] = []
    not_list = copy.deepcopy(ok)
    not_list["data"]["sanPham"] = {"0": _row(1)}
    bad_id = copy.deepcopy(ok)
    bad_id["data"]["sanPham"][0]["itemId"] = "12a"
    too_many = copy.deepcopy(ok)
    too_many["data"]["sanPham"] = [_row(n) for n in range(21)]
    price_text = copy.deepcopy(ok)
    price_text["data"]["sanPham"][0]["price"] = {"value": 1}
    return {
        "wrong_dataset": {**ok, "dataset": "market_search"},
        "unknown_top_level_field": {**ok, "rows": []},
        "unknown_outcome": {**ok, "outcome": "maybe"},
        "ok_without_data": {**ok, "data": None},
        "blocked_with_data": {**ok, "outcome": "blocked"},
        "no_rows": no_rows,
        "rows_not_a_list": not_list,
        "id_not_digits": bad_id,
        "more_than_page_1": too_many,
        "price_not_a_number": price_text,
        "no_keyword": {**ok, "keyword": "  "},
        "naive_captured_at": {**ok, "captured_at": "2026-12-23T03:00:00"},
    }


@pytest.mark.parametrize("case", sorted(_mutations()))
def test_an_unknown_shape_is_refused_by_the_schema(case):
    with pytest.raises(ValidationError) as excinfo:
        SaMarketPost.model_validate(_mutations()[case])
    assert excinfo.value.error_count() >= 1


def test_the_post_contract_fixture_of_the_connector_validates():
    """The post as the phase-1 Connector builds it (trimmed answer) is a valid ok post."""
    post = SaMarketPost.model_validate(_post())
    assert post.outcome == "ok" and post.keyword == _post()["keyword"]
    assert post.data is not None and len(post.data.san_pham) >= 1


# -- A3: blocked / drift / error -------------------------------------------------------------------


@pytest.mark.parametrize(
    ("outcome", "reason"),
    [
        ("blocked", "captcha"),
        ("blocked", "empty"),
        ("drift", "sanPham[].price"),
        ("error", "http_500"),
    ],
)
async def test_a_non_ok_post_stores_nothing_and_answers_its_outcome(
    session, outcome, reason, caplog
):
    shop = await _shop(session)
    await _seed(session, shop)
    result = await _ingest(session, shop, _post(outcome=outcome, reason=reason))
    assert (result.outcome, result.stored, result.rows, result.raw_id) == (outcome, False, 0, None)
    assert result.to_json() == {"outcome": outcome, "reason": reason, "stored": False, "rows": 0}
    assert await _raw(session) == []
    logged = [r for r in caplog.records if r.getMessage() == "sa_market_not_stored"]
    assert len(logged) == 1
    assert (logged[0].outcome, logged[0].reason) == (outcome, reason)
    assert KW not in json.dumps(logged[0].__dict__, default=str, ensure_ascii=False)


async def test_a_non_ok_post_for_a_foreign_keyword_is_still_refused(session):
    shop = await _shop(session)
    await _seed(session, shop)
    with pytest.raises(IngestRejected) as excinfo:
        await _ingest(session, shop, _post(OTHER, outcome="blocked"))
    assert excinfo.value.code == "market_keyword_unknown"
    assert await _raw(session) == []


# -- the route -------------------------------------------------------------------------------------


async def _computer(session):
    user, shop = await _shopee_tenant(session)
    await _seed(session, shop)
    await session.commit()
    app, code = await _paired_client(session, shop, user)
    return shop, app, code


async def _auth(ext, code: str, version: str | None = SA_FIRST) -> dict[str, str]:
    paired = await ext.post("/v1/ingest/pair", json={"code": code, "platform": "shopee"})
    assert paired.status_code == 200, paired.text
    out = {"Authorization": f"Bearer {paired.json()['token']}"}
    if version is not None:
        out["X-Connector-Version"] = version
    return out


def _today_post(**over: Any) -> dict[str, Any]:
    now = datetime.now(UTC)
    day = (now + timedelta(hours=7)).date()
    return _post(collected_at=day.isoformat(), captured_at=now.isoformat(), **over)


async def test_the_route_stores_an_ok_post_and_answers_a_repost_as_a_duplicate(session):
    _shop_row, app, code = await _computer(session)
    body = _today_post()
    async with client_for(app) as ext:
        auth = await _auth(ext, code)
        first = await ext.post(POST_URL, json=body, headers=auth)
        again = await ext.post(POST_URL, json=body, headers=auth)
    assert first.status_code == 200, first.text
    assert first.json()["outcome"] == "ok" and first.json()["stored"] is True
    assert first.json()["duplicate"] is False and first.json()["rows"] == 2
    assert again.json()["duplicate"] is True
    assert again.json()["raw_payload_id"] == first.json()["raw_payload_id"]
    count = (await session.execute(select(func.count()).select_from(MarketUploadRaw))).scalar_one()
    assert count == 1


async def test_the_route_answers_a_blocked_post_with_200_and_stores_nothing(session):
    _shop_row, app, code = await _computer(session)
    async with client_for(app) as ext:
        auth = await _auth(ext, code)
        res = await ext.post(POST_URL, json=_today_post(outcome="blocked"), headers=auth)
    assert res.status_code == 200, res.text
    assert res.json() == {"outcome": "blocked", "reason": "captcha", "stored": False, "rows": 0}
    assert (await session.execute(select(MarketUploadRaw))).first() is None


async def test_the_route_refuses_a_foreign_keyword_an_old_version_and_a_bad_shape(session):
    _shop_row, app, code = await _computer(session)
    async with client_for(app) as ext:
        auth = await _auth(ext, code)
        foreign = await ext.post(POST_URL, json=_today_post(keyword=OTHER), headers=auth)
        old = await ext.post(POST_URL, json=_today_post(source_version="0.3.47"), headers=auth)
        shape = await ext.post(POST_URL, json={**_today_post(), "rows": []}, headers=auth)
        # a refused SA post never stops the Connector's other posts (G-NOBLOCK)
        other = await ext.post(
            "/v1/ingest/shopee/traffic_overview",
            json={
                "source": "extension",
                "source_version": SA_FIRST,
                "captured_at": datetime.now(UTC).isoformat(),
                "period": {"start": "2026-10-01", "end": "2026-10-01", "granularity": "day"},
                "order_type": "confirmed",
                "rows": [
                    {
                        "date": "2026-10-01",
                        "source": "psd_label_product_card",
                        "product_impressions": 1,
                    }
                ],
            },
            headers=auth,
        )
    assert (foreign.status_code, foreign.json()["detail"]["code"]) == (
        422,
        "market_keyword_unknown",
    )
    assert (old.status_code, old.json()["detail"]["code"]) == (403, "sa_market_version")
    assert (shape.status_code, shape.json()["detail"]["code"]) == (422, "invalid_body")
    assert other.status_code == 200, other.text
    assert (await session.execute(select(MarketUploadRaw))).first() is None


async def test_the_other_shopee_datasets_still_go_through_the_gateway(session):
    _shop_row, app, code = await _computer(session)
    async with client_for(app) as ext:
        auth = await _auth(ext, code)
        res = await ext.post("/v1/ingest/shopee/not_a_dataset", json={}, headers=auth)
    assert (res.status_code, res.json()["detail"]["code"]) == (404, "unknown_dataset")


# -- A4: the keyword answer ------------------------------------------------------------------------


async def _store_read(session, keyword: str, day: date, *, origin: str = "connector") -> None:
    await raw_intake.store_raw(
        session,
        source="shopeeanalytics_market",
        origin=origin,
        collected_on=day,
        keyword=keyword,
        uploaded_by=None,
        file_name=None,
        file_sha256=uuid.uuid4().hex * 2,
        rows=[],
        now=NOW,
    )
    await session.commit()


def _platform_today() -> date:
    return (datetime.now(UTC) + timedelta(hours=7)).date()


async def _answer(session, app, code, version: str | None = SA_FIRST) -> dict[str, Any]:
    async with client_for(app) as ext:
        auth = await _auth(ext, code, version)
        res = await ext.get(KEYWORDS_URL, headers=auth)
    assert res.status_code == 200, res.text
    return res.json()


async def test_a_0348_connector_gets_sa_enabled_and_the_never_read_seed_as_due(session):
    _shop_row, app, code = await _computer(session)
    answer = await _answer(session, app, code)
    assert answer["enabled"] is True
    assert answer["sa_enabled"] is True
    assert answer["sa_due_keywords"] == [KW]


@pytest.mark.parametrize(("age", "due"), [(0, False), (5, False), (6, True), (30, True)])
async def test_a_seed_is_due_six_days_after_its_last_sa_read(session, age, due):
    _shop_row, app, code = await _computer(session)
    await _store_read(session, KW, _platform_today() - timedelta(days=age))
    answer = await _answer(session, app, code)
    assert answer["sa_due_keywords"] == ([KW] if due else [])


async def test_an_ops_csv_upload_of_the_keyword_counts_as_read(session):
    _shop_row, app, code = await _computer(session)
    await _store_read(session, KW, _platform_today() - timedelta(days=1), origin="upload")
    assert (await _answer(session, app, code))["sa_due_keywords"] == []


async def test_the_shopee_market_reads_do_not_empty_the_sa_list(session):
    """Q240: SA has its own list; a Shopee search read today leaves the keyword SA-due."""
    from juli_backend.models.market import MarketKeywordSnapshot

    _shop_row, app, code = await _computer(session)
    session.add(
        MarketKeywordSnapshot(
            id=uuid.uuid4(),
            platform="shopee",
            keyword=KW,
            sort="relevancy",
            collected_on=_platform_today(),
            pages=1,
            n_cards=1,
            n_shops=1,
            # 0.3.56: a search capture counts as read only from a fixed-version Connector
            extra={"source_version": "0.3.56"},
        )
    )
    await session.commit()
    answer = await _answer(session, app, code)
    assert answer["due_keywords"] == []
    assert answer["sa_due_keywords"] == [KW]


async def test_the_sa_list_is_capped_and_never_read_seeds_come_first(session):
    user, shop = await _shopee_tenant(session)
    keywords = [f"từ khóa thử {n:02d}" for n in range(15)]
    for n, keyword in enumerate(keywords):
        await _seed(session, shop, keyword=keyword, item=str(3000 + n))
    await session.commit()
    today = _platform_today()
    # the first five were read long ago (keyword 00 the longest), the other ten never
    for n in range(5):
        await _store_read(session, keywords[n], today - timedelta(days=30 - n))
    app, code = await _paired_client(session, shop, user)
    due = (await _answer(session, app, code))["sa_due_keywords"]
    assert len(due) == market.SA_MAX_KEYWORDS_PER_RUN == 12
    assert due[:10] == keywords[5:15]
    assert due[10:] == keywords[0:2]


@pytest.mark.parametrize("version", ["0.3.47", "0.3.38"])
async def test_an_older_connector_gets_sa_off_and_an_empty_list(session, version):
    _shop_row, app, code = await _computer(session)
    answer = await _answer(session, app, code, version)
    assert answer["enabled"] is True  # the Shopee market reader is unaffected
    assert (answer["sa_enabled"], answer["sa_due_keywords"]) == (False, [])


@pytest.mark.parametrize("value", ["0", "false", "no", "off", "OFF"])
async def test_the_sa_switch_off_answers_false_and_empty(session, monkeypatch, value):
    monkeypatch.setenv(sa.ENV_FLAG, value)
    _shop_row, app, code = await _computer(session)
    answer = await _answer(session, app, code)
    assert answer["enabled"] is True
    assert (answer["sa_enabled"], answer["sa_due_keywords"]) == (False, [])


@pytest.mark.parametrize("value", ["", "1", "on", "yes"])
async def test_the_sa_switch_is_on_unless_set_off(session, monkeypatch, value):
    monkeypatch.setenv(sa.ENV_FLAG, value)
    _shop_row, app, code = await _computer(session)
    assert (await _answer(session, app, code))["sa_enabled"] is True


@pytest.mark.parametrize("off", ["market_switch", "shop_list", "old_connector"])
async def test_the_switched_off_market_answer_carries_sa_off(session, monkeypatch, off):
    if off == "market_switch":
        monkeypatch.setenv(market.ENV_FLAG, "0")
    elif off == "shop_list":
        monkeypatch.setenv(market.ENV_SHOPS, str(uuid.uuid4()))
    _shop_row, app, code = await _computer(session)
    answer = await _answer(session, app, code, "0.3.37" if off == "old_connector" else SA_FIRST)
    assert answer["enabled"] is False
    assert (answer["sa_enabled"], answer["sa_due_keywords"]) == (False, [])


async def test_an_unreadable_raw_table_makes_every_seed_due_and_never_fails_the_answer(
    session, monkeypatch
):
    """G-NOBLOCK: the read is best effort, like ``market.last_collected``."""

    async def broken(*_a, **_k):
        raise RuntimeError("no table")

    _shop_row, app, code = await _computer(session)
    await _store_read(session, KW, _platform_today())
    monkeypatch.setattr(market, "_sa_reads", broken)
    answer = await _answer(session, app, code)
    assert answer["sa_due_keywords"] == [KW]
    assert answer["enabled"] is True
