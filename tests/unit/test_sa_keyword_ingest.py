"""ETL-I4 keyword half (Q249, Q236; ADR-126 "Keyword half"): the server side of the Connector's
ShopeeAnalytics keyword-page read, SQLite. Every value is invented; the post's ``data`` follows the
2026-12-24 capture's ``#keyword-summary`` card (the Connector's ``sa-keyword`` fixture).

- ``POST /v1/ingest/shopee/shopeeanalytics_keyword``: an ``ok`` post for one of the shop's own seeds
  lands ONE ``market_upload_raw`` row (source ``shopeeanalytics_keyword_page``, its own, Q252;
  origin ``connector``; one keyword-collection record) through ``raw_intake.store_raw``; a card
  read behind the lookup wall is stored too, marked ``walled`` (Q253); the same keyword on the same
  day is the same row; ``blocked`` / ``drift`` / ``error`` store nothing; a foreign keyword, a
  Connector before 0.3.51, a switch off, no consent, a future day and an unknown shape are refused.
- ``GET /v1/ingest/market/keywords`` gains ``sa_keyword_enabled`` and ``sa_keyword_due``.

The Ops-only role path is a no-op on SQLite: ``tests/integration/test_sa_keyword_pg.py`` runs the
write and the due read as ``juli_app`` on Postgres.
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

from juli_backend.features.market.models.market import (
    RAW_SOURCE_KEYWORD_PAGE,
    RAW_SOURCE_KEYWORDS,
    RAW_SOURCES,
    MarketUploadRaw,
)
from juli_backend.features.market.services import raw_intake
from juli_backend.features.market.services.keywords import collection
from juli_backend.models.shop_keywords import ShopKeywordSeed
from juli_backend.services.ingest import market, min_version
from juli_backend.services.ingest import shopeeanalytics_keyword as sak
from juli_backend.services.ingest import shopeeanalytics_market as sam
from juli_backend.services.ingest.gateway import IngestRejected
from juli_backend.services.ingest.rate_limit import InMemoryRateGate, set_ingest_rate_gate
from juli_backend.services.ingest.schemas import SaKeywordPost
from juli_backend.services.privacy.payload_allowlist import (
    FORBIDDEN_KEY_FRAGMENTS,
    MARKET_SA_KEYWORD_CONNECTOR,
    SHOPEE,
    spec_for,
)
from tests.support.api import client_for
from tests.support.builders import make_tenant
from tests.unit.test_ingest_gateway import _paired_client, _shopee_tenant
from tests.unit.test_shopee_file_datasets import _shop

KW = "nồi chiên thử"
OTHER = "bình thử khác"
DAY = date(2026, 12, 24)
NOW = datetime(2026, 12, 24, 5, 0, 0)  # naive UTC, 12:00 GMT+7
POST_URL = "/v1/ingest/shopee/shopeeanalytics_keyword"
KEYWORDS_URL = "/v1/ingest/market/keywords"
FIRST = "0.3.51"


@pytest.fixture(autouse=True)
def gate_and_switches(monkeypatch):
    set_ingest_rate_gate(InMemoryRateGate())
    for name in (market.ENV_FLAG, market.ENV_SHOPS, sam.ENV_FLAG, sak.ENV_FLAG):
        monkeypatch.delenv(name, raising=False)
    yield
    set_ingest_rate_gate(None)


def _data(**over: Any) -> dict[str, Any]:
    data: dict[str, Any] = {
        "volume": 12_300,
        "difficulty": 64,
        "difficulty_word": "trung bình",
        "cpc_min": 512,
        "cpc_max": 4_208,
        "suggestions": 1_204,
        "shown_count": 20,
        "shown_total": 41_570,
        "peak_month": "2026-11",
        "updated_on": "2026-12-01",
        "walled": False,
        "related": [
            {"keyword": "nồi chiên thử a&b", "volume": 8_100},
            {"keyword": "nồi chiên thử điện tử", "volume": 880},
        ],
    }
    data.update(over)
    return data


def _post(keyword: str = KW, *, outcome: str = "ok", **over: Any) -> dict[str, Any]:
    body: dict[str, Any] = {
        "dataset": "shopeeanalytics_keyword",
        "keyword": keyword,
        "collected_at": DAY.isoformat(),
        "captured_at": "2026-12-24T03:00:00.000Z",
        "source_version": FIRST,
        "outcome": outcome,
        "data": _data() if outcome == "ok" else None,
    }
    if outcome != "ok":
        body["reason"] = "limit"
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
    return await sak.ingest(
        session, shop_id=shop.id, post=SaKeywordPost.model_validate(body), now=now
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


# -- A4: an ok post lands one raw row through store_raw ------------------------------------------


def test_the_keyword_page_has_its_own_raw_source_apart_from_the_manual_upload():
    """Q252 (owner 2026-12-24): a new source; the Ops keyword collection upload keeps its own."""
    assert market.SA_KEYWORD_RAW_SOURCE == RAW_SOURCE_KEYWORD_PAGE == "shopeeanalytics_keyword_page"
    assert RAW_SOURCE_KEYWORD_PAGE in RAW_SOURCES and RAW_SOURCE_KEYWORDS in RAW_SOURCES
    assert RAW_SOURCE_KEYWORD_PAGE != RAW_SOURCE_KEYWORDS
    assert len(RAW_SOURCE_KEYWORD_PAGE) <= 32  # market_upload_raw.source is varchar(32) (161)


async def test_an_ok_post_for_an_own_seed_lands_one_connector_row(session):
    shop = await _shop(session)
    await _seed(session, shop)
    result = await _ingest(session, shop, _post())
    assert (result.outcome, result.stored, result.duplicate, result.rows) == ("ok", True, False, 1)
    (row,) = await _raw(session)
    assert row.id == result.raw_id
    assert (row.platform, row.source, row.origin) == (
        "shopee",
        "shopeeanalytics_keyword_page",
        "connector",
    )
    assert (row.collected_on, row.keyword, row.row_count) == (DAY, KW, 1)
    assert row.uploaded_by is None and row.file_name is None
    assert row.file_sha256 == sak.raw_key(KW, DAY)


async def test_the_stored_record_is_a_keyword_collection_record_with_the_page_fields(session):
    shop = await _shop(session)
    await _seed(session, shop)
    await _ingest(session, shop, _post())
    ((record,),) = [r.rows for r in await _raw(session)]
    assert record["source"] == "shopeeanalytics" and record["read_from"] == "keyword_page"
    assert (record["seed"], record["status"], record["collected_on"]) == (KW, "ok", "2026-12-24")
    assert record["total_volume"] == 41_570
    assert record["walled"] is False
    assert (record["suggestions"], record["shown_count"]) == (1_204, 20)
    assert (record["difficulty_word"], record["peak_month"], record["updated_on"]) == (
        "trung bình",
        "2026-11",
        "2026-12-01",
    )
    seed_row, related_a, related_b = record["rows"]
    assert seed_row == {
        "keyword": KW,
        "volume": 12_300,
        "cpc_min": 512,
        "cpc_max": 4_208,
        "difficulty": 64,
        "competition": None,
        "opportunity": None,
    }
    assert related_a == {
        "keyword": "nồi chiên thử a&b",
        "volume": 8_100,
        "cpc_min": None,
        "cpc_max": None,
        "difficulty": None,
        "competition": None,
        "opportunity": None,
    }
    assert related_b["volume"] == 880
    # the collection's own row model reads every stored row (one shape for both routes, G-LINKED)
    for row in record["rows"]:
        assert collection.CollectionRow.model_validate(row).keyword == row["keyword"]
    core = {k: v for k, v in record.items() if k in collection.CollectionRecord.model_fields}
    assert collection.CollectionRecord.model_validate(core).total_volume == 41_570


async def test_a_card_read_behind_the_lookup_wall_is_stored_and_marked_walled(session):
    """Q253 (owner 2026-12-24): the 5 lookups were spent but the card still read."""
    shop = await _shop(session)
    await _seed(session, shop)
    result = await _ingest(session, shop, _post(reason="limit", data=_data(walled=True)))
    assert (result.outcome, result.stored, result.rows) == ("ok", True, 1)
    ((record,),) = [r.rows for r in await _raw(session)]
    assert record["walled"] is True
    assert record["rows"][0]["volume"] == 12_300 and record["status"] == "ok"


async def test_walled_defaults_to_false_when_not_sent(session):
    shop = await _shop(session)
    await _seed(session, shop)
    data = _data()
    del data["walled"]
    await _ingest(session, shop, _post(data=data))
    ((record,),) = [r.rows for r in await _raw(session)]
    assert record["walled"] is False


async def test_an_omitted_part_is_null_never_zero(session):
    shop = await _shop(session)
    await _seed(session, shop)
    body = _post(data=_data(cpc_min=None, cpc_max=None, difficulty=None, difficulty_word=None))
    body["data"]["peak_month"] = None
    await _ingest(session, shop, body)
    ((record,),) = [r.rows for r in await _raw(session)]
    assert record["rows"][0]["cpc_min"] is None and record["rows"][0]["difficulty"] is None
    assert record["peak_month"] is None and record["difficulty_word"] is None


async def test_the_same_keyword_on_the_same_day_is_one_row_even_from_another_computer(session):
    shop = await _shop(session)
    await _seed(session, shop)
    first = await _ingest(session, shop, _post())
    again = await _ingest(session, shop, _post(captured_at="2026-12-24T09:00:00.000Z"))
    assert again.duplicate is True and again.raw_id == first.raw_id
    assert len(await _raw(session)) == 1
    assert sak.raw_key(KW.upper(), DAY) == sak.raw_key(KW, DAY)
    assert sak.raw_key(KW, DAY + timedelta(days=1)) != sak.raw_key(KW, DAY)
    assert sak.raw_key(KW, DAY) != sam.raw_key(KW, DAY)  # never the market read's key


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
    assert (calls[0]["origin"], calls[0]["source"]) == ("connector", "shopeeanalytics_keyword_page")


# -- A6: allowlist ---------------------------------------------------------------------------------


async def test_unknown_fields_are_dropped_and_no_stored_key_is_a_forbidden_one(session):
    shop = await _shop(session)
    await _seed(session, shop)
    body = _post()
    body["data"]["seller_note"] = "x"
    body["data"]["related"][0]["shop_name"] = "Cửa hàng thử"
    body["data"]["related"][0]["phone"] = "0900000000"
    await _ingest(session, shop, body)
    (row,) = await _raw(session)
    stored_keys = _keys(row.rows)
    dumped = json.dumps(row.rows, ensure_ascii=False)
    assert "seller_note" not in stored_keys and "Cửa hàng thử" not in dumped
    assert "0900000000" not in dumped
    assert not any(f in k.lower() for k in stored_keys for f in FORBIDDEN_KEY_FRAGMENTS)
    spec_keys = _keys(spec_for(SHOPEE, MARKET_SA_KEYWORD_CONNECTOR))
    assert stored_keys <= spec_keys
    assert not any(f in k.lower() for k in spec_keys for f in FORBIDDEN_KEY_FRAGMENTS)


# -- A4: refused, nothing stored -------------------------------------------------------------------


async def test_a_keyword_that_is_not_the_shops_seed_is_refused(session):
    shop = await _shop(session)
    other = await _shop(session)
    await _seed(session, shop, keyword="hạt thử", role="loai_tru")
    await _seed(session, other, keyword=OTHER)
    for keyword in (KW, OTHER, "hạt thử"):
        with pytest.raises(IngestRejected) as err:
            await _ingest(session, shop, _post(keyword))
        assert (err.value.status, err.value.code) == (422, "market_keyword_unknown")
    assert await _raw(session) == []


@pytest.mark.parametrize("version", ["0.3.50", "0.3.48", "0.3.38", "loader"])
async def test_a_post_from_a_connector_before_0351_is_refused(session, version):
    shop = await _shop(session)
    await _seed(session, shop)
    with pytest.raises(IngestRejected) as err:
        await _ingest(session, shop, _post(source_version=version))
    assert (err.value.status, err.value.code) == (403, "sa_keyword_version")
    assert await _raw(session) == []


@pytest.mark.parametrize("version", ["0.3.51", "0.3.60", "0.4.0"])
async def test_a_post_from_0351_or_newer_is_stored(session, version):
    shop = await _shop(session)
    await _seed(session, shop)
    assert (await _ingest(session, shop, _post(source_version=version))).stored is True
    assert min_version.VERSION_0_3_51 == (0, 3, 51)


@pytest.mark.parametrize("off", ["keyword_switch", "market_switch", "shop_list"])
async def test_the_switches_refuse_the_post(session, monkeypatch, off):
    shop = await _shop(session)
    await _seed(session, shop)
    if off == "keyword_switch":
        monkeypatch.setenv(sak.ENV_FLAG, "off")
    elif off == "market_switch":
        monkeypatch.setenv(market.ENV_FLAG, "0")
    else:
        monkeypatch.setenv(market.ENV_SHOPS, str(uuid.uuid4()))
    with pytest.raises(IngestRejected) as err:
        await _ingest(session, shop, _post())
    assert (err.value.status, err.value.code) == (403, "sa_keyword_disabled")
    assert await _raw(session) == []


async def test_the_sa_market_switch_does_not_govern_the_keyword_half(session, monkeypatch):
    monkeypatch.setenv(sam.ENV_FLAG, "off")
    shop = await _shop(session)
    await _seed(session, shop)
    assert (await _ingest(session, shop, _post())).stored is True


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
        await _ingest(session, shop, _post(collected_at="2026-12-26"))
    assert err.value.code == "collected_in_future"
    assert await _raw(session) == []


def _mutations() -> dict[str, dict[str, Any]]:
    ok = _post()

    def with_data(**over: Any) -> dict[str, Any]:
        body = copy.deepcopy(ok)
        body["data"].update(over)
        return body

    no_volume = copy.deepcopy(ok)
    del no_volume["data"]["volume"]
    return {
        "wrong_dataset": {**ok, "dataset": "shopeeanalytics_market"},
        "unknown_top_level_field": {**ok, "rows": []},
        "unknown_outcome": {**ok, "outcome": "maybe"},
        "ok_without_data": {**ok, "data": None},
        "blocked_with_data": {**ok, "outcome": "blocked"},
        "no_volume": no_volume,
        "volume_as_text": with_data(volume="12.300"),
        "walled_not_a_bool": with_data(walled="yes"),
        "negative_volume": with_data(volume=-1),
        "difficulty_over_100": with_data(difficulty=101),
        "bad_peak_month": with_data(peak_month="2026-13"),
        "bad_updated_on": with_data(updated_on="01/12/2026"),
        "related_not_a_list": with_data(related={"a": 1}),
        "related_without_volume": with_data(related=[{"keyword": "x"}]),
        "too_many_related": with_data(
            related=[{"keyword": f"k{n}", "volume": n} for n in range(51)]
        ),
        "no_keyword": {**ok, "keyword": "  "},
        "naive_captured_at": {**ok, "captured_at": "2026-12-24T03:00:00"},
    }


@pytest.mark.parametrize("case", sorted(_mutations()))
def test_an_unknown_shape_is_refused_by_the_schema(case):
    with pytest.raises(ValidationError) as excinfo:
        SaKeywordPost.model_validate(_mutations()[case])
    assert excinfo.value.error_count() >= 1


# -- A4: blocked / drift / error -------------------------------------------------------------------


@pytest.mark.parametrize(
    ("outcome", "reason"),
    [("blocked", "limit"), ("blocked", "captcha"), ("drift", "kw-related"), ("error", "keyword")],
)
async def test_a_non_ok_post_stores_nothing_and_never_logs_the_keyword(
    session, outcome, reason, caplog
):
    shop = await _shop(session)
    await _seed(session, shop)
    result = await _ingest(session, shop, _post(outcome=outcome, reason=reason))
    assert result.to_json() == {"outcome": outcome, "reason": reason, "stored": False, "rows": 0}
    assert await _raw(session) == []
    logged = [r for r in caplog.records if r.getMessage() == "sa_keyword_not_stored"]
    assert len(logged) == 1
    assert (logged[0].outcome, logged[0].reason) == (outcome, reason)
    assert KW not in json.dumps(
        [r.__dict__ for r in caplog.records], default=str, ensure_ascii=False
    )


async def test_an_accepted_post_never_logs_the_keyword(session, caplog):
    shop = await _shop(session)
    await _seed(session, shop)
    await _ingest(session, shop, _post())
    assert any(r.getMessage() == "sa_keyword_accepted" for r in caplog.records)
    assert KW not in json.dumps(
        [r.__dict__ for r in caplog.records], default=str, ensure_ascii=False
    )


# -- the route -------------------------------------------------------------------------------------


async def _computer(session):
    user, shop = await _shopee_tenant(session)
    await _seed(session, shop)
    await session.commit()
    app, code = await _paired_client(session, shop, user)
    return shop, app, code


async def _auth(ext, code: str, version: str | None = FIRST) -> dict[str, str]:
    paired = await ext.post("/v1/ingest/pair", json={"code": code, "platform": "shopee"})
    assert paired.status_code == 200, paired.text
    out = {"Authorization": f"Bearer {paired.json()['token']}"}
    if version is not None:
        out["X-Connector-Version"] = version
    return out


def _platform_today() -> date:
    return (datetime.now(UTC) + timedelta(hours=7)).date()


def _today_post(**over: Any) -> dict[str, Any]:
    now = datetime.now(UTC)
    return _post(collected_at=_platform_today().isoformat(), captured_at=now.isoformat(), **over)


async def test_the_route_stores_an_ok_post_once_and_answers_a_blocked_post_with_200(session):
    _shop_row, app, code = await _computer(session)
    async with client_for(app) as ext:
        auth = await _auth(ext, code)
        first = await ext.post(POST_URL, json=_today_post(), headers=auth)
        again = await ext.post(POST_URL, json=_today_post(), headers=auth)
        blocked = await ext.post(POST_URL, json=_today_post(outcome="blocked"), headers=auth)
    assert first.status_code == 200, first.text
    assert (first.json()["stored"], first.json()["duplicate"], first.json()["rows"]) == (
        True,
        False,
        1,
    )
    assert again.json()["duplicate"] is True
    assert blocked.status_code == 200
    assert blocked.json() == {"outcome": "blocked", "reason": "limit", "stored": False, "rows": 0}
    count = (await session.execute(select(func.count()).select_from(MarketUploadRaw))).scalar_one()
    assert count == 1


async def test_the_route_refuses_a_foreign_keyword_an_old_version_and_a_bad_shape(session):
    _shop_row, app, code = await _computer(session)
    async with client_for(app) as ext:
        auth = await _auth(ext, code)
        foreign = await ext.post(POST_URL, json=_today_post(keyword=OTHER), headers=auth)
        old = await ext.post(POST_URL, json=_today_post(source_version="0.3.48"), headers=auth)
        shape = await ext.post(POST_URL, json={**_today_post(), "rows": []}, headers=auth)
        # a refused keyword post never stops the SA market post (G-NOBLOCK)
        market_post = await ext.post(
            "/v1/ingest/shopee/shopeeanalytics_market",
            json={
                "dataset": "shopeeanalytics_market",
                "keyword": KW,
                "collected_at": _platform_today().isoformat(),
                "captured_at": datetime.now(UTC).isoformat(),
                "source_version": FIRST,
                "outcome": "blocked",
                "reason": "captcha",
                "data": None,
            },
            headers=auth,
        )
    assert (foreign.status_code, foreign.json()["detail"]["code"]) == (
        422,
        "market_keyword_unknown",
    )
    assert (old.status_code, old.json()["detail"]["code"]) == (403, "sa_keyword_version")
    assert (shape.status_code, shape.json()["detail"]["code"]) == (422, "invalid_body")
    assert market_post.status_code == 200, market_post.text
    assert market_post.json()["outcome"] == "blocked"
    assert (await session.execute(select(MarketUploadRaw))).first() is None


# -- A5: the keyword answer ------------------------------------------------------------------------


async def _store_read(
    session,
    keyword: str | None,
    day: date,
    *,
    source: str = "shopeeanalytics_keyword_page",
    origin: str = "connector",
) -> None:
    await raw_intake.store_raw(
        session,
        source=source,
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


async def _answer(app, code, version: str | None = FIRST) -> dict[str, Any]:
    async with client_for(app) as ext:
        auth = await _auth(ext, code, version)
        res = await ext.get(KEYWORDS_URL, headers=auth)
    assert res.status_code == 200, res.text
    return res.json()


async def test_a_0351_connector_gets_the_keyword_switch_and_the_never_read_seed_as_due(session):
    _shop_row, app, code = await _computer(session)
    answer = await _answer(app, code)
    assert (answer["sa_keyword_enabled"], answer["sa_keyword_due"]) == (True, [KW])
    # the market half's fields are unchanged
    assert (answer["enabled"], answer["sa_enabled"], answer["sa_due_keywords"]) == (
        True,
        True,
        [KW],
    )
    assert answer["due_keywords"] == [KW]


@pytest.mark.parametrize(("age", "due"), [(0, False), (5, False), (6, True), (30, True)])
async def test_a_seed_is_keyword_due_six_days_after_its_last_keyword_page_read(session, age, due):
    _shop_row, app, code = await _computer(session)
    await _store_read(session, KW, _platform_today() - timedelta(days=age))
    answer = await _answer(app, code)
    assert answer["sa_keyword_due"] == ([KW] if due else [])
    assert answer["sa_due_keywords"] == [KW]  # a keyword read is not a market read


async def test_a_market_read_does_not_empty_the_keyword_list(session):
    _shop_row, app, code = await _computer(session)
    await _store_read(session, KW, _platform_today(), source="shopeeanalytics_market")
    answer = await _answer(app, code)
    assert answer["sa_due_keywords"] == []
    assert answer["sa_keyword_due"] == [KW]


@pytest.mark.parametrize("keyword", [KW, None])
async def test_a_manual_keyword_collection_upload_does_not_count_as_a_keyword_page_read(
    session, keyword
):
    """Q252: only the keyword page's own source counts. The Ops upload
    (``shopeeanalytics_keywords``) is one file of many seeds (``keyword`` NULL) from a logged-in
    lookup: another read."""
    _shop_row, app, code = await _computer(session)
    await _store_read(
        session, keyword, _platform_today(), source="shopeeanalytics_keywords", origin="upload"
    )
    assert (await _answer(app, code))["sa_keyword_due"] == [KW]


async def test_the_keyword_list_is_capped_at_4_and_never_read_seeds_come_first(session):
    user, shop = await _shopee_tenant(session)
    keywords = [f"từ khóa thử {n:02d}" for n in range(7)]
    for n, keyword in enumerate(keywords):
        await _seed(session, shop, keyword=keyword, item=str(3000 + n))
    await session.commit()
    today = _platform_today()
    for n in range(4):  # 00..03 read long ago (00 the longest); 04..06 never
        await _store_read(session, keywords[n], today - timedelta(days=30 - n))
    app, code = await _paired_client(session, shop, user)
    due = (await _answer(app, code))["sa_keyword_due"]
    assert market.SA_KEYWORD_MAX_PER_DAY == 4
    assert due == [keywords[4], keywords[5], keywords[6], keywords[0]]


@pytest.mark.parametrize("version", ["0.3.50", "0.3.48", None])
async def test_an_older_connector_gets_the_keyword_half_off(session, version):
    _shop_row, app, code = await _computer(session)
    answer = await _answer(app, code, version)
    assert (answer["sa_keyword_enabled"], answer["sa_keyword_due"]) == (False, [])
    if version == "0.3.48":
        assert (answer["sa_enabled"], answer["sa_due_keywords"]) == (True, [KW])


@pytest.mark.parametrize("value", ["0", "false", "no", "off", "OFF"])
async def test_the_keyword_switch_off_answers_false_and_empty(session, monkeypatch, value):
    monkeypatch.setenv(sak.ENV_FLAG, value)
    _shop_row, app, code = await _computer(session)
    answer = await _answer(app, code)
    assert (answer["sa_keyword_enabled"], answer["sa_keyword_due"]) == (False, [])
    assert answer["sa_enabled"] is True


@pytest.mark.parametrize("off", ["market_switch", "shop_list", "old_connector"])
async def test_the_switched_off_market_answer_carries_the_keyword_half_off(
    session, monkeypatch, off
):
    if off == "market_switch":
        monkeypatch.setenv(market.ENV_FLAG, "0")
    elif off == "shop_list":
        monkeypatch.setenv(market.ENV_SHOPS, str(uuid.uuid4()))
    _shop_row, app, code = await _computer(session)
    answer = await _answer(app, code, "0.3.37" if off == "old_connector" else FIRST)
    assert answer["enabled"] is False
    assert (answer["sa_keyword_enabled"], answer["sa_keyword_due"]) == (False, [])


async def test_an_unreadable_raw_table_makes_every_seed_due_and_never_fails_the_answer(
    session, monkeypatch
):
    async def broken(*_a, **_k):
        raise RuntimeError("no table")

    _shop_row, app, code = await _computer(session)
    await _store_read(session, KW, _platform_today())
    monkeypatch.setattr(market, "_sa_reads", broken)
    answer = await _answer(app, code)
    assert answer["sa_keyword_due"] == [KW]
    assert answer["enabled"] is True
