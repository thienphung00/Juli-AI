"""batch 7 (7-B, D366 / D367): every Shopee ads type through the ingest gateway (SQLite).

- B5: DVHT Sản phẩm, the automatic shop-level campaign, DVHT Shop+ and DVHT Livestream campaigns of
  one ``ads_campaign_daily`` post add up into the day's ads spend, and each stays split per type and
  per campaign; the automatic campaign's per-product rows and the Shop+ keyword rows are reports,
  never added to the spend a second time
- B3: a Connector 0.3.39 DVHT Shop+ keyword row (``ads_keyword_period``) is stored with its campaign
  id, match type, bid and Shopee's suggested bid
- B6: an older Connector (0.3.38) keeps working: its ads posts are accepted; only the dataset it
  never sent (``ads_keyword_period`` from the extension) is refused with a version code; a file
  import of the keyword report is never gated

Values are synthetic; field names come from the Connector's ``ads-keywords-map.ts`` /
``reader-map.ts`` (shape: capture_cache shopee-ads-shopplus-detail /
shopee-ads-livestream 2026-12-08).
"""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from typing import Any

import pytest

from juli_backend.models.platform_data import PlatformPeriodMetric
from juli_backend.services.ingest import gateway, min_version
from juli_backend.services.ingest.gateway import IngestRejected
from juli_backend.services.ingest.schemas import IngestBody
from juli_backend.services.ops.shopee_dashboards import AD_TYPE_LABELS
from juli_backend.services.shopee_analytics import loaders
from juli_backend.services.shopee_analytics.windows import Window
from tests.unit.test_shopee_file_datasets import _ingest, _rows, _shop

DAY = "2026-10-28"
CAPTURED = "2026-10-29T01:00:00+00:00"
WINDOW = Window(date(2026, 10, 28), date(2026, 10, 28))


def _post(rows: list[dict[str, Any]], *, granularity: str, version: str = "0.3.39", **over: Any):
    body: dict[str, Any] = {
        "source": "extension",
        "source_version": version,
        "captured_at": CAPTURED,
        "period": {"start": DAY, "end": DAY, "granularity": granularity},
        "order_type": "placed",
        "rows": rows,
    }
    body.update(over)
    return body


def _campaign(cid: str, ad_type: str, cost: int, gmv: int, orders: int) -> dict[str, Any]:
    """One ``ads_campaign_daily`` row as ``reader-map.ts`` ``adRow`` maps a list entry (VND)."""
    return {
        "date": DAY,
        "campaign_id": cid,
        "campaign_name": f"Chiến dịch {cid}",
        "ad_type": ad_type,
        "state": "ongoing",
        "impression": 1000,
        "click": 40,
        "cost": cost,
        "broad_gmv": gmv,
        "broad_order": orders,
    }


CAMPAIGNS = [
    _campaign("4001", "product_manual", 50_000, 200_000, 2),
    _campaign("7001", "product_gms", 30_000, 120_000, 1),
    _campaign("5001", "shop_manual", 20_000, 60_000, 1),
    {
        **_campaign("6001", "live_stream", 10_000, 0, 0),
        "ad_subtype": "live_stream_homepage__max_gmv__simple",
    },
]


def _keyword(**over: Any) -> dict[str, Any]:
    """One ``ads_keyword_period`` row as ``ads-keywords-map.ts`` maps it (VND)."""
    row: dict[str, Any] = {
        "campaign_name": "Chiến dịch 5001",
        "campaign_id": "5001",
        "keyword": "áo thun nam",
        "ad_type": "shop_manual",
        "ordinal": 0,
        "match_type": "exact",
        "keyword_type": "exact",
        "bid_price": 1500,
        "recommended_price": 1800,
        "keyword_state": "normal",
        "ads_impressions": 800,
        "ad_clicks": 30,
        "ctr": 0.0375,
        "ads_expense": 15_000,
        "sales": 60_000,
        "conversions": 1,
    }
    row.update(over)
    return row


def _gms_product(item: str, cost: int) -> dict[str, Any]:
    """One per-product row of the automatic campaign (``ads-products-map.ts``, 1-day window)."""
    return {
        "campaign_name": "Chiến dịch 7001",
        "campaign_id": "7001",
        "item_id": item,
        "ads_expense": cost,
    }


# -- B5: the split -----------------------------------------------------------------------


async def test_b5_every_ads_type_adds_up_into_ads_spend_and_stays_split(session):
    shop = await _shop(session)
    result = await _ingest(session, shop, "ads_campaign_daily", _post(CAMPAIGNS, granularity="day"))
    assert result.rows == len(CAMPAIGNS)
    # the automatic campaign per product, and the Shop+ keywords: reports beside the same day
    await _ingest(
        session,
        shop,
        "ads_campaign_period",
        _post([_gms_product("111", 18_000), _gms_product("222", 12_000)], granularity="period"),
    )
    await _ingest(session, shop, "ads_keyword_period", _post([_keyword()], granularity="period"))

    days = await loaders._connector_ad_days(session, shop.id, WINDOW)
    day = days[date(2026, 10, 28)]
    per_type = {k: v.spend for k, v in day.by_type.items()}
    assert per_type == {
        "product_manual": Decimal(50_000),
        "product_gms": Decimal(30_000),
        "shop_manual": Decimal(20_000),
        "live_stream": Decimal(10_000),
    }
    assert day.spend == Decimal(110_000) == sum(per_type.values())
    # each Connector type has its class: the automatic campaign is product ads (D367), never Shop+
    assert {k: loaders.ad_type_class(k) for k in per_type} == {
        "product_manual": loaders.AD_PRODUCT,
        "product_gms": loaders.AD_PRODUCT,
        "shop_manual": loaders.AD_SHOP_PLUS,
        "live_stream": loaders.AD_LIVESTREAM,
    }

    spend = await loaders.load_resolved_ad_spend(session, shop.id, WINDOW)
    # the automatic campaign's per-product rows share the Connector's covered day: not added again
    assert spend.total == Decimal(110_000)
    by_campaign = {name: c.total for name, c in spend.campaigns.items()}
    assert sorted(by_campaign.values()) == [
        Decimal(10_000),
        Decimal(20_000),
        Decimal(30_000),
        Decimal(50_000),
    ]

    reports = await loaders.load_ads_reports(session, shop.id, WINDOW)
    assert len(reports.keyword_rows) == 1  # Shop+ keyword: readable, a report only
    assert {r.item_id for r in reports.campaign_rows} >= {"111", "222"}


def test_b4_the_ops_dashboard_names_shop_plus_and_livestream_in_vietnamese():
    assert AD_TYPE_LABELS["shop_manual"] == "Dịch vụ hiển thị Shop+"
    assert AD_TYPE_LABELS["live_stream"] == "Dịch vụ hiển thị Livestream"


# -- B3: Shop+ keywords ------------------------------------------------------------------


async def test_b3_a_connector_shop_plus_keyword_row_is_stored_with_its_campaign_id_and_bids(
    session,
):
    shop = await _shop(session)
    result = await _ingest(
        session,
        shop,
        "ads_keyword_period",
        _post(
            [_keyword(), _keyword(keyword="áo polo", match_type="broad", keyword_type="broad")],
            granularity="period",
        ),
    )
    assert result.rows == 2
    stored = await _rows(session, PlatformPeriodMetric, shop)
    first = next(r for r in stored if "áo thun nam" in (r.platform_source or ""))
    assert first.extra["campaign_id"] == "5001"
    assert first.extra["match_type"] == "exact" and first.extra["ad_type"] == "shop_manual"
    assert first.extra["bid_price"] == 1500 and first.extra["recommended_price"] == 1800
    assert first.extra["keyword_state"] == "normal"
    # the same keyword under two match types is two rows
    assert len({r.segment for r in stored}) == 2


async def test_b3_a_renamed_shop_plus_campaign_keeps_its_keyword_key(session):
    shop = await _shop(session)
    await _ingest(session, shop, "ads_keyword_period", _post([_keyword()], granularity="period"))
    renamed = _post(
        [_keyword(campaign_name="Tên mới")],
        granularity="period",
        captured_at="2026-10-29T02:00:00+00:00",
    )
    await _ingest(session, shop, "ads_keyword_period", renamed)
    stored = await _rows(session, PlatformPeriodMetric, shop)
    assert len(stored) == 1  # one key (the campaign id), not one per name


# -- B6: the version gate ----------------------------------------------------------------


async def test_b6_an_older_connector_keeps_working_and_only_the_new_dataset_is_refused(session):
    shop = await _shop(session)
    old = await _ingest(
        session, shop, "ads_campaign_daily", _post(CAMPAIGNS, granularity="day", version="0.3.38")
    )
    assert old.rows == len(CAMPAIGNS)  # every ads type of an older Connector still lands
    with pytest.raises(IngestRejected) as excinfo:
        await _ingest(
            session,
            shop,
            "ads_keyword_period",
            _post([_keyword()], granularity="period", version="0.3.38"),
        )
    assert excinfo.value.code == gateway.ADS_TYPES_VERSION_CODE
    assert excinfo.value.status == 403


async def test_b6_a_file_import_of_the_keyword_report_is_never_gated(session):
    shop = await _shop(session)
    row = {
        "campaign_name": "Chiến dịch nhóm",
        "keyword": "áo thun",
        "keyword_type": "Từ khóa",
        "ads_expense": 1000,
    }
    body = _post([row], granularity="period", source="file", source_version="seller-centre-xlsx-1")
    assert (
        gateway.refuses_for_version("ads_keyword_period", IngestBody.model_validate(body)) is False
    )
    result = await _ingest(session, shop, "ads_keyword_period", body)
    assert result.rows == 1


def test_b6_the_version_floor_is_0_3_39():
    assert min_version.VERSION_0_3_39 == (0, 3, 39)
    assert min_version.at_least("0.3.39", min_version.VERSION_0_3_39)
    assert not min_version.at_least("0.3.38", min_version.VERSION_0_3_39)
