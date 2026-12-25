"""SCA-B1 (spec G-1221-sc-advisor v1 §6, §9; restate D652): the Seller Centre advisor ingest,
SQLite. Post bodies are built from the SCA-P0 fixtures (the backend copy in
``tests/fixtures/web_parity/sc_advisor``, synthetic values; the Connector's copy is held equal by
``contracts/parity/connector_sc_advisor.json``) the way the Connector flattens an answer, and go
through the REAL gateway (``services.ingest.ingest``) or route.

RLS, grants and the migration run on Postgres in ``tests/integration/test_sca_b1_pg.py``; the
``ops_role`` block is a no-op here.
"""

from __future__ import annotations

import ast
import copy
import json
import re
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy import event, func, select

from juli_backend.models.sc_advisor import (
    SC_DATASETS,
    SC_OUTCOMES,
    ScCompetitorFact,
    ScCompetitorMatch,
    ScCompetitorProduct,
    ScKeywordSnapshot,
    ScReadLog,
)
from juli_backend.models.shopee_profit import PlatformItemSnapshot
from juli_backend.services import ingest as svc
from juli_backend.services.ingest import market, min_version, read_days, sc_advisor, sc_due
from juli_backend.services.ingest.gateway import IngestRejected
from juli_backend.services.ingest.rate_limit import InMemoryRateGate, set_ingest_rate_gate
from juli_backend.services.ingest.schemas import DriftReport
from juli_backend.services.ingest.status import report_drift
from juli_backend.services.privacy.payload_allowlist import (
    FORBIDDEN_KEY_FRAGMENTS,
    all_specs,
    allowlist_payload,
)
from tests.support.api import client_for
from tests.support.migration_tail import deferred_tail_down_revision
from tests.unit.test_ingest_gateway import _paired_client, _shopee_tenant

ROOT = Path(__file__).resolve().parents[2]
FIXTURES = ROOT / "tests/fixtures/web_parity/sc_advisor"
MIGRATION = ROOT / "backend/src/juli_backend/database/migrations/versions/165_sca_b1_ingest.py"
DEFERRED = ROOT / "backend/src/juli_backend/database/migrations/deferred/101_write_mode_backfill.py"
DAY = date(2026, 12, 22)  # a Tuesday; ISO week Monday 2026-12-21
NOW = datetime(2026, 12, 22, 5, 0)  # naive UTC, 12:00 VN
FIRST = "0.3.53"
KEYWORDS_URL = "/v1/ingest/market/keywords"


@pytest.fixture(autouse=True)
def gate(monkeypatch):
    set_ingest_rate_gate(InMemoryRateGate())
    monkeypatch.setenv("CONNECTOR_MIN_VERSION", "0.0.0")
    monkeypatch.delenv(market.ENV_FLAG, raising=False)
    monkeypatch.delenv(market.ENV_SHOPS, raising=False)
    yield
    set_ingest_rate_gate(None)


def _fixture(name: str) -> dict[str, Any]:
    return json.loads((FIXTURES / name).read_text("utf-8"))


# -- the Connector's flattening of an answer (the post contract SCA-C1 builds) -----------------


def keyword_rows(answer: dict[str, Any]) -> list[dict[str, Any]]:
    if answer["code"] != 0:
        return [{"code": answer["code"]}]
    if not answer.get("result"):
        return [{"code": 0}]
    rows = []
    for cat in answer["result"]:
        for rank, item in enumerate(cat["items"], start=1):
            rows.append(
                {
                    "code": 0,
                    "l1_cat_id": str(cat["l1_cat_id"]),
                    "l1_cat_title": cat["l1_cat_name"],
                    "rank": rank,
                    "keyword": item["keyword"],
                    "search_cnt": item.get("search_cnt"),
                    "score": item.get("score"),
                }
            )
    return rows


def competing_rows(request: dict[str, Any], answer: dict[str, Any]) -> list[dict[str, Any]]:
    req = {
        "own_itemid": str(request["itemid"]),
        "l2catid": str(request["l2catid"]),
        "l3catid": str(request["l3catid"]),
    }
    if answer["code"] != 0:
        return [{**req, "code": answer["code"]}]
    if not answer.get("result"):
        return [{**req, "code": 0}]
    return [
        {
            **req,
            "code": 0,
            "shopid": str(m["shopid"]),
            "itemid": str(m["itemid"]),
            "title": m.get("title"),
            "image": m.get("image"),
            "price": m.get("price"),
            "price_min": m.get("price_min"),
            "price_max": m.get("price_max"),
            "units_sold": m.get("units_sold"),
        }
        for m in answer["result"]
    ]


def _body(rows: list[dict[str, Any]], *, day: date = DAY, version: str = FIRST) -> dict[str, Any]:
    return {
        "source": "extension",
        "source_version": version,
        "captured_at": f"{day.isoformat()}T02:00:00+00:00",  # 09:00 VN
        "period": {"start": day.isoformat(), "end": day.isoformat(), "granularity": "period"},
        "rows": rows,
    }


def _all_competing(answers: dict[str, dict[str, Any]] | None = None) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for req in _fixture("competing_requests.json")["requests"]:
        answer = (answers or {}).get(req["answer"]) or _fixture(req["answer"])
        rows += competing_rows(req, answer)
    return rows


async def _post(session, shop, dataset: str, body: dict[str, Any], *, now: datetime = NOW):
    return await svc.ingest(
        session,
        shop_id=shop.id,
        platform="shopee",
        dataset=dataset,
        body=svc.IngestBody.model_validate(body),
        token_id=None,
        now=now,
    )


async def _count(session, model, **where: Any) -> int:
    stmt = select(func.count()).select_from(model)
    for key, value in where.items():
        stmt = stmt.where(getattr(model, key) == value)
    return int((await session.execute(stmt)).scalar_one())


async def _logs(session, shop_id) -> list[tuple[str, str | None, str, int | None, int]]:
    rows = (
        await session.execute(
            select(ScReadLog).where(ScReadLog.shop_id == shop_id).order_by(ScReadLog.own_item_id)
        )
    ).scalars()
    return [(r.dataset, r.own_item_id, r.outcome, r.code, r.n_rows) for r in rows]


# -- migration, models, floors -------------------------------------------------------------------


def _migration_module():
    import importlib.util

    spec = importlib.util.spec_from_file_location("mig165", MIGRATION)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_migration_165_chains_on_166_is_literal_sql_and_pins_the_model_constants():
    mig = _migration_module()
    assert mig.revision == "165_sca_b1_ingest" and len(mig.revision) <= 32
    assert mig.down_revision == "166_etl_i3_market_job"
    assert mig.SC_DATASETS == SC_DATASETS
    assert mig.SC_OUTCOMES == SC_OUTCOMES
    tree = ast.parse(MIGRATION.read_text("utf-8"))
    assert not [n for n in ast.walk(tree) if isinstance(n, ast.JoinedStr)], "f-string in SQL"
    source = MIGRATION.read_text("utf-8")
    for table in (*mig.TENANT_TABLES, *mig.OPS_TABLES):
        assert f"CREATE TABLE public.{table}" in source
        assert f"ALTER TABLE public.{table} ENABLE ROW LEVEL SECURITY" in source
        assert f"DROP TABLE IF EXISTS public.{table}" in source
    # the deferred write-mode backfill stays the tail (the current head; 167 now sits above 165)
    assert deferred_tail_down_revision() in DEFERRED.read_text("utf-8")


def test_both_datasets_are_floored_at_0_3_53_and_the_contract_file_says_so():
    assert min_version.VERSION_0_3_53 == (0, 3, 53)
    for dataset in SC_DATASETS:
        assert min_version.DATASET_FLOORS[dataset] == (0, 3, 53)
        assert not min_version.dataset_allowed(dataset, "0.3.51")
        assert not min_version.dataset_allowed(dataset, "0.3.52")  # D661: w4-reads' build
        assert min_version.dataset_allowed(dataset, FIRST)
    contract = json.loads((ROOT / "contracts/parity/connector_min_version.json").read_text())
    assert contract["dataset_floors"]["sc_top_keywords"] == [0, 3, 53]
    assert contract["dataset_floors"]["sc_competing_products"] == [0, 3, 53]


# -- producer side: Top Từ Khóa through the real gateway (G-LINKED) ------------------------------


async def test_top_keywords_fixture_through_the_gateway_stores_90_rows_dated_by_read_day(session):
    _user, shop = await _shopee_tenant(session)
    answer = _fixture("top_keywords_3x30.json")
    result = await _post(session, shop, "sc_top_keywords", _body(keyword_rows(answer)))
    assert result.rows == 90 and result.duplicate is False
    rows = (
        (
            await session.execute(
                select(ScKeywordSnapshot).where(ScKeywordSnapshot.shop_id == shop.id)
            )
        )
        .scalars()
        .all()
    )
    assert len(rows) == 90
    assert {r.read_on for r in rows} == {DAY}
    assert {r.read_week for r in rows} == {date(2026, 12, 21)}
    first = answer["result"][0]
    top = next(r for r in rows if r.l1_cat_id == str(first["l1_cat_id"]) and r.rank == 1)
    assert top.keyword == first["items"][0]["keyword"]
    assert top.search_cnt == first["items"][0]["search_cnt"]  # as read, no window claimed
    assert float(top.score) == float(first["items"][0]["score"])
    assert top.l1_cat_name == first["l1_cat_name"]
    assert await _logs(session, shop.id) == [("sc_top_keywords", None, "ok", 0, 90)]


async def test_a_same_week_re_read_updates_the_keyword_rows_and_adds_none(session):
    _user, shop = await _shopee_tenant(session)
    answer = _fixture("top_keywords_3x30.json")
    await _post(session, shop, "sc_top_keywords", _body(keyword_rows(answer)))
    later = copy.deepcopy(answer)
    later["result"][0]["items"][0]["search_cnt"] = 1
    thursday = date(2026, 12, 24)
    await _post(
        session,
        shop,
        "sc_top_keywords",
        _body(keyword_rows(later), day=thursday),
        now=datetime(2026, 12, 24, 5, 0),
    )
    assert await _count(session, ScKeywordSnapshot, shop_id=shop.id) == 90
    top = (
        await session.execute(
            select(ScKeywordSnapshot)
            .where(
                ScKeywordSnapshot.shop_id == shop.id,
                ScKeywordSnapshot.rank == 1,
                ScKeywordSnapshot.l1_cat_id == str(answer["result"][0]["l1_cat_id"]),
            )
            .execution_options(populate_existing=True)
        )
    ).scalar_one()
    assert (top.search_cnt, top.read_on) == (1, thursday)


async def test_a_same_week_re_read_with_other_keywords_replaces_the_category_set(session):
    """Nit 6: a same-week re-read naming other keywords replaces that week's set per category, so
    a week never holds more than 90; a late post OLDER than the stored read changes nothing."""
    _user, shop = await _shopee_tenant(session)
    answer = _fixture("top_keywords_3x30.json")
    await _post(session, shop, "sc_top_keywords", _body(keyword_rows(answer)))
    other = copy.deepcopy(answer)
    for cat in other["result"]:
        for item in cat["items"][:10]:
            item["keyword"] = item["keyword"] + " moi"
    thursday = DAY + timedelta(days=2)
    await _post(session, shop, "sc_top_keywords", _body(keyword_rows(other), day=thursday),
                now=NOW + timedelta(days=2))  # fmt: skip
    stored = (
        await session.execute(
            select(ScKeywordSnapshot.keyword, ScKeywordSnapshot.read_on).where(
                ScKeywordSnapshot.shop_id == shop.id
            )
        )
    ).all()
    assert len(stored) == 90
    assert {r for _k, r in stored} == {thursday}
    assert sum(k.endswith(" moi") for k, _r in stored) == 30
    # the Tuesday read posted again late (a retry): older than the stored read, so kept out
    late = _body(keyword_rows(answer), day=DAY + timedelta(days=1))
    await _post(session, shop, "sc_top_keywords", late, now=NOW + timedelta(days=3))
    assert await _count(session, ScKeywordSnapshot, shop_id=shop.id) == 90
    moi = (
        await session.execute(
            select(func.count())
            .select_from(ScKeywordSnapshot)
            .where(ScKeywordSnapshot.shop_id == shop.id, ScKeywordSnapshot.keyword.like("% moi"))
        )
    ).scalar_one()
    assert moi == 30


async def test_a_same_week_re_read_with_another_top_category_replaces_the_whole_week(session):
    """Verify-r2 nit 3: a read carries the shop's whole category set. A week read with A, B, C,
    then a later read with A, B, D holds 90 rows and nothing of C."""
    _user, shop = await _shopee_tenant(session)
    answer = _fixture("top_keywords_3x30.json")
    await _post(session, shop, "sc_top_keywords", _body(keyword_rows(answer)))
    dropped = str(answer["result"][2]["l1_cat_id"])
    other = copy.deepcopy(answer)
    other["result"][2]["l1_cat_id"] = 990199
    other["result"][2]["l1_cat_name"] = "Danh mục mẫu D"
    for item in other["result"][2]["items"]:
        item["keyword"] = item["keyword"] + " d"
    later = _body(keyword_rows(other), day=DAY + timedelta(days=2))
    await _post(session, shop, "sc_top_keywords", later, now=NOW + timedelta(days=2))
    cats = (
        await session.execute(
            select(ScKeywordSnapshot.l1_cat_id, func.count())
            .where(ScKeywordSnapshot.shop_id == shop.id)
            .group_by(ScKeywordSnapshot.l1_cat_id)
        )
    ).all()
    want = {str(answer["result"][0]["l1_cat_id"]), str(answer["result"][1]["l1_cat_id"]), "990199"}
    assert dict(cats) == {c: 30 for c in want}
    assert dropped not in dict(cats)


# -- C2 / C20: Cạnh Tranh 5 / 1 / empty and refused ---------------------------------------------


async def test_c2_five_one_and_empty_matches_are_stored_and_empty_logs_one_row(session):
    _user, shop = await _shopee_tenant(session)
    await _post(session, shop, "sc_competing_products", _body(_all_competing()))
    requests = _fixture("competing_requests.json")["requests"]
    own = [str(r["itemid"]) for r in requests]
    per_own = {
        o: await _count(session, ScCompetitorMatch, shop_id=shop.id, own_item_id=o) for o in own
    }
    assert list(per_own.values()) == [5, 1, 0]
    assert await _count(session, ScCompetitorProduct) == 6
    assert await _count(session, ScCompetitorFact) == 6
    assert await _logs(session, shop.id) == [
        ("sc_competing_products", own[0], "ok", 0, 5),
        ("sc_competing_products", own[1], "ok", 0, 1),
        ("sc_competing_products", own[2], "empty", 0, 0),
    ]
    match = (
        await session.execute(
            select(ScCompetitorMatch).where(
                ScCompetitorMatch.own_item_id == own[0], ScCompetitorMatch.rank == 2
            )
        )
    ).scalar_one()
    second = _fixture("competing_products_5.json")["result"][1]
    assert match.competitor_item_id == str(second["itemid"])
    fact = (
        await session.execute(
            select(ScCompetitorFact).where(
                ScCompetitorFact.competitor_item_id == str(second["itemid"])
            )
        )
    ).scalar_one()
    # micro-units stored as read (x100000 unscaled), the range kept
    assert (fact.price, fact.price_min, fact.price_max, fact.units_sold) == (
        second["price"],
        second["price_min"],
        second["price_max"],
        second["units_sold"],
    )
    assert fact.collected_on == DAY


@pytest.mark.parametrize("dataset", SC_DATASETS)
async def test_c20_a_refused_read_stores_no_data_row_and_one_refused_log_row(session, dataset):
    _user, shop = await _shopee_tenant(session)
    refused = _fixture("refused.handbuilt.json")
    if dataset == "sc_top_keywords":
        rows = keyword_rows(refused)
    else:
        rows = competing_rows(_fixture("competing_requests.json")["requests"][0], refused)
    await _post(session, shop, dataset, _body(rows))
    for model in (ScKeywordSnapshot, ScCompetitorMatch):
        assert await _count(session, model, shop_id=shop.id) == 0
    assert await _count(session, ScCompetitorProduct) == 0
    assert await _count(session, ScCompetitorFact) == 0
    logs = await _logs(session, shop.id)
    assert len(logs) == 1
    assert logs[0][0] == dataset and logs[0][2:] == ("refused", refused["code"], 0)


async def test_an_empty_keyword_answer_logs_one_empty_row_and_no_keyword(session):
    _user, shop = await _shopee_tenant(session)
    await _post(session, shop, "sc_top_keywords", _body(keyword_rows({"code": 0, "result": []})))
    assert await _count(session, ScKeywordSnapshot, shop_id=shop.id) == 0
    assert await _logs(session, shop.id) == [("sc_top_keywords", None, "empty", 0, 0)]


async def test_c6_a_drift_report_logs_one_drift_row_and_stores_nothing(session):
    _user, shop = await _shopee_tenant(session)
    report = DriftReport(
        platform="shopee",
        dataset="sc_competing_products",
        state="drift",
        source_version=FIRST,
        unexpected=["result.shop_score"],
    )
    await report_drift(session, shop_id=shop.id, report=report, now=NOW)
    assert await _logs(session, shop.id) == [("sc_competing_products", None, "drift", None, 0)]
    assert await _count(session, ScCompetitorMatch, shop_id=shop.id) == 0


# -- C3 / D565: the second week ------------------------------------------------------------------


async def test_c3_second_week_adds_only_facts_and_matches_and_rewrites_a_changed_listing(session):
    _user, shop = await _shopee_tenant(session)
    await _post(session, shop, "sc_competing_products", _body(_all_competing()))
    before = {
        (p.competitor_item_id): (p.detail_hash, p.last_changed_on, p.title)
        for p in (await session.execute(select(ScCompetitorProduct))).scalars()
    }
    changed = copy.deepcopy(_fixture("competing_products_5.json"))
    changed["result"][0]["title"] = "Sản phẩm tương tự mẫu 01 (đổi tên)"
    changed["result"][0]["price"] = changed["result"][0]["price"] + 100_000
    week2 = DAY + timedelta(days=7)
    await _post(
        session,
        shop,
        "sc_competing_products",
        _body(_all_competing({"competing_products_5.json": changed}), day=week2),
        now=NOW + timedelta(days=7),
    )
    assert await _count(session, ScCompetitorProduct) == 6
    assert await _count(session, ScCompetitorFact) == 12
    assert await _count(session, ScCompetitorMatch, shop_id=shop.id) == 12
    after = {
        p.competitor_item_id: (p.detail_hash, p.last_changed_on, p.title)
        for p in (
            await session.execute(
                select(ScCompetitorProduct).execution_options(populate_existing=True)
            )
        ).scalars()
    }
    renamed = str(changed["result"][0]["itemid"])
    assert after[renamed][1] == week2 and after[renamed][2].endswith("(đổi tên)")
    assert after[renamed][0] != before[renamed][0]
    for item, details in before.items():
        if item != renamed:
            assert after[item] == details  # unchanged: written once (D565)


async def test_a_same_week_canh_tranh_re_read_replaces_the_products_matches(session):
    """Fix 4 (M6): the same product re-read in the same week keeps only the newer read's
    matches, never more than 5 (the week's set is replaced, not added to)."""
    _user, shop = await _shopee_tenant(session)
    await _post(session, shop, "sc_competing_products", _body(_all_competing()))
    five = [r for r in _all_competing() if r.get("itemid")]
    own = five[0]["own_itemid"]
    first_read = [r for r in five if r["own_itemid"] == own]
    assert len(first_read) == 5
    again = [{**r, "itemid": str(int(r["itemid"]) + 7)} for r in first_read[:2]]
    await _post(session, shop, "sc_competing_products", _body(again, day=DAY + timedelta(days=1)),
                now=NOW + timedelta(days=1))  # fmt: skip
    kept = (
        await session.execute(
            select(ScCompetitorMatch.competitor_item_id, ScCompetitorMatch.rank).where(
                ScCompetitorMatch.shop_id == shop.id, ScCompetitorMatch.own_item_id == own
            )
        )
    ).all()
    assert sorted(kept, key=lambda t: t[1]) == [(again[0]["itemid"], 1), (again[1]["itemid"], 2)]
    # a third same-week read with five again: still five, not seven
    third = _body(first_read, day=DAY + timedelta(days=2))
    await _post(session, shop, "sc_competing_products", third, now=NOW + timedelta(days=2))
    assert await _count(session, ScCompetitorMatch, shop_id=shop.id, own_item_id=own) == 5


async def test_a_read_missing_a_title_keeps_the_stored_one_and_its_hash(session):
    """Nit 7: the hash is taken over the merged details, so it always matches the stored title
    and image; a read lacking the title changes nothing, and the next full read rewrites nothing."""
    _user, shop = await _shopee_tenant(session)
    rows = _all_competing()
    await _post(session, shop, "sc_competing_products", _body(rows))
    target = next(r for r in rows if r.get("itemid"))

    async def listing():
        return (
            await session.execute(
                select(ScCompetitorProduct)
                .where(ScCompetitorProduct.competitor_item_id == target["itemid"])
                .execution_options(populate_existing=True)
            )
        ).scalar_one()

    first = await listing()
    assert first.detail_hash == sc_advisor.detail_hash(first.title, first.image_hash)
    stored = (first.title, first.image_hash, first.detail_hash, first.last_changed_on)
    untitled = [{k: v for k, v in target.items() if k != "title"}]
    week2 = DAY + timedelta(days=7)
    await _post(session, shop, "sc_competing_products", _body(untitled, day=week2),
                now=NOW + timedelta(days=7))  # fmt: skip
    second = await listing()
    assert (second.title, second.image_hash, second.detail_hash, second.last_changed_on) == stored
    full = _body([target], day=week2 + timedelta(days=7))
    await _post(session, shop, "sc_competing_products", full, now=NOW + timedelta(days=14))
    third = await listing()
    assert (third.title, third.image_hash, third.detail_hash, third.last_changed_on) == stored


# -- C7: an older Connector ----------------------------------------------------------------------


@pytest.mark.parametrize("version", ["0.3.52", "0.3.51", "0.3.49", "0.3.38", "sample-1.0"])
@pytest.mark.parametrize("dataset", SC_DATASETS)
async def test_c7_an_older_connector_gets_the_plain_403_and_nothing_is_stored(
    session, version, dataset
):
    _user, shop = await _shopee_tenant(session)
    rows = (
        keyword_rows(_fixture("top_keywords_3x30.json"))
        if dataset == "sc_top_keywords"
        else _all_competing()
    )
    with pytest.raises(IngestRejected) as refused:
        await _post(session, shop, dataset, _body(rows, version=version))
    assert refused.value.status == 403 and refused.value.code == "ads_types_version"
    assert await _count(session, ScReadLog, shop_id=shop.id) == 0
    assert await _count(session, ScCompetitorFact) == 0


# -- C8: the allowlist trim through ``_ingest_specs`` --------------------------------------------


PUBLIC_COMPETING = {
    "code", "own_itemid", "l2catid", "l3catid", "shopid", "itemid", "title", "image", "price",
    "price_min", "price_max", "units_sold", "extra",
}  # fmt: skip
PUBLIC_KEYWORDS = {
    "code", "l1_cat_id", "l1_cat_title", "rank", "keyword", "search_cnt", "score", "extra",
}  # fmt: skip


def test_c8_the_allowlist_keeps_only_the_public_fields():
    specs = all_specs()
    competing = specs[("shopee", "ingest.sc_competing_products")]["rows"]
    keywords = specs[("shopee", "ingest.sc_top_keywords")]["rows"]
    assert set(competing) == PUBLIC_COMPETING
    assert set(keywords) == PUBLIC_KEYWORDS
    for key in PUBLIC_COMPETING | PUBLIC_KEYWORDS:
        assert not any(f in key.lower() for f in FORBIDDEN_KEY_FRAGMENTS), key
    body = _body(_all_competing())
    body["rows"][0] = {
        **body["rows"][0],
        "shop_name": "Cửa hàng thử",
        "seller_phone": "0900000000",
        "buyer": {"nickname": "x"},
        "extra": {"note": "free text", "rating": 4.5},
    }
    kept = allowlist_payload("shopee", "ingest.sc_competing_products", body)
    assert set(kept["rows"][0]) == PUBLIC_COMPETING
    assert kept["rows"][0]["extra"] == {"rating": 4.5}


async def test_c8_the_stored_raw_copy_holds_only_the_public_fields(session):
    from juli_backend.models.ingest import IngestRawPayload

    _user, shop = await _shopee_tenant(session)
    result = await _post(session, shop, "sc_competing_products", _body(_all_competing()))
    raw = await session.get(IngestRawPayload, result.raw_payload_id)
    keys = {k for row in raw.payload["rows"] for k in row}
    assert keys <= PUBLIC_COMPETING


# -- C9: missing fields stay NULL ----------------------------------------------------------------


async def test_c9_a_missing_price_sold_or_score_is_null_never_zero(session):
    _user, shop = await _shopee_tenant(session)
    kw = keyword_rows(_fixture("top_keywords_3x30.json"))
    kw[0].pop("score")
    kw[0].pop("search_cnt")
    await _post(session, shop, "sc_top_keywords", _body(kw))
    competing = _all_competing()
    for field in ("price", "price_min", "price_max", "units_sold", "title"):
        competing[0].pop(field)
    await _post(session, shop, "sc_competing_products", _body(competing))
    first = (
        await session.execute(
            select(ScKeywordSnapshot).where(ScKeywordSnapshot.keyword == kw[0]["keyword"])
        )
    ).scalar_one()
    assert first.score is None and first.search_cnt is None
    fact = (
        await session.execute(
            select(ScCompetitorFact).where(
                ScCompetitorFact.competitor_item_id == competing[0]["itemid"]
            )
        )
    ).scalar_one()
    assert (fact.price, fact.price_min, fact.price_max, fact.units_sold) == (None,) * 4
    listing = (
        await session.execute(
            select(ScCompetitorProduct).where(
                ScCompetitorProduct.competitor_item_id == competing[0]["itemid"]
            )
        )
    ).scalar_one()
    assert listing.title is None


# -- whole-post rules ----------------------------------------------------------------------------


async def test_the_whole_post_rules_refuse_before_anything_is_stored(session):
    _user, shop = await _shopee_tenant(session)
    kw = keyword_rows(_fixture("top_keywords_3x30.json"))
    six = _all_competing() + [
        {**_all_competing()[0], "itemid": "5000000099", "shopid": "300000099"}
    ]
    cases = [
        (
            "sc_top_keywords",
            {**_body(kw), "period": {**_body(kw)["period"], "start": "2026-12-21"}},
        ),
        ("sc_top_keywords", _body([*kw, {"code": 0}])),
        ("sc_top_keywords", _body(kw + [{**kw[0], "l1_cat_id": "1", "keyword": "x"}] * 1)),
        ("sc_competing_products", _body(six)),
        ("sc_competing_products", _body([])),
    ]
    codes = []
    for dataset, body in cases:
        with pytest.raises(IngestRejected) as refused:
            await _post(session, shop, dataset, body)
        codes.append(refused.value.code)
    assert codes[1:] == [
        "sc_marker_not_alone",
        "sc_too_many_keywords",
        "sc_too_many_matches",
        "sc_read_missing",
    ]
    assert codes[0] in {"period_too_long", "sc_period_not_read_day"}
    assert await _count(session, ScReadLog, shop_id=shop.id) == 0


def test_a_period_that_is_not_the_vn_read_day_is_refused():
    body = svc.IngestBody.model_validate(
        {**_body([{"code": 0}]), "captured_at": "2026-12-22T18:00:00+00:00"}  # 23-12 01:00 VN
    )
    problem = sc_advisor.check_post("sc_top_keywords", [object()], body)
    assert problem is not None and problem.code == "sc_period_not_read_day"


# -- C10: market.enabled false -------------------------------------------------------------------


async def test_c10_market_switched_off_still_stores_sc_rows_and_serves_sc_enabled(
    session, monkeypatch
):
    monkeypatch.setenv(market.ENV_FLAG, "0")
    user, shop = await _shopee_tenant(session)
    await _post(
        session, shop, "sc_top_keywords", _body(keyword_rows(_fixture("top_keywords_3x30.json")))
    )
    assert await _count(session, ScKeywordSnapshot, shop_id=shop.id) == 90
    await session.commit()
    app, code = await _paired_client(session, shop, user)
    answer = await _answer(app, code, FIRST)
    assert answer["enabled"] is False  # ETL-I2's search stays off
    assert answer["sc_enabled"] is True
    # the stored ok read (2026-12-22) counts only in its own VN week
    this_week = sc_advisor.week_of(sc_advisor.read_day(datetime.now(UTC)))
    assert answer["sc_keywords_due"] is (this_week != sc_advisor.week_of(DAY))


async def _auth(ext, code: str, version: str | None) -> dict[str, str]:
    paired = await ext.post("/v1/ingest/pair", json={"code": code, "platform": "shopee"})
    assert paired.status_code == 200, paired.text
    out = {"Authorization": f"Bearer {paired.json()['token']}"}
    if version is not None:
        out["X-Connector-Version"] = version
    return out


async def _answer(app, code: str, version: str | None) -> dict[str, Any]:
    async with client_for(app) as ext:
        res = await ext.get(KEYWORDS_URL, headers=await _auth(ext, code, version))
    assert res.status_code == 200, res.text
    return res.json()


@pytest.mark.parametrize("version", ["0.3.52", "0.3.51", "0.3.49", "0.3.48", None])
async def test_an_older_connector_gets_the_sc_off_answer(session, version):
    user, shop = await _shopee_tenant(session)
    await session.commit()
    app, code = await _paired_client(session, shop, user)
    answer = await _answer(app, code, version)
    assert (answer["sc_enabled"], answer["sc_due_items"], answer["sc_keywords_due"]) == (
        False,
        [],
        False,
    )


# -- the due list --------------------------------------------------------------------------------


async def _snapshot(session, shop, item: str, *, path=("100100", "100200", "100300"), status=None,
                    at: datetime = NOW - timedelta(days=1)) -> None:  # fmt: skip
    session.add(
        PlatformItemSnapshot(
            shop_id=shop.id,
            platform="shopee",
            item_id=item,
            variation_id="",
            captured_at=at,
            category_path=list(path),
            status=status,
            source="extension",
            source_rank=2,
        )
    )
    await session.flush()


async def test_due_list_never_read_first_cap_10_seven_days_and_active_only(session):
    _user, shop = await _shopee_tenant(session)
    for n in range(1, 15):
        await _snapshot(session, shop, str(20_000 + n))
    await _snapshot(session, shop, "29001", status="unlisted")
    await _snapshot(session, shop, "29002", path=("100100", "100200"))  # no L3: cannot ask
    await _snapshot(session, shop, "29003", at=NOW - timedelta(days=40))  # not seen lately
    # an item unlisted in its NEWEST snapshot is not active even if an older one was
    await _snapshot(session, shop, "29004", at=NOW - timedelta(days=3))
    await _snapshot(session, shop, "29004", status="unlisted", at=NOW - timedelta(days=2))
    logs = [
        ("20001", "ok", NOW - timedelta(days=2)),  # read 2 days ago: not due
        ("20002", "empty", NOW - timedelta(days=3)),  # empty counts as read: not due
        ("20003", "refused", NOW - timedelta(days=1)),  # refused does not count: due
        ("20004", "ok", NOW - timedelta(days=7)),  # 7 VN days ago: due, after never-read
        ("20005", "ok", NOW - timedelta(days=9)),  # older still: due before 20004
    ]
    for item, outcome, at in logs:
        session.add(
            ScReadLog(
                shop_id=shop.id,
                dataset="sc_competing_products",
                own_item_id=item,
                read_at=at,
                outcome=outcome,
                code=0,
                n_rows=0,
            )
        )
    await session.flush()
    fields = await sc_due.due_fields(session, shop.id, NOW)
    items = [d["itemid"] for d in fields["sc_due_items"]]
    never = [str(20_000 + n) for n in range(6, 15)] + ["20003"]
    assert len(items) == sc_due.MAX_ITEMS_PER_RUN == 10
    assert items == sorted(never)
    assert fields["sc_due_items"][0] == {
        "itemid": "20003",
        "l2catid": "100200",
        "l3catid": "100300",
    }
    assert not {"20001", "20002", "29001", "29002", "29003", "29004"} & set(items)
    # with room, the read-long-ago products follow, oldest first
    sc_due_cap = sc_due.MAX_ITEMS_PER_RUN
    try:
        sc_due.MAX_ITEMS_PER_RUN = 50
        wide = [
            d["itemid"] for d in (await sc_due.due_fields(session, shop.id, NOW))["sc_due_items"]
        ]
    finally:
        sc_due.MAX_ITEMS_PER_RUN = sc_due_cap
    assert wide == sorted(never) + ["20005", "20004"]


async def test_the_category_comes_from_the_newest_snapshot_that_names_one(session):
    """Owner S3 probe: most item-level snapshots carry ``category_path = []``. The status still
    comes from the newest snapshot; L2/L3 from the newest one with a 3+ level path."""
    _user, shop = await _shopee_tenant(session)
    old, older = NOW - timedelta(days=5), NOW - timedelta(days=60)
    # newest []; an older row names the category (and an even older one an outdated category)
    await _snapshot(session, shop, "30001", path=("1", "2", "3"), at=older)
    await _snapshot(session, shop, "30001", path=("100100", "100200", "100300"), at=old)
    await _snapshot(session, shop, "30001", path=(), status="normal")
    # newest unlisted, older rows with a path: not due
    await _snapshot(session, shop, "30002", at=old)
    await _snapshot(session, shop, "30002", path=(), status="unlisted")
    # never a 3+ level path: cannot be asked
    await _snapshot(session, shop, "30003", path=(), at=old)
    await _snapshot(session, shop, "30003", path=("100100", "100200"))
    # seen only 60 days ago: not active
    await _snapshot(session, shop, "30004", at=older)
    found = await read_days.advisor_candidates(
        session, shop.id, NOW - timedelta(days=sc_due.ACTIVE_SEEN_DAYS)
    )
    assert found == [
        ("30001", "normal", ["100100", "100200", "100300"]),
        ("30002", "unlisted", ["100100", "100200", "100300"]),
        ("30003", None, None),
    ]
    fields = await sc_due.due_fields(session, shop.id, NOW)
    assert fields["sc_due_items"] == [{"itemid": "30001", "l2catid": "100200", "l3catid": "100300"}]


async def test_a_newer_two_level_path_does_not_hide_an_older_three_level_one(session):
    """Verify-r2 nit 1: the advisor needs L2 and L3, so the category comes from the newest path
    that names both. A newer 2-level path loses to an older 3-level one (the SQL filter is "two
    commas", i.e. 3+ elements; one comma would pick the 2-level row and lose the category)."""
    _user, shop = await _shopee_tenant(session)
    await _snapshot(session, shop, "31001", path=("100100", "100200", "100300"),
                    at=NOW - timedelta(days=9))  # fmt: skip
    await _snapshot(session, shop, "31001", path=("100100", "100200"), at=NOW - timedelta(days=4))
    await _snapshot(session, shop, "31001", path=())
    found = await read_days.advisor_candidates(
        session, shop.id, NOW - timedelta(days=sc_due.ACTIVE_SEEN_DAYS)
    )
    assert found == [("31001", None, ["100100", "100200", "100300"])]
    fields = await sc_due.due_fields(session, shop.id, NOW)
    assert fields["sc_due_items"] == [{"itemid": "31001", "l2catid": "100200", "l3catid": "100300"}]


async def test_keywords_are_due_until_an_ok_read_this_vn_week(session):
    _user, shop = await _shopee_tenant(session)
    assert (await sc_due.due_fields(session, shop.id, NOW))["sc_keywords_due"] is True
    session.add(
        ScReadLog(
            shop_id=shop.id,
            dataset="sc_top_keywords",
            read_at=NOW - timedelta(hours=1),
            outcome="empty",
            code=0,
            n_rows=0,
        )  # fmt: skip
    )
    await session.flush()
    assert (await sc_due.due_fields(session, shop.id, NOW))["sc_keywords_due"] is True
    session.add(
        ScReadLog(
            shop_id=shop.id,
            dataset="sc_top_keywords",
            read_at=NOW - timedelta(days=1),
            outcome="ok",
            code=0,
            n_rows=90,
        )  # fmt: skip
    )
    await session.flush()
    assert (await sc_due.due_fields(session, shop.id, NOW))["sc_keywords_due"] is False
    next_monday = datetime(2026, 12, 28, 2, 0)
    assert (await sc_due.due_fields(session, shop.id, next_monday))["sc_keywords_due"] is True


async def test_g_linked_the_due_list_reads_the_log_the_gateway_writes(session):
    _user, shop = await _shopee_tenant(session)
    requests = _fixture("competing_requests.json")["requests"]
    for req in requests:
        await _snapshot(
            session, shop, str(req["itemid"]), path=("1", str(req["l2catid"]), str(req["l3catid"]))
        )
    before = await sc_due.due_fields(session, shop.id, NOW)
    assert {d["itemid"] for d in before["sc_due_items"]} == {str(r["itemid"]) for r in requests}
    await _post(session, shop, "sc_competing_products", _body(_all_competing()))
    after = await sc_due.due_fields(session, shop.id, NOW)
    assert after["sc_due_items"] == []  # ok, ok and empty: all read this week


# -- G-SPEED: the queries the sc fields add -------------------------------------------------------


async def test_g_speed_the_sc_fields_add_exactly_two_named_queries(session):
    user, shop = await _shopee_tenant(session)
    await session.commit()
    app, code = await _paired_client(session, shop, user)
    engine = session.get_bind()
    statements: list[str] = []

    def _record(conn, cursor, statement, params, context, executemany):
        statements.append(statement)

    async with client_for(app) as ext:
        token = (await _auth(ext, code, None))["Authorization"]

    async def _run(version: str) -> list[str]:
        async with client_for(app) as ext:
            auth = {"Authorization": token, "X-Connector-Version": version}
            statements.clear()
            event.listen(engine, "before_cursor_execute", _record)
            try:
                res = await ext.get(KEYWORDS_URL, headers=auth)
            finally:
                event.remove(engine, "before_cursor_execute", _record)
        assert res.status_code == 200
        return list(statements)

    # the token lookup (and its throttled ``last_used_at`` stamp) is auth, not the answer
    off, on = (
        [s for s in run if "ingest_tokens" not in s]
        for run in (await _run("0.3.52"), await _run(FIRST))
    )
    added = [s for s in on if s not in off]
    assert len(on) - len(off) == 2
    assert len(added) == 2
    assert any("platform_item_snapshots" in s for s in added)
    assert any("sc_read_log" in s for s in added)


# -- C18: 4 simulated weeks x 50 products ---------------------------------------------------------


async def test_c18_four_weeks_of_50_products_stay_within_the_bounds(session):
    _user, shop = await _shopee_tenant(session)
    answer = _fixture("top_keywords_3x30.json")
    five = _fixture("competing_products_5.json")["result"]
    for week in range(4):
        day = date(2026, 11, 30) + timedelta(days=7 * week)
        now = datetime.combine(day, datetime.min.time()) + timedelta(hours=5)
        kw = keyword_rows(answer)
        for row in kw:
            row["search_cnt"] = row["search_cnt"] + week  # a new read each week
        await _post(session, shop, "sc_top_keywords", _body(kw, day=day), now=now)
        # a same-week re-read the next day of the same keywords adds nothing
        bumped = [{**r, "search_cnt": r["search_cnt"] + 1} for r in kw]
        await _post(
            session, shop, "sc_top_keywords",
            _body(bumped, day=day + timedelta(days=1)),
            now=now + timedelta(days=1),
        )  # fmt: skip
        for batch in range(5):  # 10 products per run, 50 per week
            rows: list[dict[str, Any]] = []
            for p in range(batch * 10, batch * 10 + 10):
                req = {"itemid": 10_000 + p, "l2catid": 1, "l3catid": 2}
                # every product sees the same 5 competitors (shared listings)
                matched = [{**m, "units_sold": m["units_sold"] + week} for m in five]
                rows += competing_rows(req, {"code": 0, "result": matched})
            await _post(session, shop, "sc_competing_products", _body(rows, day=day), now=now)
    weeks = (
        await session.execute(
            select(ScKeywordSnapshot.read_week, func.count())
            .where(ScKeywordSnapshot.shop_id == shop.id)
            .group_by(ScKeywordSnapshot.read_week)
        )
    ).all()
    assert len(weeks) == 4 and all(n <= 90 for _w, n in weeks)
    per_product_week = (
        await session.execute(
            select(
                ScCompetitorMatch.own_item_id, ScCompetitorMatch.read_week, func.count()
            ).group_by(ScCompetitorMatch.own_item_id, ScCompetitorMatch.read_week)
        )
    ).all()
    assert len(per_product_week) == 200 and all(n <= 5 for *_k, n in per_product_week)
    assert await _count(session, ScCompetitorMatch) <= 1000
    facts = await _count(session, ScCompetitorFact)
    assert facts <= 1000 and facts == 5 * 4  # shared listings: 5 per read day
    assert await _count(session, ScCompetitorProduct) == 5  # details written once
    changed = (
        await session.execute(
            select(func.count()).where(ScCompetitorProduct.last_changed_on != date(2026, 11, 30))
        )
    ).scalar_one()
    assert changed == 0


# -- C12: one writer per table --------------------------------------------------------------------


_SC_MODELS = ("ScKeywordSnapshot", "ScCompetitorProduct", "ScCompetitorMatch",
              "ScCompetitorFact", "ScReadLog")  # fmt: skip
_SC_TABLES = ("sc_keyword_snapshots", "sc_competitor_products", "sc_competitor_matches",
              "sc_competitor_facts", "sc_read_log")  # fmt: skip
#: a write of one of the five tables: Core insert/update/delete, raw SQL, or an ORM row built for
#: ``session.add`` / ``add_all`` / ``merge`` (constructing the model is the ORM write's only sign)
_SC_WRITE = re.compile(
    r"(insert|update|delete)\(\s*(" + "|".join(_SC_MODELS) + r")\b|"
    r"(INSERT INTO|UPDATE|DELETE FROM)\s+(public\.)?(" + "|".join(_SC_TABLES) + r")\b|"
    r"(?<!class )\b(" + "|".join(_SC_MODELS) + r")\("
)


@pytest.mark.parametrize(
    ("line", "write"),
    [
        ("session.add(ScReadLog(shop_id=shop_id, outcome='ok'))", "ScReadLog("),
        ("session.add_all([ScCompetitorMatch(rank=1)])", "ScCompetitorMatch("),
        ("await session.merge(ScCompetitorFact(units_sold=1))", "ScCompetitorFact("),
        ("await session.execute(insert(ScKeywordSnapshot).values(rows))",
         "insert(ScKeywordSnapshot"),
        ("text('DELETE FROM public.sc_competitor_matches WHERE true')",
         "DELETE FROM public.sc_competitor_matches"),
        ("class ScReadLog(Base):", None),  # the model's own definition is not a write
    ],
)  # fmt: skip
def test_c12_the_writer_scan_sees_orm_core_and_raw_writes(line, write):
    found = _SC_WRITE.search(line)
    assert (found.group(0) if found else None) == write


def test_c12_every_write_of_the_five_tables_lives_in_one_file():
    writers = set()
    backend = ROOT / "backend/src/juli_backend"
    defined = backend / "models/sc_advisor.py"  # the class statements themselves
    for path in backend.rglob("*.py"):
        if "migrations" in path.parts or path == defined:
            continue
        if _SC_WRITE.search(path.read_text("utf-8")):
            writers.add(path.relative_to(ROOT).as_posix())
    assert writers == {"backend/src/juli_backend/repositories/sc_advisor.py"}


def test_week_key_is_the_monday_of_the_vn_read_day():
    assert sc_advisor.read_day(datetime(2026, 12, 27, 17, 30, tzinfo=UTC)) == date(2026, 12, 28)
    assert sc_advisor.week_of(date(2026, 12, 27)) == date(2026, 12, 21)
    assert sc_advisor.week_of(date(2026, 12, 28)) == date(2026, 12, 28)
