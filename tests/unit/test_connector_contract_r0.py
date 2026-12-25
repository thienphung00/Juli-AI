"""R0-contract (batch-1215-restructure, D468): the Connector-to-backend payload for the R0
datasets, the alias list, the read-days freshness fields and the version gate. Synthetic values."""

from __future__ import annotations

import json
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

import pytest
from pydantic import ValidationError

from juli_backend.services.ingest import gateway, min_version, read_days
from juli_backend.services.ingest.schemas import (
    ITEM_PERFORMANCE_ALIASES,
    ShopeeAdsKeywordDailyRow,
    ShopeeAdsKeywordPeriodRow,
    ShopeeAdsKeywordSettingRow,
    ShopeeItemPerformanceRow,
    ShopeeSkuPerformanceRow,
)
from tests.unit.test_connector_read_days import _post
from tests.unit.test_ingest_gateway import _shopee_tenant

ROOT = Path(__file__).resolve().parents[2]
TODAY = date(2026, 12, 12)
NOW = datetime(2026, 12, 12, 3, 0, tzinfo=UTC)


@pytest.fixture(autouse=True)
def _env(monkeypatch):
    monkeypatch.setenv("CONNECTOR_MIN_VERSION", "0.0.0")
    monkeypatch.setattr(read_days, "vietnam_today", lambda now=None: TODAY)


# -- R0.C1 SKU-day ------------------------------------------------------------------------------


def _sku(**more):
    return {"date": "2026-12-11", "item_id": "1001", "model_id": "2002", **more}


def test_sku_row_key_is_item_model_day():
    row = ShopeeSkuPerformanceRow(**_sku(paid_sales="120000", paid_units="3"))
    assert row.key() == (date(2026, 12, 11), "1001", "2002")
    other = ShopeeSkuPerformanceRow(**_sku(model_id="2003"))
    assert other.key() != row.key()


def test_sku_row_missing_value_is_null_never_zero():
    row = ShopeeSkuPerformanceRow(**_sku())
    assert row.paid_sales is None and row.add_to_cart_units is None
    assert all(
        getattr(row, name) is None
        for name in ShopeeSkuPerformanceRow.model_fields
        if name.startswith(("placed_", "paid_", "confirmed_", "add_to_cart_"))
    )


def test_sku_performance_row_has_no_orders_or_clicks():
    names = set(ShopeeSkuPerformanceRow.model_fields)
    assert not {n for n in names if any(t in n for t in ("order", "click", "impression"))}
    for banned in ("orders", "product_clicks", "product_impressions", "clicks"):
        with pytest.raises(ValidationError) as err:
            ShopeeSkuPerformanceRow(**_sku(**{banned: 1}))
        assert banned in str(err.value)


def test_sku_row_carries_the_models_fields():
    names = set(ShopeeSkuPerformanceRow.model_fields)
    for prefix in ("placed", "paid", "confirmed"):
        assert {f"{prefix}_sales", f"{prefix}_units", f"{prefix}_buyers"} <= names
    assert {"add_to_cart_units", "add_to_cart_buyers", "model_name", "status"} <= names


# -- R0.C2 keywords -----------------------------------------------------------------------------


def test_ads_keyword_daily_row_key():
    row = ShopeeAdsKeywordDailyRow(
        date="2026-12-11",
        campaign_id="55",
        keyword="giay the thao",
        match_type="broad",
        impression="100",
        click="5",
        cost="9000",
        broad_gmv="50000",
        broad_order="1",
    )
    assert row.key() == (date(2026, 12, 11), "55", "giay the thao", "broad")
    assert row.direct_gmv is None


def test_ads_keyword_settings_snapshot_row():
    row = ShopeeAdsKeywordSettingRow(
        campaign_id="55", keyword="giay", match_type="exact", bid_price="1200", keyword_state="on"
    )
    assert row.key() == ("55", "giay", "exact")
    assert row.recommended_price is None
    assert "date" not in ShopeeAdsKeywordSettingRow.model_fields


def test_ads_keyword_period_unchanged():
    row = ShopeeAdsKeywordPeriodRow(
        campaign_id="55", campaign_name="c", keyword="giay", match_type="exact", bid_price="1200"
    )
    assert row.key()[0] == "55" and row.keyword == "giay"
    assert {"keyword", "keyword_type", "auto_placement", "ad_type", "match_type"} <= set(
        ShopeeAdsKeywordPeriodRow.model_fields
    )


# -- R0.C3 alias list ---------------------------------------------------------------------------


def test_item_performance_aliases_parity():
    assert ITEM_PERFORMANCE_ALIASES == {
        "product_card_clicks": "product_clicks",
        "product_card_impressions": "product_impressions",
        "add_to_cart_units": "atc_units",
        "add_to_cart_buyers": "atc_uv",
        "uv_to_add_to_cart_rate": "atc_rate",
    }
    assert set(ITEM_PERFORMANCE_ALIASES.values()) <= set(ShopeeItemPerformanceRow.model_fields)
    path = ROOT / "contracts/parity/connector_item_aliases.json"
    assert json.loads(path.read_text(encoding="utf-8")) == ITEM_PERFORMANCE_ALIASES


# -- R0.C4 read-days freshness ------------------------------------------------------------------

_KEYS = {"last_day", "complete", "gaps", "unavailable", "reread_days"}


async def test_read_days_answer_shape_has_freshness_and_reread(session):
    _user, shop = await _shopee_tenant(session)
    yesterday = TODAY - timedelta(days=1)
    session.add(_post(shop.id, "item_traffic_sources", yesterday, yesterday))
    await session.flush()
    answer = await read_days.read_days(
        session, shop.id, "shopee", now=NOW, connector_version="0.3.42"
    )
    fresh = answer["freshness"]
    assert "item_traffic_sources" in fresh and "shop_overview" in fresh
    for entry in fresh.values():
        assert set(entry) == _KEYS
        assert isinstance(entry["gaps"], list) and isinstance(entry["reread_days"], list)
    got = fresh["item_traffic_sources"]
    assert got["last_day"] == yesterday.isoformat()
    assert yesterday.isoformat() not in got["gaps"]
    assert got["complete"] is False  # the rest of its 60-day window is still open
    assert fresh["shop_overview"]["last_day"] is None


def test_freshness_fields_unavailable_and_reread():
    days = {"shop_overview": {date(2026, 12, 10)}}
    out = read_days.freshness_fields(
        days,
        {"shop_overview": {"missing": ["2026-12-09"]}},
        {"shop_overview": {"2026-12-01": "empty_past_30"}},
        {"shop_overview": {date(2026, 12, 11)}},
    )
    entry = out["shop_overview"]
    assert entry["last_day"] == "2026-12-10" and entry["gaps"] == ["2026-12-09"]
    assert entry["unavailable"] == {"2026-12-01": "empty_past_30"}
    assert entry["reread_days"] == ["2026-12-11"]
    assert out["item_performance"]["complete"] is True


@pytest.mark.parametrize("version", ["0.3.36", "0.3.37", None])
async def test_old_connector_answer_is_backward_compatible(session, version):
    _user, shop = await _shopee_tenant(session)
    answer = await read_days.read_days(
        session, shop.id, "shopee", now=NOW, connector_version=version
    )
    assert "freshness" not in answer  # the v1 answer is exactly what it was
    assert answer["window_days"] == 30 and "datasets" in answer


# -- R0.C5 version gate -------------------------------------------------------------------------

_NEW = ("sku_performance", "ads_keyword_daily", "ads_keyword_settings")


@pytest.mark.parametrize("dataset", _NEW)
def test_new_datasets_need_min_version(dataset):
    assert min_version.dataset_floor(dataset) == (0, 3, 43)
    assert not min_version.dataset_allowed(dataset, "0.3.42")
    assert not min_version.dataset_allowed(dataset, "0.3.38")
    assert not min_version.dataset_allowed(dataset, None)
    assert min_version.dataset_allowed(dataset, "0.3.43")
    assert min_version.dataset_allowed(dataset, "0.4.0")


def test_old_payload_still_accepted():
    # no forced minimum (D473 Q1): the accepted minimum does not move, an old Connector's posts of
    # every existing dataset pass the version gate
    assert min_version.minimum() == "0.0.0"  # the env override of this file only
    monkey_default = min_version.DEFAULT_MIN_VERSION
    assert monkey_default == "0.3.31"
    assert min_version.MIN_SUPPORTED == (0, 3, 38)
    for dataset in ("item_performance", "ads_campaign_daily", "shop_overview", "order_lines"):
        assert min_version.dataset_allowed(dataset, "0.3.38")
        assert min_version.dataset_floor(dataset) is None
    assert not min_version.refuses("0.3.38", from_connector=True) or min_version.is_too_old(
        "0.3.38"
    )
    # a partial row is kept, not refused: every metric field is optional
    row = ShopeeSkuPerformanceRow(**_sku())
    assert row.model_dump(exclude={"extra"})["paid_sales"] is None
    assert gateway.CONNECTOR_0_3_39_DATASETS == frozenset({"ads_keyword_period"})


def test_parity_min_version_file_carries_the_floors():
    data = json.loads((ROOT / "contracts/parity/connector_min_version.json").read_text())
    assert data["min_version"] == [0, 3, 39]
    # ETL-G2 (Q198) adds ads_hourly; its floor is 0.3.47 (GAP-g2-ads-hourly-day-bucket: one-hour
    # buckets only); the R0 floors stay 0.3.43
    # SCA-B1 (D640, D654) adds the two Seller Centre advisor reads at 0.3.52
    sc = {"sc_top_keywords", "sc_competing_products"}
    assert set(data["dataset_floors"]) == {*_NEW, "ads_hourly", *sc}
    assert all(data["dataset_floors"][dataset] == [0, 3, 43] for dataset in _NEW)
    assert data["dataset_floors"]["ads_hourly"] == [0, 3, 47]
    assert all(data["dataset_floors"][dataset] == [0, 3, 52] for dataset in sc)


def test_new_readers_are_in_the_reader_map():
    data = json.loads((ROOT / "contracts/parity/connector_reader_datasets.json").read_text())
    assert data["sku_performance"] == ["sku_performance"]
    assert data["ads_keywords"] == ["ads_keyword_daily", "ads_keyword_settings"]


# -- R0-readdays-typed-response (D482): ONE model of the read-days answer ------------------------


def _round_trips(body: dict) -> None:
    from juli_backend.services.ingest.schemas import ReadDaysAnswer

    typed = ReadDaysAnswer.model_validate(body)
    assert typed.model_dump(exclude_unset=True) == body


@pytest.mark.parametrize("version", ["0.3.37", "0.3.42", "0.3.43"])
async def test_builder_answer_round_trips_through_the_model(session, version):
    _user, shop = await _shopee_tenant(session)
    answer = await read_days.read_days(
        session, shop.id, "shopee", now=NOW, connector_version=version
    )
    _round_trips(json.loads(json.dumps(answer)))
    assert ("freshness" in answer) is (version != "0.3.37")


async def test_route_v1_and_v2_bodies_pass_the_response_model_unchanged(session, monkeypatch):
    from juli_backend.services.ingest import read_day_claims as claims
    from juli_backend.services.ingest import unpaid_retry
    from juli_backend.services.ingest.rate_limit import InMemoryRateGate, set_ingest_rate_gate
    from tests.support.api import client_for
    from tests.unit.test_connector_read_days import _seed_unsettled
    from tests.unit.test_connector_read_days_1201c import _tokens
    from tests.unit.test_ingest_gateway import _paired_client

    set_ingest_rate_gate(InMemoryRateGate())
    claims.set_read_day_claim_store(claims.InMemoryReadDayClaims())
    unpaid_retry.set_unpaid_retry_store(unpaid_retry.InMemoryUnpaidRetries())
    user, shop = await _shopee_tenant(session)
    await _seed_unsettled(session, shop.id)
    app, _ = await _paired_client(session, shop, user)
    async with client_for(app) as ext:
        old, new = await _tokens(session, ext, user, shop, 2)
        got_old = await ext.get(
            "/v1/connector/shopee/read-days", headers={**old, "X-Connector-Version": "0.3.37"}
        )
        unpaid_retry.set_unpaid_retry_store(unpaid_retry.InMemoryUnpaidRetries())
        claims.set_read_day_claim_store(claims.InMemoryReadDayClaims())
        got_new = await ext.get(
            "/v1/connector/shopee/read-days", headers={**new, "X-Connector-Version": "0.3.43"}
        )
    unpaid_retry.set_unpaid_retry_store(None)
    claims.set_read_day_claim_store(None)
    set_ingest_rate_gate(None)
    v1, v2 = got_old.json(), got_new.json()
    assert got_old.status_code == 200 and got_new.status_code == 200
    # v1 exactly as before: no v2 key appears, none as null
    assert not {"contract", "freshness", "role", "windows", "already_fresh"} & set(v1)
    assert v2["contract"] == 2 and "reread_days" in next(iter(v2["freshness"].values()))
    _round_trips(v1)
    _round_trips(v2)


def test_openapi_names_the_read_days_freshness_fields():
    spec = json.loads((ROOT / "contracts" / "openapi.json").read_text())
    schemas = spec["components"]["schemas"]
    assert set(schemas["DatasetFreshnessAnswer"]["properties"]) >= {
        "last_day",
        "complete",
        "gaps",
        "unavailable",
        "reread_days",
    }
    ok = spec["paths"]["/v1/connector/shopee/read-days"]["get"]["responses"]["200"]
    assert ok["content"]["application/json"]["schema"]["$ref"].endswith("/ReadDaysAnswer")


# -- R0-notavail-expiry (D483): a not_available mark expires once its day settles ----------------

_DAY = "2026-12-10"  # settled at NOW (read_days.settled_through(NOW) == 2026-12-10)


async def _mark(session, shop_id, at, reason="empty_past_30"):
    from juli_backend.services.ops import audit

    await audit.record(
        session,
        audit.SYSTEM_ACTOR,
        "system_connector_tick",
        shop_id=shop_id,
        after={
            "kind": "run",
            "unavailable": [{"dataset": "shop_overview", "day": _DAY, "reason": reason}],
        },
        at=at.astimezone(UTC).replace(tzinfo=None),
    )


async def test_a_mark_made_before_the_day_settled_expires_and_the_day_returns(session):
    _user, shop = await _shopee_tenant(session)
    assert read_days.settled_through(NOW) == date.fromisoformat(_DAY)
    # written 2026-12-11 08:00 VN: the day had not settled then
    await _mark(session, shop.id, NOW - timedelta(hours=26))
    for version in ("0.3.37", "0.3.43"):
        answer = await read_days.read_days(
            session, shop.id, "shopee", now=NOW, connector_version=version
        )
        assert _DAY in answer["datasets"]["shop_overview"]["missing"], version
        assert "not_available" not in answer, version
    fresh = answer["freshness"]["shop_overview"]
    assert _DAY in fresh["gaps"] and _DAY not in fresh["unavailable"]


async def test_a_mark_still_unsettled_today_is_kept(session):
    from juli_backend.services.ingest import freshness

    _user, shop = await _shopee_tenant(session)
    await _mark(session, shop.id, NOW - timedelta(hours=26))
    earlier = NOW - timedelta(hours=25)  # asked when the day had not settled yet
    assert read_days.settled_through(earlier) < date.fromisoformat(_DAY)
    got = await freshness.unavailable_days(session, shop.id, today=TODAY, now=earlier)
    assert got["shop_overview"][date.fromisoformat(_DAY)] == "empty_past_30"


@pytest.mark.parametrize("version", ["0.3.37", "0.3.43"])
async def test_a_settled_day_reconfirmed_not_available_stays_out(session, version):
    _user, shop = await _shopee_tenant(session)
    await _mark(session, shop.id, NOW - timedelta(hours=26))  # early mark
    await _mark(session, shop.id, NOW - timedelta(minutes=5))  # after it settled
    answer = await read_days.read_days(
        session, shop.id, "shopee", now=NOW, connector_version=version
    )
    if version == "0.3.37":
        return  # the v1 answer never carries not_available; it lists every hole
    assert answer["not_available"]["shop_overview"] == {_DAY: "empty_past_30"}
    assert _DAY not in answer["datasets"].get("shop_overview", {}).get("missing", [])
    assert answer["freshness"]["shop_overview"]["unavailable"] == {_DAY: "empty_past_30"}


def test_freshness_fields_are_built_through_the_wire_model():
    from juli_backend.services.ingest.schemas import DatasetFreshnessAnswer

    out = read_days.freshness_fields({}, {}, {}, {})
    assert out and all(
        DatasetFreshnessAnswer.model_validate(v).model_dump() == v for v in out.values()
    )
