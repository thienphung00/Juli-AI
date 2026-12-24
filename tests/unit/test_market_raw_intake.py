"""ETL-I1: the market intake lands raw, once (spec G-1217-etl v7 §11.1 ETL-I1, D493, Q222).

- the ShopeeAnalytics market-tool CSV parses as exported (BOM, quoted commas, plain numbers);
  a blank cell is NULL and a 0 stays 0 (ADR-119); the shop cell is kept as given; the ids come
  from the product link;
- the collected date and keyword come from the upload form, the file name is the fallback, and
  no date anywhere is refused (never today);
- the header must be the known columns: an unknown or a missing required column is refused
  naming them; a missing optional column is stored as NULL (G-NOBLOCK);
- one raw row per upload, with source, date, keyword, uploader and file hash; the same file
  again adds nothing and answers the earlier upload's id;
- the keyword collection upload also lands raw, and its ``market_keyword_metrics`` rows are
  what ``metric_rows`` makes of the records (unchanged);
- the one upload route (D600) is Ops-operator only and audited with counts only;
- migration 161: alembic-sized id on 160, one head, the deferred tail moved, literal SQL,
  additive, the raw table Ops-only, and t2's schema (Q223): two nullable listing columns and
  the per-shop pins table.

Synthetic fixtures only: the shape of the logged-out market-tool capture (D601) with invented
shops, titles and ids.
"""

from __future__ import annotations

import importlib.util
import re
import sys
import uuid
from datetime import date, datetime
from pathlib import Path

import pytest
from sqlalchemy import func, select

from juli_backend.database.tenant_scoped_tables import TABLE_CLASSIFICATION_MAP
from juli_backend.features.market.models.market import (
    RAW_ORIGINS,
    RAW_SOURCE_KEYWORDS,
    RAW_SOURCE_MARKET_TOOL,
    MarketKeywordMetric,
    MarketListingSnapshot,
    MarketUploadRaw,
    ShopCompetitorPin,
)
from juli_backend.features.market.repositories.raw_uploads import MarketUploadRawRepo
from juli_backend.features.market.services import raw_intake
from juli_backend.features.market.services.keywords import collection
from juli_backend.features.market.services.market_tool import csv_export
from juli_backend.models.ops import OpsAuditLog
from juli_backend.services.privacy import payload_allowlist
from tests.support.migration_tail import deferred_tail_down_revision

REPO = Path(__file__).resolve().parents[2]
MIGRATIONS = REPO / "backend/src/juli_backend/database/migrations"
MIGRATION = MIGRATIONS / "versions/161_etl_i1_market_raw.py"
DEFERRED = MIGRATIONS / "deferred/101_write_mode_backfill.py"
NOW = datetime(2026, 12, 23, 3, 0)
DAY = date(2026, 12, 23)
F_STRING = re.compile(r"(?<![\w'])f[\"']")

HEADER = (
    "Tên sản phẩm,Shop,Link sản phẩm,Giá hiện tại (đ),Đã bán 30 ngày,"
    "Doanh thu 30 ngày (đ),Đánh giá,Ngày theo dõi,Hoa hồng (%),Nhịp bán (lần),Biến động giá (%)"
)
#: Invented rows in the export's shape: a mall suffix on the shop cell, a quoted title with a
#: comma, a blank ``Nhịp bán``, a tracked row with a real 0 ``Biến động giá`` (Beta, 30 days) and
#: an untracked row (Gamma, ``Ngày theo dõi`` 0) whose 0 ``Biến động giá`` is unknown.
ROWS = [
    "Bình giữ nhiệt Alpha 500ml,Alpha Official Store (Cửa hàng chính hãng),"
    "https://shopee.vn/product/1000001/2000000001,259000,120,31080000,4.9,89,7.5,0.95,16.33",
    '"Bình giữ nhiệt Beta 1L, thép không gỉ",Beta Gia Dụng,'
    "https://shopee.vn/product/1000002/2000000002,99000,45,4455000,4.7,30,3,,0",
    "Ly giữ nhiệt Gamma,Gamma Shop,"
    "https://shopee.vn/product/1000003/2000000003,150000,0,0,5,0,0,,0",
]
CSV_TEXT = "﻿" + "\n".join([HEADER, *ROWS]) + "\n"
FILE_NAME = "thi-truong-binh-giu-nhiet-2026-12-23.csv"


def _module(path: Path, name: str):
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


# =========================================================================== the CSV parser


def test_the_export_parses_with_its_bom_quoted_comma_ids_and_shop_cell_as_given():
    rows = csv_export.parse_csv(CSV_TEXT)
    assert len(rows) == 3
    first, second, third = rows
    assert first == {
        "title": "Bình giữ nhiệt Alpha 500ml",
        "shop": "Alpha Official Store (Cửa hàng chính hãng)",
        "link": "https://shopee.vn/product/1000001/2000000001",
        "platform_shop_id": "1000001",
        "platform_item_id": "2000000001",
        "price": 259000,
        "sold_30d": 120,
        "revenue_30d": 31080000,
        "rating": 4.9,
        "days_tracked": 89,
        "commission_pct": 7.5,
        "sales_rhythm": 0.95,
        "price_change_pct": 16.33,
    }
    assert second["title"] == "Bình giữ nhiệt Beta 1L, thép không gỉ"
    assert (second["platform_shop_id"], second["platform_item_id"]) == ("1000002", "2000000002")
    assert third["days_tracked"] == 0


def test_a_blank_cell_is_null_and_a_zero_stays_zero():
    _, second, third = csv_export.parse_csv(CSV_TEXT)
    assert second["sales_rhythm"] is None and "sales_rhythm" in second
    assert (third["sold_30d"], third["revenue_30d"], third["commission_pct"]) == (0, 0, 0)
    assert third["sales_rhythm"] is None


def test_an_untracked_row_has_null_history_and_a_tracked_row_keeps_a_real_zero():
    _, tracked, untracked = csv_export.parse_csv(CSV_TEXT)
    assert tracked["days_tracked"] == 30 and tracked["price_change_pct"] == 0
    assert untracked["days_tracked"] == 0
    assert untracked["price_change_pct"] is None and untracked["sales_rhythm"] is None
    row = {"days_tracked": 0, "price_change_pct": 0, "sales_rhythm": 0, "price": 5}
    assert csv_export.untracked_history_is_null(row) == {
        "days_tracked": 0,
        "price_change_pct": None,
        "sales_rhythm": None,
        "price": 5,
    }
    unknown = {"days_tracked": None, "price_change_pct": 0, "sales_rhythm": None}
    assert csv_export.untracked_history_is_null(dict(unknown)) == unknown


def test_the_bom_is_optional_and_crlf_lines_parse_the_same():
    plain = CSV_TEXT.lstrip("﻿").replace("\n", "\r\n")
    assert csv_export.parse_csv(plain) == csv_export.parse_csv(CSV_TEXT)


def test_a_link_that_is_not_a_product_link_keeps_the_link_and_no_ids():
    text = HEADER + "\nTitle X,Shop X,https://shopee.vn/some-slug-i.1.2,1,1,1,1,1,1,1,1\n"
    (row,) = csv_export.parse_csv(text)
    assert row["link"] == "https://shopee.vn/some-slug-i.1.2"
    assert row["platform_shop_id"] is None and row["platform_item_id"] is None


def test_a_long_text_cell_is_stored_whole_as_given():
    title = "Bình giữ nhiệt " + "x" * 700
    shop = "Shop " + "y" * 600 + " (Cửa hàng chính hãng)"
    text = HEADER + f'\n"{title}","{shop}",https://shopee.vn/product/1/2,1,1,1,1,1,1,1,1\n'
    (row,) = csv_export.parse_csv(text)
    assert row["title"] == title and row["shop"] == shop


def test_an_unknown_or_missing_required_column_is_refused_naming_them():
    renamed = HEADER.replace("Tên sản phẩm", "Tên SP")
    with pytest.raises(csv_export.MarketCsvError) as caught:
        csv_export.parse_csv("\n".join([renamed, *ROWS]))
    assert caught.value.missing == ["Tên sản phẩm"]
    assert caught.value.unexpected == ["Tên SP"]
    assert "Tên sản phẩm" in str(caught.value) and "Tên SP" in str(caught.value)


def test_a_missing_optional_column_is_stored_as_null_not_refused():
    header = HEADER.replace(",Nhịp bán (lần)", "")
    body = "Title X,Shop X,https://shopee.vn/product/1/2,1000,5,5000,4.5,10,2,1.5"
    (row,) = csv_export.parse_csv(header + "\n" + body)
    assert row["sales_rhythm"] is None
    assert row["price_change_pct"] == 1.5


def test_a_number_cell_that_is_not_a_number_is_refused_with_its_row_and_column():
    bad = ROWS[0].replace(",259000,", ",259.000đ,")
    with pytest.raises(csv_export.MarketCsvError) as caught:
        csv_export.parse_csv("\n".join([HEADER, bad]))
    assert caught.value.errors == ["row 2: Giá hiện tại (đ): not a plain number"]


def test_an_empty_file_or_one_without_rows_is_refused():
    with pytest.raises(csv_export.MarketCsvError) as empty:
        csv_export.parse_csv("")
    with pytest.raises(csv_export.MarketCsvError) as no_rows:
        csv_export.parse_csv(HEADER + "\n")
    assert "empty" in str(empty.value) and "no rows" in str(no_rows.value)


def test_the_form_wins_and_the_file_name_is_the_fallback():
    meta = csv_export.resolve_meta(FILE_NAME, keyword="  Bình  Giữ Nhiệt ", collected_on=None)
    assert (meta.keyword, meta.collected_on) == ("bình giữ nhiệt", DAY)
    meta = csv_export.resolve_meta(FILE_NAME, keyword=None, collected_on=date(2026, 12, 20))
    assert (meta.keyword, meta.collected_on) == ("binh giu nhiet", date(2026, 12, 20))
    meta = csv_export.resolve_meta(None, keyword="ly", collected_on=DAY)
    assert (meta.keyword, meta.collected_on) == ("ly", DAY)
    meta = csv_export.resolve_meta("export.csv", keyword=None, collected_on=DAY)
    assert meta.keyword is None


@pytest.mark.parametrize("file_name", [None, "export.csv", "thi-truong-ly.csv"])
def test_no_date_in_the_form_or_the_file_name_is_refused_never_today(file_name):
    with pytest.raises(csv_export.MissingCollectedOn) as excinfo:
        csv_export.resolve_meta(file_name, keyword="ly", collected_on=None)
    assert "no collected date" in str(excinfo.value)


# =========================================================================== store (repo + service)


def _record(seed="bình giữ nhiệt", day=DAY):
    return {
        "source": "shopeeanalytics",
        "collected_on": day.isoformat(),
        "seed": seed,
        "status": "ok",
        "total_volume": 500,
        "rows": [
            {
                "keyword": seed,
                "volume": 400,
                "cpc_min": 100,
                "cpc_max": 900,
                "difficulty": 20,
                "competition": 30,
                "opportunity": None,
            },
            {
                "keyword": f"{seed} 1l",
                "volume": 0,
                "cpc_min": None,
                "cpc_max": None,
                "difficulty": None,
                "competition": None,
                "opportunity": None,
            },
        ],
    }


async def test_one_raw_row_per_upload_and_the_same_file_again_adds_nothing(session):
    rows = [_record(), _record("ly giữ nhiệt")]
    digest = raw_intake.content_sha256("one keyword file")
    staff = uuid.uuid4()
    first = await raw_intake.store_raw(
        session,
        source=RAW_SOURCE_KEYWORDS,
        collected_on=DAY,
        keyword="bình giữ nhiệt",
        uploaded_by=staff,
        file_name="keywords.jsonl",
        file_sha256=digest,
        rows=rows,
        now=NOW,
    )
    again = await raw_intake.store_raw(
        session,
        source=RAW_SOURCE_KEYWORDS,
        collected_on=date(2026, 12, 24),
        keyword="other",
        uploaded_by=uuid.uuid4(),
        file_name="renamed.jsonl",
        file_sha256=digest,
        rows=rows,
        now=NOW,
    )
    assert (first.duplicate, again.duplicate) == (False, True)
    assert again.id == first.id and again.rows == first.rows == 2
    assert await session.scalar(select(func.count()).select_from(MarketUploadRaw)) == 1
    stored = await MarketUploadRawRepo(session).find_by_hash(RAW_SOURCE_KEYWORDS, digest)
    assert stored is not None
    assert (stored.source, stored.collected_on, stored.keyword) == (
        "shopeeanalytics_keywords",
        DAY,
        "bình giữ nhiệt",
    )
    assert (stored.uploaded_by, stored.file_name, stored.row_count) == (staff, "keywords.jsonl", 2)
    assert stored.file_sha256 == digest and len(digest) == 64
    assert stored.platform == "shopee" and stored.created_at == NOW
    # missing is null, a written 0 stays 0 (ADR-119)
    second_row = stored.rows[0]["rows"][1]
    assert second_row["cpc_min"] is None and second_row["volume"] == 0


async def test_the_same_bytes_under_the_other_source_are_a_different_upload(session):
    kwargs = dict(
        collected_on=DAY,
        keyword=None,
        uploaded_by=None,
        file_name=None,
        file_sha256="a" * 64,
        rows=[],
        now=NOW,
    )
    a = await raw_intake.store_raw(session, source=RAW_SOURCE_MARKET_TOOL, **kwargs)
    b = await raw_intake.store_raw(session, source=RAW_SOURCE_KEYWORDS, **kwargs)
    assert a.id != b.id and not b.duplicate


def test_the_hash_ignores_a_leading_bom_so_the_page_decoding_does_not_matter():
    assert raw_intake.content_sha256("\ufeffabc") == raw_intake.content_sha256("abc")
    assert raw_intake.content_sha256("abc") != raw_intake.content_sha256("abd")


async def test_an_unknown_source_is_refused(session):
    with pytest.raises(ValueError) as excinfo:
        await raw_intake.store_raw(
            session,
            source="shopeeanalytics",
            collected_on=DAY,
            keyword=None,
            uploaded_by=None,
            file_name=None,
            file_sha256="b" * 64,
            rows=[],
            now=NOW,
        )
    assert "unknown raw market source" in str(excinfo.value)


# =========================================================================== privacy allowlist


def test_the_market_tool_allowlist_keeps_every_parsed_column_and_drops_anything_else():
    rows = csv_export.parse_csv(CSV_TEXT)
    smuggled = [{**rows[0], "buyer_phone": "0900000000"}, *rows[1:]]
    kept = payload_allowlist.allowlist_payload(
        payload_allowlist.SHOPEE, payload_allowlist.MARKET_TOOL_CSV, {"rows": smuggled}
    )
    assert kept == {"rows": rows}


def test_the_keyword_allowlist_keeps_the_collection_format_and_drops_anything_else():
    record = _record()
    smuggled = {**record, "buyer_phone": "0900000000"}
    kept = payload_allowlist.allowlist_payload(
        payload_allowlist.SHOPEE,
        payload_allowlist.MARKET_KEYWORD_COLLECTION,
        {"rows": [smuggled]},
    )
    assert kept == {"rows": [record]}


# =========================================================================== the one upload route


async def _ops_client(session, monkeypatch, role):
    from juli_backend.api.routes.ops import get_ops_user
    from juli_backend.core.security import get_current_user
    from juli_backend.models.ops import OpsStaff
    from tests.support.api import build_app
    from tests.support.builders import make_user

    monkeypatch.setenv("OPS_CF_ACCESS_BYPASS", "1")
    monkeypatch.setenv("ENVIRONMENT", "development")
    email = f"{role}-{uuid.uuid4().hex[:6]}@app-juli.com"
    user = await make_user(session, email=email)
    staff = OpsStaff(id=uuid.uuid4(), email=email, role=role, active=True)
    session.add(staff)
    await session.flush()
    app = build_app(session)

    async def current():
        await session.refresh(user)
        return user

    app.dependency_overrides[get_current_user] = current
    app.dependency_overrides[get_ops_user] = current
    return app, staff


UPLOAD_ROUTE = "/v1/ops/market/keyword-metrics"


async def test_an_operator_uploads_the_csv_once_and_the_audit_has_counts_only(session, monkeypatch):
    from tests.support.api import client_for

    app, staff = await _ops_client(session, monkeypatch, "operator")
    body = {"csv": CSV_TEXT, "file_name": FILE_NAME, "keyword": "Bình giữ nhiệt"}
    async with client_for(app) as client:
        first = await client.post(UPLOAD_ROUTE, json=body)
        again = await client.post(UPLOAD_ROUTE, json={**body, "csv": CSV_TEXT.lstrip("﻿")})
    app.dependency_overrides.clear()

    assert first.status_code == 200, first.text
    out = first.json()
    assert out["duplicate"] is False and out["rows"] == 3
    assert out["collected_on"] == "2026-12-23" and out["keyword"] == "bình giữ nhiệt"
    assert out["blank_cells"] == {"sales_rhythm": 2, "price_change_pct": 1}
    assert again.status_code == 200
    assert again.json()["duplicate"] is True
    assert again.json()["upload_id"] == out["upload_id"]
    stored = (await session.scalars(select(MarketUploadRaw))).all()
    assert len(stored) == 1
    assert stored[0].uploaded_by == staff.id
    assert stored[0].source == "shopeeanalytics_market" and stored[0].origin == "upload"
    assert stored[0].rows[1]["sales_rhythm"] is None and stored[0].rows[1]["price_change_pct"] == 0
    audits = (
        await session.scalars(select(OpsAuditLog).where(OpsAuditLog.action == "market_csv_upload"))
    ).all()
    assert len(audits) == 2
    for entry in audits:
        flat = repr(entry.after)
        for content in ("Alpha", "Beta", "Gamma", "shopee.vn", "259000"):
            assert content not in flat, content
        assert entry.after["rows"] == 3


async def test_the_csv_route_falls_back_to_the_file_name_and_refuses_no_date(session, monkeypatch):
    from tests.support.api import client_for

    app, _ = await _ops_client(session, monkeypatch, "operator")
    async with client_for(app) as client:
        named = await client.post(UPLOAD_ROUTE, json={"csv": CSV_TEXT, "file_name": FILE_NAME})
        undated = await client.post(
            UPLOAD_ROUTE, json={"csv": CSV_TEXT + "\n", "file_name": "export.csv"}
        )
        bad_header = await client.post(
            UPLOAD_ROUTE,
            json={
                "csv": CSV_TEXT.replace("Shop,", "Cửa hàng,", 1),
                "collected_on": "2026-12-23",
            },
        )
    app.dependency_overrides.clear()

    assert named.status_code == 200, named.text
    assert (named.json()["keyword"], named.json()["collected_on"]) == (
        "binh giu nhiet",
        "2026-12-23",
    )
    assert undated.status_code == 422
    assert undated.json()["detail"]["code"] == "collected_on_missing"
    assert bad_header.status_code == 422
    detail = bad_header.json()["detail"]
    assert detail["code"] == "invalid_market_csv"
    assert (detail["missing"], detail["unexpected"]) == (["Shop"], ["Cửa hàng"])
    assert await session.scalar(select(func.count()).select_from(MarketUploadRaw)) == 1


async def test_the_keyword_upload_also_lands_raw_and_its_metrics_are_unchanged(
    session, monkeypatch
):
    from tests.support.api import client_for

    app, staff = await _ops_client(session, monkeypatch, "operator")
    records = [_record(), _record("ly giữ nhiệt", day=date(2026, 12, 22))]
    async with client_for(app) as client:
        first = await client.post(UPLOAD_ROUTE, json={"records": records})
        again = await client.post(UPLOAD_ROUTE, json={"records": records})
    app.dependency_overrides.clear()

    assert first.status_code == 200, first.text
    out = first.json()
    assert {k: out[k] for k in ("records", "rows_written", "rows_kept", "by_status")} == {
        "records": 2,
        "rows_written": 4,
        "rows_kept": 0,
        "by_status": {"ok": 2},
    }
    assert out["raw_duplicate"] is False and again.json()["raw_duplicate"] is True
    assert again.json()["raw_upload_id"] == out["raw_upload_id"]

    (raw,) = (await session.scalars(select(MarketUploadRaw))).all()
    assert raw.source == "shopeeanalytics_keywords" and raw.uploaded_by == staff.id
    assert raw.collected_on == date(2026, 12, 22) and raw.keyword is None
    assert raw.row_count == 2 and raw.rows == records

    expected = sorted(
        (r.keyword, r.seed, r.collected_on, r.status, r.volume, r.cpc_min, r.cpc_max)
        for rec in collection.parse_records(records)
        for r in collection.metric_rows(rec)
    )
    stored = sorted(
        (
            m.keyword,
            m.seed,
            m.collected_on,
            m.status,
            m.volume,
            None if m.cpc_min is None else int(m.cpc_min),
            None if m.cpc_max is None else int(m.cpc_max),
        )
        for m in (await session.scalars(select(MarketKeywordMetric))).all()
    )
    assert stored == expected

    audits = (
        await session.scalars(
            select(OpsAuditLog).where(OpsAuditLog.action == "keyword_metrics_upload")
        )
    ).all()
    assert len(audits) == 2
    for entry in audits:
        flat = repr(entry.after)
        for content in ("bình giữ nhiệt", "ly giữ nhiệt", "cpc"):
            assert content not in flat, content


async def test_a_refused_collection_stores_no_raw_row(session, monkeypatch):
    from tests.support.api import client_for

    app, _ = await _ops_client(session, monkeypatch, "operator")
    async with client_for(app) as client:
        refused = await client.post(UPLOAD_ROUTE, json={"records": [{**_record(), "rows": []}]})
    app.dependency_overrides.clear()
    assert refused.status_code == 422
    assert await session.scalar(select(func.count()).select_from(MarketUploadRaw)) == 0


async def test_a_viewer_cannot_upload(session, monkeypatch):
    from tests.support.api import client_for

    app, _ = await _ops_client(session, monkeypatch, "viewer")
    async with client_for(app) as client:
        up = await client.post(UPLOAD_ROUTE, json={"records": [_record()]})
        csv_up = await client.post(UPLOAD_ROUTE, json={"csv": CSV_TEXT, "file_name": FILE_NAME})
    app.dependency_overrides.clear()
    assert (up.status_code, csv_up.status_code) == (403, 403)
    assert await session.scalar(select(func.count()).select_from(MarketUploadRaw)) == 0


def test_there_is_one_market_upload_route():
    from juli_backend.api.routes.ops_shopee_keywords import router

    uploads = sorted(
        route.path
        for route in router.routes
        if getattr(route, "path", "").startswith("/ops/market/")
        and "POST" in getattr(route, "methods", set())
    )
    assert ["/v1" + path for path in uploads] == [UPLOAD_ROUTE]


# =========================================================================== migration 161


def test_161_fits_alembic_chains_on_164_and_the_deferred_tail_follows_it():
    from alembic.config import Config
    from alembic.script import ScriptDirectory

    mig = _module(MIGRATION, "m161")
    assert mig.revision == "161_etl_i1_market_raw" and len(mig.revision) <= 32
    assert mig.down_revision == "164_sapi_cmd_platform_not_null"  # D613
    script = ScriptDirectory.from_config(Config(str(REPO / "alembic.ini")))
    assert len(script.get_heads()) == 1
    assert mig.revision in {r.revision for r in script.walk_revisions()}
    assert deferred_tail_down_revision() in DEFERRED.read_text("utf-8")


def test_161_sql_is_literal():
    assert F_STRING.search(MIGRATION.read_text("utf-8")) is None


def test_the_additive_gate_accepts_161():
    sys.path.insert(0, str(REPO / "infra/scripts"))
    from migration_additive_gate import evaluate_migration_paths

    result = evaluate_migration_paths([MIGRATION])
    assert [finding.render() for finding in result.findings] == []
    assert result.accepted is True


def _upgrade_sql() -> str:
    text = MIGRATION.read_text("utf-8").split("def upgrade")[1].split("def downgrade")[0]
    return " ".join(text.split())


@pytest.mark.parametrize(
    ("model", "skip"),
    [(MarketUploadRaw, set()), (ShopCompetitorPin, set())],
    ids=lambda m: getattr(m, "__tablename__", "skip"),
)
def test_every_new_model_column_is_created_by_161(model, skip):
    up = _upgrade_sql()
    for column in model.__table__.columns.keys():
        assert f" {column} " in up, f"{model.__tablename__}.{column}"


def test_161_adds_the_two_nullable_listing_columns_and_touches_no_row():
    up = _upgrade_sql()
    assert "ADD COLUMN shop_type varchar(32)" in up and "ADD COLUMN brand text" in up
    assert MarketListingSnapshot.__table__.c.shop_type.nullable
    assert MarketListingSnapshot.__table__.c.brand.nullable
    for verb in ("UPDATE public", "DELETE FROM", "DROP "):
        assert verb not in up, verb
    alter = up.split("ALTER TABLE public.market_listing_snapshots")[1].split('"""')[0]
    assert "NOT NULL" not in alter and "DEFAULT" not in alter


def test_the_raw_table_is_public_lane_ops_only_and_the_pins_are_tenant_direct():
    assert TABLE_CLASSIFICATION_MAP[("public", "market_upload_raw")] == "ops_only"
    assert TABLE_CLASSIFICATION_MAP[("public", "shop_competitor_pins")] == "tenant_direct"
    assert "shop_id" not in MarketUploadRaw.__table__.columns
    assert "shop_id" in ShopCompetitorPin.__table__.columns
    up = _upgrade_sql()
    assert "GRANT SELECT, INSERT ON public.market_upload_raw TO juli_ops" in up
    assert "ON public.market_upload_raw TO juli_app" not in up
    assert "REVOKE ALL ON public.market_upload_raw FROM juli_app" in up
    assert "GRANT SELECT, INSERT ON public.shop_competitor_pins TO juli_app" in up
    assert "shop_id = app_current_shop_id()" in up


def test_source_is_open_text_and_origin_tells_upload_from_connector():
    mig = _module(MIGRATION, "m161v")
    assert mig.RAW_ORIGINS == RAW_ORIGINS
    up = _upgrade_sql()
    assert "CHECK (origin IS NULL OR origin IN ('upload', 'connector'))" in up
    assert "source IN" not in up
    assert "action IN ('pin', 'remove')" in up


def test_the_downgrade_drops_what_161_added():
    text = MIGRATION.read_text("utf-8").split("def downgrade")[1]
    down = " ".join(text.split())
    for drop in (
        "DROP TABLE IF EXISTS public.shop_competitor_pins",
        "DROP TABLE IF EXISTS public.market_upload_raw",
        "DROP COLUMN IF EXISTS shop_type",
        "DROP COLUMN IF EXISTS brand",
    ):
        assert drop in down, drop
