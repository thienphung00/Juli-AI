"""Platform rows → Juli's normalized daily rows (pure; D31.1 / D31.3).

Shopee's level-1 traffic sources map onto Juli's stream frame (the same four
streams as TikTok, ads as an overlay row):

    psd_label_product_card  → product_card   Thẻ sản phẩm
    psd_label_seller_video  → seller_video   Video
    psd_label_seller_live   → seller_live    Live
    psd_label_affiliate     → affiliate      Tiếp thị liên kết
    psd_label_shopee_ads    → ads            Dịch vụ Hiển thị (overlay, not additive)

and their fields onto Juli's KPI columns (``impressions``, ``clicks``, ``ctr``,
``orders``, ``gmv``, ``buyers``, ``visitors``, ``add_to_cart``, plus ``units``,
``page_views``, ``bounce_rate``). Every other non-null field, and the row's own
``extra``, is kept in ``extra`` under its platform name -- except a string value
of the open ``extra``, which is dropped (free text; owner decision D16).

ADR-117 (``MAPPER_VERSION`` 1, written on every row so a file-vs-API reconciliation can
tell a mapping change from a data change):

- a level-2 source (``sub_source``) is the row's ``segment`` (``schemas.SHOPEE_L2_SOURCES``);
  the L1 total keeps ``segment = 'all'`` and readers never add a child to it;
- ``impressions`` follows the stream: product impressions on the product card, views on
  live / video / affiliate content, ad impressions on ads; a CTR is never compared
  across streams;
- ads rows in the shop-stats export follow the sheet's order type like every other
  stream (a client export's ad orders differ between its placed and confirmed sheets), so they carry
  the post's ``order_type``; only the Ads section's own reports count placed orders;
- period datasets (``granularity: "period"``) land in ``platform_period_metrics``;
  ``product_flags`` and ``promotions`` have tables of their own;
- ``ads_campaign_period`` (the CPC / group-campaign reports) is the one period dataset longer
  than a month: its windows are about three months and overlap between exports, so a reader
  never adds two of its periods together. Rows are stream ``ads`` (an overlay), the campaign
  is ``segment`` (hash) + ``platform_source`` (name), and the ad's cost and ROAS are in
  ``extra`` (``ads_expense``, ``ads_roas``) like the shop-stats ads rows.
- reco loader wave: ``ads_keyword_period`` (campaign x product x keyword, same shape as
  ``ads_campaign_period``); ``affiliate_*`` datasets are stream ``affiliate`` period rows with
  order type ``none`` (the program's own estimates; a KOL is ``segment`` = hash of its id,
  ``platform_source`` = its handle); ``promotion_period`` is a promotion type's total (stream
  ``promo``). Order-line affiliate rows and the ad change log need tables of their own and are
  parsed but not accepted yet (``reserved.py``).
- reco connector wave (the Juli Connector reads more Seller Centre pages itself, ADR-120 d.14):
  ``ads_campaign_daily`` is one finished day per campaign (stream ``ads``, an overlay; the
  campaign is ``segment`` = hash of its id, ``platform_source`` = its title; the shop-level
  ROAS-target row of the day has segment ``all``); ``voucher_settings`` lands in
  ``platform_promotions`` (``promo_type`` ``voucher``, one-day snapshot period);
  ``item_catalog`` lands in ``platform_items`` only.
- P90 step 2 (migration 113): five datasets with tables of their own (``writers.py``):
  ``order_lines`` (the order export, PII-stripped by the sender) and ``affiliate_order_lines``
  land in ``order_lines`` (migration 134 name; the second only marks lines the first created);
  ``ads_change_log`` and ``shop_health_daily`` are append-only logs; ``item_snapshot`` writes
  ``platform_item_snapshots`` only when a tracked field changed.
- P91 D-12 (migration 119): ``order_income`` (the income export, Tài chính › Doanh thu) lands in
  ``order_settlements``, one row per order keyed by the same hashed ``order_ref`` as the order
  lines; the actual fees and payout, which win over the order export's fee columns.
"""

from __future__ import annotations

import hashlib
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import date, datetime
from decimal import Decimal
from typing import Any

from pydantic import BaseModel

from juli_backend.models.ingest import ORDER_TYPE_NONE, SEGMENT_ALL, SHOP_LEVEL_ITEM
from juli_backend.models.platform_data import ITEM_LEVEL_VARIATION
from juli_backend.services.ingest.kol_key import short_hash
from juli_backend.services.ingest.schemas import (
    ITEM_PERFORMANCE_ALIASES,
    ITEM_TRAFFIC_L2,
    MAX_ADS_PERIOD_DAYS,
    MAX_PERIOD_DAYS,
    SHOPEE_PROMO_TYPES,
    DatasetRow,
    ShopeeAdsCampaignDailyRow,
    ShopeeAdsCampaignDetailRow,
    ShopeeAdsCampaignPeriodRow,
    ShopeeAdsCampaignSettingRow,
    ShopeeAdsChangeLogRow,
    ShopeeAdsHourlyRow,
    ShopeeAdsKeywordDailyRow,
    ShopeeAdsKeywordPeriodRow,
    ShopeeAdsKeywordSettingRow,
    ShopeeAffiliateBillPeriodRow,
    ShopeeAffiliateCampaignTermsRow,
    ShopeeAffiliateCommissionPeriodRow,
    ShopeeAffiliateContentPeriodRow,
    ShopeeAffiliateOpenCampaignPeriodRow,
    ShopeeAffiliateOrderLineRow,
    ShopeeAffiliatePartnerPeriodRow,
    ShopeeAffiliateProductPeriodRow,
    ShopeeAffiliateShopCampaignRow,
    ShopeeAffiliateShopPeriodRow,
    ShopeeComboSettingRow,
    ShopeeFlashSaleProductDailyRow,
    ShopeeFlashSaleSlotDailyRow,
    ShopeeItemBySourcePeriodRow,
    ShopeeItemBySourceRow,
    ShopeeItemCatalogRow,
    ShopeeItemPerformanceRow,
    ShopeeItemSnapshotRow,
    ShopeeItemTrafficSourceRow,
    ShopeeMarketSearchRow,
    ShopeeOrderIncomeRow,
    ShopeeOrderLineRow,
    ShopeeOrderReturnRow,
    ShopeeProductFlagRow,
    ShopeeProductOverviewRow,
    ShopeeProductPeriodRow,
    ShopeePromotionDailyRow,
    ShopeePromotionPeriodRow,
    ShopeePromotionProgrammeDailyRow,
    ShopeePromotionRow,
    ShopeeScCompetingProductRow,
    ShopeeScTopKeywordRow,
    ShopeeShopHealthDailyRow,
    ShopeeShopOverviewPeriodRow,
    ShopeeShopOverviewRow,
    ShopeeShopTrafficRow,
    ShopeeSkuPerformanceRow,
    ShopeeTrafficOverviewPeriodRow,
    ShopeeTrafficOverviewRow,
    ShopeeVoucherDailyRow,
    ShopeeVoucherSettingRow,
    l2_segment,
)

#: The version of this module's field meanings (ADR-117 §1). Bump it whenever a field
#: changes meaning; NULL on a stored row = written before ADR-117.
MAPPER_VERSION = 1

STREAM_PRODUCT_CARD = "product_card"
STREAM_SELLER_VIDEO = "seller_video"
STREAM_SELLER_LIVE = "seller_live"
STREAM_AFFILIATE = "affiliate"
STREAM_ADS = "ads"
STREAM_TOTAL = "total"
STREAM_PROMO = "promo"

STREAM_LABELS: dict[str, str] = {
    STREAM_PRODUCT_CARD: "Thẻ sản phẩm",
    STREAM_SELLER_VIDEO: "Video",
    STREAM_SELLER_LIVE: "Live",
    STREAM_AFFILIATE: "Tiếp thị liên kết",
    STREAM_ADS: "Dịch vụ Hiển thị",
    STREAM_TOTAL: "Tổng",
    STREAM_PROMO: "Khuyến mãi",
}
#: Overlay streams: shown as their own row, never summed into the shop total.
OVERLAY_STREAMS: frozenset[str] = frozenset({STREAM_ADS})

SHOPEE_L1_TO_STREAM: dict[str, str] = {
    "psd_label_product_card": STREAM_PRODUCT_CARD,
    "psd_label_seller_video": STREAM_SELLER_VIDEO,
    "psd_label_seller_live": STREAM_SELLER_LIVE,
    "psd_label_affiliate": STREAM_AFFILIATE,
    "psd_label_shopee_ads": STREAM_ADS,
}

KPI_COLUMNS: tuple[str, ...] = (
    "impressions",
    "clicks",
    "ctr",
    "orders",
    "gmv",
    "buyers",
    "visitors",
    "add_to_cart",
    "units",
    "page_views",
    "bounce_rate",
)

#: Shopee source-metric field → Juli KPI column.
_SOURCE_KPIS: dict[str, str] = {
    "product_impressions": "impressions",
    "product_clicks": "clicks",
    "ctr": "ctr",
    "orders": "orders",
    "sales": "gmv",
    "buyers": "buyers",
    "units": "units",
}
_ITEM_PERFORMANCE_KPIS: dict[str, str] = {
    "product_impressions": "impressions",
    "product_clicks": "clicks",
    "ctr": "ctr",
    "orders": "orders",
    "sales": "gmv",
    "buyers": "buyers",
    "units": "units",
    "uv": "visitors",
    "pv": "page_views",
    "atc_uv": "add_to_cart",
}
_SHOP_TRAFFIC_KPIS: dict[str, str] = {
    "visitors": "visitors",
    "page_views": "page_views",
    "bounce_rate": "bounce_rate",
}
#: The field each stream's ``impressions`` holds (ADR-117 §1); the product card's
#: ``product_impressions`` is ``_SOURCE_KPIS``' default.
_STREAM_IMPRESSIONS: dict[str, str] = {
    STREAM_SELLER_LIVE: "live_views",
    STREAM_SELLER_VIDEO: "video_views",
    STREAM_AFFILIATE: "content_views",
    STREAM_ADS: "ads_impressions",
}
_SHOP_OVERVIEW_KPIS: dict[str, str] = {
    "sales": "gmv",
    "orders": "orders",
    "product_clicks": "clicks",
    "visitors": "visitors",
    "buyers": "buyers",
}
_PRODUCT_OVERVIEW_KPIS: dict[str, str] = {
    "product_visitors": "visitors",
    "product_page_views": "page_views",
    "bounce_rate": "bounce_rate",
    "atc_visitors": "add_to_cart",
    "buyers": "buyers",
    "units": "units",
    "sales": "gmv",
}
_PROMOTION_KPIS: dict[str, str] = {
    "sales": "gmv",
    "orders": "orders",
    "units": "units",
    "buyers": "buyers",
}
_PRODUCT_PERIOD_KPIS: dict[str, str] = {
    "product_impressions": "impressions",
    "product_clicks": "clicks",
    "ctr": "ctr",
    "orders": "orders",
    "sales": "gmv",
    "buyers": "buyers",
    "units": "units",
    "product_visitors": "visitors",
    "product_page_views": "page_views",
    "atc_visitors": "add_to_cart",
    "bounce_rate": "bounce_rate",
}
_ADS_CAMPAIGN_KPIS: dict[str, str] = {
    "ads_impressions": "impressions",
    "ad_clicks": "clicks",
    "ctr": "ctr",
    "conversions": "orders",
    "units_sold": "units",
    "sales": "gmv",
    "add_to_cart": "add_to_cart",
}
_ADS_DAILY_KPIS: dict[str, str] = {
    "impression": "impressions",
    "click": "clicks",
    "ctr": "ctr",
    "broad_order": "orders",
    "broad_gmv": "gmv",
    "atc": "add_to_cart",
}
#: Row fields that are part of the key or the item's identity, not metrics.
_KEY_FIELDS = frozenset(
    {
        "campaign_name",
        "ordinal",
        "date",
        "l1",
        "l2",
        "source",
        "sub_source",
        "item_id",
        "item_name",
        "device",
        "promo_type",
        "variation_id",
        "variation_name",
        "item_status",
        "variation_status",
        "seller_sku",
        "extra",
        # reco loader wave: identity / text fields of the affiliate and keyword rows
        "affiliate_id",
        "account",
        "bill_code",
        "campaign_id",
        "starts_on",
        "ends_on",
        "keyword",
        "keyword_type",
        # batch 8 (A7): the programme / slot id is the row's item_id
        "promotion_id",
        "flash_sale_id",
        # ETL-G2 (Q198): the ads hour is the row's segment
        "hour",
    }
)
_AFFILIATE_KPIS: dict[str, str] = {
    "sales": "gmv",
    "units": "units",
    "orders": "orders",
    "clicks": "clicks",
    "buyers": "buyers",
}
_OPEN_CAMPAIGN_KPIS: dict[str, str] = {"sales": "gmv", "units": "units"}
#: Period rows describe the item in ``platform_items``; its name is not copied to ``extra``.
_ITEM_TABLE_ROWS = (ShopeeItemBySourcePeriodRow, ShopeeProductPeriodRow)


@dataclass(frozen=True)
class NormalizedRow:
    #: None on a period row: the body's period is the row's.
    day: date | None
    stream: str
    item_id: str = SHOP_LEVEL_ITEM
    platform_source: str | None = None
    segment: str = SEGMENT_ALL
    variation_id: str = ITEM_LEVEL_VARIATION
    kpis: dict[str, Decimal] = field(default_factory=dict)
    extra: dict[str, Any] = field(default_factory=dict)

    def key(self, order_type: str) -> tuple[Any, ...]:
        return (self.day, self.item_id, self.stream, self.segment, order_type)


def _json_number(value: Decimal) -> int | float:
    return int(value) if value == value.to_integral_value() else float(value)


def _split(row: BaseModel, kpi_map: dict[str, str]) -> tuple[dict[str, Decimal], dict[str, Any]]:
    kpis: dict[str, Decimal] = {}
    extra: dict[str, Any] = {}
    for name, value in row:
        if name in _KEY_FIELDS or value is None:
            continue
        column = kpi_map.get(name)
        if column is not None:
            kpis[column] = value
        else:
            extra[name] = _json_number(value) if isinstance(value, Decimal) else value
    item_name = getattr(row, "item_name", None)
    if item_name and not isinstance(row, _ITEM_TABLE_ROWS):
        extra["item_name"] = item_name
    # D16: the open ``extra`` keeps numbers / booleans / nulls only (the row model
    # already drops its strings; this keeps the rule true for any row type).
    open_extra = getattr(row, "extra", {}) or {}
    extra.update({key: value for key, value in open_extra.items() if not isinstance(value, str)})
    return kpis, extra


_SourceRow = (
    ShopeeTrafficOverviewRow
    | ShopeeItemBySourceRow
    | ShopeeTrafficOverviewPeriodRow
    | ShopeeItemBySourcePeriodRow
)


def _source_row(row: _SourceRow) -> NormalizedRow:
    stream = SHOPEE_L1_TO_STREAM[row.source]
    views = _STREAM_IMPRESSIONS.get(stream)
    kpi_map = dict(_SOURCE_KPIS)
    if views is not None and getattr(row, views) is not None:
        # The stream's own views; ``product_impressions`` (if sent) stays in ``extra``.
        del kpi_map["product_impressions"]
        kpi_map[views] = "impressions"
    kpis, extra = _split(row, kpi_map)
    return NormalizedRow(
        day=getattr(row, "date", None),
        stream=stream,
        item_id=getattr(row, "item_id", SHOP_LEVEL_ITEM),
        platform_source=row.source,
        segment=(
            l2_segment(row.source, row.sub_source) if row.sub_source is not None else SEGMENT_ALL
        ),
        kpis=kpis,
        extra=extra,
    )


#: ``item_traffic_sources`` level-1 stream → (Juli stream, Seller Centre's L1 label).
_TRAFFIC_L1_STREAMS: dict[str, str] = {
    "product_card": STREAM_PRODUCT_CARD,
    "live": STREAM_SELLER_LIVE,
    "video": STREAM_SELLER_VIDEO,
    "affiliate": STREAM_AFFILIATE,
}


def _item_traffic_source(row: ShopeeItemTrafficSourceRow) -> NormalizedRow:
    """One item x day x L1 x L2: the same stream / segment frame as ``item_by_source`` (segment
    ``all`` is the L1 total). ``impressions`` is the product impressions on every stream."""
    kpis, extra = _split(row, _SOURCE_KPIS)
    stream = _TRAFFIC_L1_STREAMS[row.l1]
    return NormalizedRow(
        day=row.date,
        stream=stream,
        item_id=row.item_id,
        platform_source=f"psd_label_{row.l1}",
        segment=ITEM_TRAFFIC_L2[row.l2],
        kpis=kpis,
        extra=extra,
    )


def item_kpis_from_aliases(
    kpis: dict[str, Any], extra: dict[str, Any] | None
) -> dict[str, Decimal]:
    """R0 (G32): the canonical item-performance KPI columns a row lacks that its ``extra`` holds
    under a Data Center alias name (``schemas.ITEM_PERFORMANCE_ALIASES``: ``product_card_clicks``
    -> ``clicks``, ``product_card_impressions`` -> ``impressions``, ``add_to_cart_buyers`` ->
    ``add_to_cart``). A column already set is never replaced; a non-number is skipped (no value
    is not 0). Read by the ingest mapping and by the re-derive job (``ingest_rederive``)."""
    out: dict[str, Decimal] = {}
    for alias, field_name in ITEM_PERFORMANCE_ALIASES.items():
        column = _ITEM_PERFORMANCE_KPIS.get(field_name)
        if column is None or kpis.get(column) is not None:
            continue
        value = (extra or {}).get(alias)
        if isinstance(value, bool) or not isinstance(value, int | float | Decimal):
            continue
        out[column] = Decimal(str(value))
    return out


def _item_performance(row: ShopeeItemPerformanceRow) -> NormalizedRow:
    kpis, extra = _split(row, _ITEM_PERFORMANCE_KPIS)
    kpis.update(item_kpis_from_aliases(kpis, extra))
    return NormalizedRow(
        day=row.date, stream=STREAM_TOTAL, item_id=row.item_id, kpis=kpis, extra=extra
    )


def _shop_traffic(row: ShopeeShopTrafficRow) -> NormalizedRow:
    kpis, extra = _split(row, _SHOP_TRAFFIC_KPIS)
    return NormalizedRow(
        day=row.date, stream=STREAM_TOTAL, segment=row.device, kpis=kpis, extra=extra
    )


def _total_row(kpi_map: dict[str, str]) -> Callable[[Any], NormalizedRow]:
    def normalize(row: Any) -> NormalizedRow:
        kpis, extra = _split(row, kpi_map)
        return NormalizedRow(
            day=getattr(row, "date", None), stream=STREAM_TOTAL, kpis=kpis, extra=extra
        )

    return normalize


def _promotion_daily(row: ShopeePromotionDailyRow) -> NormalizedRow:
    kpis, extra = _split(row, _PROMOTION_KPIS)
    return NormalizedRow(
        day=row.date,
        stream=STREAM_PROMO,
        segment=SHOPEE_PROMO_TYPES[row.promo_type],
        kpis=kpis,
        extra=extra,
    )


#: batch 8 (A7): a per-programme row's segment is Shopee's raw type id (``type_2``), never a label.
PROGRAMME_SEGMENT_PREFIX = "type_"
SEGMENT_FLASH_SLOT = "flash_sale"
_FLASH_SLOT_KPIS: dict[str, str] = {
    **_PROMOTION_KPIS,
    "product_impression": "impressions",
    "product_clicks": "clicks",
}


def _promotion_programme(row: ShopeePromotionProgrammeDailyRow) -> NormalizedRow:
    """One programme's day: ``item_id`` holds the programme id (this dataset only)."""
    kpis, extra = _split(row, _PROMOTION_KPIS)
    return NormalizedRow(
        day=row.date,
        stream=STREAM_PROMO,
        item_id=row.promotion_id,
        segment=f"{PROGRAMME_SEGMENT_PREFIX}{row.promotion_type}",
        kpis=kpis,
        extra=extra,
    )


def _flash_sale_slot(row: ShopeeFlashSaleSlotDailyRow) -> NormalizedRow:
    """One Flash Sale slot: ``item_id`` holds the slot id (this dataset only)."""
    kpis, extra = _split(row, _FLASH_SLOT_KPIS)
    if row.end_day is not None:
        extra["end_day"] = row.end_day.isoformat()
    return NormalizedRow(
        day=row.date,
        stream=STREAM_PROMO,
        item_id=row.flash_sale_id,
        segment=SEGMENT_FLASH_SLOT,
        kpis=kpis,
        extra=extra,
    )


SEGMENT_VOUCHER = "voucher"
#: the DVHT smart voucher (ads-funded): never in the shop's voucher cost, never added to ads spend
SEGMENT_VOUCHER_DVHT = "voucher_dvht"


def _voucher_daily(row: ShopeeVoucherDailyRow) -> NormalizedRow:
    """One voucher's day: ``item_id`` holds the voucher id (this dataset only); ``cost`` and the
    contributions stay in ``extra`` (no -1000000 sentinel survives the row model)."""
    kpis, extra = _split(row, _PROMOTION_KPIS)
    return NormalizedRow(
        day=row.date,
        stream=STREAM_PROMO,
        item_id=row.promotion_id,
        segment=SEGMENT_VOUCHER_DVHT if row.ads_funded else SEGMENT_VOUCHER,
        kpis=kpis,
        extra=extra,
    )


#: batch 8 (G2): the level of a ``flash_sale_product_daily`` row, in ``extra["level"]`` and as the
#: segment prefix (``fp`` product total, ``fm`` one model): a product row already holds its models,
#: so a sum must pick one level, never both.
FLASH_LEVEL_PRODUCT = "product"
FLASH_LEVEL_MODEL = "model"
FLASH_SEGMENT_PREFIX = {FLASH_LEVEL_PRODUCT: "fp", FLASH_LEVEL_MODEL: "fm"}


def flash_level(segment: str) -> str | None:
    """The level a ``flash_sale_product_daily`` segment names (``None`` for any other segment)."""
    for level, prefix in FLASH_SEGMENT_PREFIX.items():
        if segment.startswith(prefix) and len(segment) == len(prefix) + 12:
            return level
    return None


def _flash_sale_product(row: ShopeeFlashSaleProductDailyRow) -> NormalizedRow:
    """One product (or model) in one slot: ``segment`` is the level prefix plus a short hash of
    the slot and model ids (both are also kept in ``extra``, with the level)."""
    kpis, extra = _split(row, _FLASH_SLOT_KPIS)
    level = FLASH_LEVEL_PRODUCT if row.model_id is None else FLASH_LEVEL_MODEL
    extra["level"] = level
    extra["flash_sale_id"] = row.flash_sale_id
    if row.model_id is not None:
        extra["model_id"] = row.model_id
    if row.end_day is not None:
        extra["end_day"] = row.end_day.isoformat()
    return NormalizedRow(
        day=row.date,
        stream=STREAM_PROMO,
        item_id=row.item_id,
        segment=_short_hash(FLASH_SEGMENT_PREFIX[level], row.flash_sale_id, row.model_id or ""),
        kpis=kpis,
        extra=extra,
    )


def _product_period(row: ShopeeProductPeriodRow) -> NormalizedRow:
    kpis, extra = _split(row, _PRODUCT_PERIOD_KPIS)
    return NormalizedRow(
        day=None,
        stream=STREAM_TOTAL,
        item_id=row.item_id,
        variation_id=row.variation_id,
        kpis=kpis,
        extra=extra,
    )


def _ads_campaign(row: ShopeeAdsCampaignPeriodRow) -> NormalizedRow:
    """One campaign x product total: a Juli ``ads`` overlay row. The platform has no campaign
    id, so ``segment`` is a short hash of the name (and twin place) and ``platform_source``
    holds the name itself, cut to its column. F4.5: a Connector row carries Shopee's
    ``campaign_id``; ``segment`` is then ``campaign_segment(id)``, the key ``ads_campaign_daily``
    uses, so one campaign keeps one key across days and periods (E69)."""
    kpis, extra = _split(row, _ADS_CAMPAIGN_KPIS)
    if row.campaign_id is not None:
        segment = campaign_segment(row.campaign_id)
        extra["campaign_id"] = row.campaign_id
    else:
        digest = hashlib.sha1(f"{row.campaign_name}|{row.ordinal}".encode(), usedforsecurity=False)
        segment = f"c{digest.hexdigest()[:12]}"
    return NormalizedRow(
        day=None,
        stream=STREAM_ADS,
        item_id=row.item_id or SHOP_LEVEL_ITEM,
        platform_source=row.campaign_name[:64],
        segment=segment,
        kpis=kpis,
        extra=extra,
    )


_short_hash = short_hash


def _ymd(value: date | None) -> int | None:
    return None if value is None else value.year * 10000 + value.month * 100 + value.day


def _affiliate_product(row: ShopeeAffiliateProductPeriodRow) -> NormalizedRow:
    """A product's affiliate totals: stream ``affiliate``, the product is ``item_id``. Not
    the shop-stats ``traffic_overview_period`` affiliate row (a source split by placed /
    confirmed orders): this is the affiliate program's own estimate, order type ``none``."""
    kpis, extra = _split(row, _AFFILIATE_KPIS)
    return NormalizedRow(
        day=None,
        stream=STREAM_AFFILIATE,
        item_id=row.item_id,
        platform_source="affiliate_product",
        kpis=kpis,
        extra=extra,
    )


def _affiliate_open_campaign(row: ShopeeAffiliateOpenCampaignPeriodRow) -> NormalizedRow:
    kpis, extra = _split(row, _OPEN_CAMPAIGN_KPIS)
    return NormalizedRow(
        day=None,
        stream=STREAM_AFFILIATE,
        item_id=row.item_id,
        platform_source="open_campaign",
        kpis=kpis,
        extra=extra,
    )


def _affiliate_partner(row: ShopeeAffiliatePartnerPeriodRow) -> NormalizedRow:
    """One KOL: ``segment`` is a hash of the platform's affiliate id, ``platform_source`` the
    public handle (so a reader can show it; the id itself is not stored)."""
    kpis, extra = _split(row, _AFFILIATE_KPIS)
    return NormalizedRow(
        day=None,
        stream=STREAM_AFFILIATE,
        platform_source=(row.account or "")[:64] or None,
        segment=_short_hash("a", row.affiliate_id),
        kpis=kpis,
        extra=extra,
    )


def _affiliate_terms(row: ShopeeAffiliateCampaignTermsRow) -> NormalizedRow:
    """Commission terms (campaign x product): no KPI column fits, all numbers are in
    ``extra`` (the campaign id as a number, run dates as ``YYYYMMDD`` numbers: D16 drops
    strings). ``segment`` hashes the campaign id (and twin place)."""
    _, extra = _split(row, {})
    extra["campaign_id"] = int(row.campaign_id)
    extra["starts_ymd"] = _ymd(row.starts_on)
    extra["ends_ymd"] = _ymd(row.ends_on)
    return NormalizedRow(
        day=None,
        stream=STREAM_AFFILIATE,
        item_id=row.item_id,
        platform_source=row.campaign_name[:64],
        segment=_short_hash("t", row.campaign_id, row.ordinal),
        extra=extra,
    )


def _affiliate_bill(row: ShopeeAffiliateBillPeriodRow) -> NormalizedRow:
    _, extra = _split(row, {})
    return NormalizedRow(
        day=None,
        stream=STREAM_AFFILIATE,
        platform_source="validation_bill",
        segment=_short_hash("b", row.bill_code),
        extra=extra,
    )


def _affiliate_shop(row: ShopeeAffiliateShopPeriodRow) -> NormalizedRow:
    """The shop's affiliate programme totals (Connector 0.3.6): stream ``affiliate``, shop level,
    ``platform_source`` ``affiliate_shop`` (not the shop-stats affiliate traffic source)."""
    kpis, extra = _split(row, _AFFILIATE_KPIS)
    return NormalizedRow(
        day=None,
        stream=STREAM_AFFILIATE,
        platform_source="affiliate_shop",
        kpis=kpis,
        extra=extra,
    )


def _affiliate_shop_campaign(row: ShopeeAffiliateShopCampaignRow) -> NormalizedRow:
    """A shop affiliate campaign's terms: numbers only in ``extra`` (D16), run dates as
    ``YYYYMMDD``; ``segment`` hashes the campaign id."""
    _, split = _split(row, {})
    extra = {key: value for key, value in split.items() if not isinstance(value, str | date)}
    extra["campaign_id"] = int(row.campaign_id)
    extra["starts_ymd"] = _ymd(row.starts_on)
    extra["ends_ymd"] = _ymd(row.ends_on)
    return NormalizedRow(
        day=None,
        stream=STREAM_AFFILIATE,
        platform_source=row.campaign_name[:64],
        segment=_short_hash("s", row.campaign_id),
        extra=extra,
    )


def _affiliate_commission(row: ShopeeAffiliateCommissionPeriodRow) -> NormalizedRow:
    """One commission campaign x product: ``segment`` hashes the campaign id."""
    kpis, extra = _split(row, _OPEN_CAMPAIGN_KPIS)
    extra["campaign_id"] = int(row.campaign_id)
    return NormalizedRow(
        day=None,
        stream=STREAM_AFFILIATE,
        item_id=row.item_id or SHOP_LEVEL_ITEM,
        platform_source="commission_campaign",
        segment=_short_hash("k", row.campaign_id),
        kpis=kpis,
        extra=extra,
    )


def _affiliate_content(row: ShopeeAffiliateContentPeriodRow) -> NormalizedRow:
    kpis, extra = _split(row, {"sales": "gmv", "units": "units", "orders": "orders"})
    return NormalizedRow(
        day=None,
        stream=STREAM_AFFILIATE,
        platform_source="affiliate_content",
        kpis=kpis,
        extra=extra,
    )


def _ads_keyword(row: ShopeeAdsKeywordPeriodRow) -> NormalizedRow:
    """A campaign x product x keyword total: an ``ads`` overlay row like
    ``ads_campaign_period``. ``platform_source`` packs ``campaign › keyword`` (cut to its
    64 characters; D16 forbids strings in ``extra``); ``segment`` hashes the full key. A row
    with no keyword keeps the campaign name alone."""
    kpis, extra = _split(row, _ADS_CAMPAIGN_KPIS)
    if row.campaign_id is not None:
        extra["campaign_id"] = row.campaign_id
    if row.keyword:
        source = f"{row.campaign_name[:30]} › {row.keyword[:30]}"
    else:
        source = row.campaign_name[:64]
    return NormalizedRow(
        day=None,
        stream=STREAM_ADS,
        item_id=row.item_id or SHOP_LEVEL_ITEM,
        platform_source=source,
        segment=_keyword_segment(row),
        kpis=kpis,
        extra=extra,
    )


def _keyword_segment(row: ShopeeAdsKeywordPeriodRow) -> str:
    """A file row's segment hashes the campaign NAME (unchanged since the reco loader wave); a
    Connector row (batch 7, Shop+ keywords) hashes the campaign ID, so a renamed campaign keeps
    its keyword rows."""
    if row.campaign_id is not None:
        return _short_hash("k", f"id:{row.campaign_id}", row.keyword, row.keyword_type, row.ordinal)
    return _short_hash("k", row.campaign_name, row.keyword, row.keyword_type, row.ordinal)


def campaign_segment(campaign_id: str) -> str:
    """The ``segment`` of an ``ads_campaign_daily`` row: a short hash of the campaign id."""
    return _short_hash("c", campaign_id)


#: ETL-G2 gap 15 (owner Q198 A): the ``segment`` of each ``ads_hourly`` row, one per GMT+7 hour.
ADS_HOUR_SEGMENTS: tuple[str, ...] = tuple(f"ads_hour_{hour:02d}" for hour in range(24))


def ads_hour_segment(hour: int) -> str:
    """The ``segment`` of the ``ads_hourly`` row of GMT+7 ``hour`` (0..23)."""
    return ADS_HOUR_SEGMENTS[hour]


def _ads_hourly(row: ShopeeAdsHourlyRow) -> NormalizedRow:
    """One GMT+7 hour of a finished ads day, the whole shop: a Juli ``ads`` row of its own
    dataset (never an ``ads_campaign_daily`` row, so no spend reader adds it), segment
    ``ads_hour_NN``; the same kpi columns as the campaign day, ``cost`` in ``extra``.

    Accepted from Connector 0.3.47 (one-hour buckets). Connector 0.3.46 replayed the page's own
    graph interval and could post a whole day as one ``ads_hour_00`` row: a reader must skip a day
    whose only ``ads_hourly`` row is ``ads_hour_00`` posted by 0.3.46. 0.3.47 does not re-read those
    days (a day already posted leaves the ads catch-up and history plans), so they stay that way; a
    later re-read of such a day would overwrite ``ads_hour_00`` and add the other hours, the rows
    being keyed by (day, segment)."""
    kpis, extra = _split(row, _ADS_DAILY_KPIS)
    return NormalizedRow(
        day=row.date,
        stream=STREAM_ADS,
        segment=ads_hour_segment(row.hour),
        kpis=kpis,
        extra=extra,
    )


def _ads_campaign_daily(row: ShopeeAdsCampaignDailyRow) -> NormalizedRow:
    """One campaign x one finished day: a Juli ``ads`` overlay row. ``segment`` is a short hash
    of the platform's campaign id, ``platform_source`` the campaign title. The shop-level
    ROAS-target row (no campaign id) keeps segment ``all``."""
    kpis, extra = _split(row, _ADS_DAILY_KPIS)
    if row.campaign_id is None:
        source: str | None = "ads_roas_target"
        segment = SEGMENT_ALL
    else:
        source = (row.campaign_name or "")[:64] or None
        segment = campaign_segment(row.campaign_id)
    return NormalizedRow(
        day=row.date,
        stream=STREAM_ADS,
        platform_source=source,
        segment=segment,
        kpis=kpis,
        extra=extra,
    )


def _ads_snapshot_extra(
    row: ShopeeAdsCampaignSettingRow | ShopeeAdsCampaignDetailRow,
) -> dict[str, Any]:
    """Every field of an ads settings / detail row, JSON-ready: instants as wall-clock ISO text."""
    _, extra = _split(row, {})
    out = {
        key: value.isoformat() if isinstance(value, datetime) else value
        for key, value in extra.items()
    }
    out["campaign_id"] = row.campaign_id  # a key field, which _split leaves out
    return out


def _ads_campaign_setting(row: ShopeeAdsCampaignSettingRow) -> NormalizedRow:
    """One campaign's settings on the capture day: ``segment`` hashes the campaign id, as on
    ``ads_campaign_daily``; ``platform_source`` is the campaign title. The enum values (state,
    type, bidding, placement) are the row model's own validated fields, kept like the daily ads
    row's ``state`` / ``ad_type``."""
    return NormalizedRow(
        day=None,
        stream=STREAM_ADS,
        platform_source=(row.campaign_name or "")[:64] or None,
        segment=campaign_segment(row.campaign_id),
        extra=_ads_snapshot_extra(row),
    )


def _ads_campaign_detail(row: ShopeeAdsCampaignDetailRow) -> NormalizedRow:
    """One ongoing campaign's edit-page limits on the capture day (same segment as its settings)."""
    return NormalizedRow(
        day=None,
        stream=STREAM_ADS,
        platform_source="ads_campaign_detail",
        segment=campaign_segment(row.campaign_id),
        extra=_ads_snapshot_extra(row),
    )


def _promotion_period(row: ShopeePromotionPeriodRow) -> NormalizedRow:
    kpis, extra = _split(row, _PROMOTION_KPIS)
    return NormalizedRow(
        day=None,
        stream=STREAM_PROMO,
        segment=SHOPEE_PROMO_TYPES[row.promo_type],
        kpis=kpis,
        extra=extra,
    )


def _not_metrics(row: Any) -> NormalizedRow:
    raise TypeError(f"{type(row).__name__} has its own table, not a metrics row")


GRANULARITY_DAY = "day"
GRANULARITY_PERIOD = "period"
#: Where a dataset's rows land.
WRITE_DAILY = "daily"  # platform_daily_metrics
WRITE_PERIOD = "period"  # platform_period_metrics (+ platform_items for item rows)
WRITE_FLAGS = "flags"  # platform_product_flags
WRITE_PROMOTIONS = "promotions"  # platform_promotions
WRITE_ITEMS = "items"  # platform_items only
WRITE_ORDER_LINES = "order_lines"  # order_lines (upsert)
WRITE_AFFILIATE_LINES = "affiliate_lines"  # marks existing order_lines
WRITE_ORDER_RETURNS = "order_returns"  # status of existing order_lines (moves up only)
WRITE_ORDER_INCOME = "order_income"  # order_settlements (upsert by rank)
WRITE_ADS_LOG = "ads_log"  # ads_change_log (append-only)
WRITE_ITEM_SNAPSHOTS = "item_snapshots"  # platform_item_snapshots (insert on change)
WRITE_SHOP_HEALTH = "shop_health"  # shop_health_daily (append-only)
WRITE_MARKET_SEARCH = "market_search"  # market_listing_snapshots + market_keyword_snapshots
#: R0 (D468, migration 154): the silver tables below item level
WRITE_SKU_DAILY = "sku_daily"  # sku_metrics_daily (upsert, later capture wins)
WRITE_KEYWORD_DAILY = "keyword_daily"  # ads_keyword_metrics_daily (upsert, later capture wins)
WRITE_KEYWORD_SETTINGS = "keyword_settings"  # ads_keyword_settings (newest snapshot)
#: SCA-B1 (migration 165): the Seller Centre advisor tables (``services/ingest/sc_advisor.py``)
WRITE_SC_TOP_KEYWORDS = "sc_top_keywords"  # sc_keyword_snapshots + sc_read_log
#: sc_competitor_products / _matches / _facts + sc_read_log
WRITE_SC_COMPETING = "sc_competing_products"


@dataclass(frozen=True)
class DatasetSpec:
    platform: str
    name: str
    row_model: type[DatasetRow]
    normalize: Callable[[Any], NormalizedRow]
    #: Whether the platform's numbers depend on "Loại Đơn Hàng" (placed/paid/confirmed).
    has_order_type: bool
    description: str
    granularity: str = GRANULARITY_DAY
    writes: str = WRITE_DAILY
    #: The longest period one post may cover (days); ``schemas.Period`` holds the ceiling.
    max_period_days: int = MAX_PERIOD_DAYS


DATASETS: dict[tuple[str, str], DatasetSpec] = {
    ("shopee", "traffic_overview"): DatasetSpec(
        "shopee",
        "traffic_overview",
        ShopeeTrafficOverviewRow,
        _source_row,
        True,
        "Per day, per L1 source, shop totals (Lưu lượng truy cập sản phẩm › Theo nguồn).",
    ),
    ("shopee", "item_by_source"): DatasetSpec(
        "shopee",
        "item_by_source",
        ShopeeItemBySourceRow,
        _source_row,
        True,
        "Per day, per item × L1 source (Lưu lượng truy cập sản phẩm › Theo sản phẩm).",
    ),
    ("shopee", "item_performance"): DatasetSpec(
        "shopee",
        "item_performance",
        ShopeeItemPerformanceRow,
        _item_performance,
        True,
        "Per day, per item, all sources (Hiệu quả của sản phẩm).",
    ),
    ("shopee", "shop_traffic"): DatasetSpec(
        "shopee",
        "shop_traffic",
        ShopeeShopTrafficRow,
        _shop_traffic,
        False,
        "Per day shop visitors / page views / bounce, device split (Truy cập).",
    ),
    ("shopee", "shop_overview"): DatasetSpec(
        "shopee",
        "shop_overview",
        ShopeeShopOverviewRow,
        _total_row(_SHOP_OVERVIEW_KPIS),
        True,
        "Per day, whole shop: sales, orders, visits, cancels / returns, buyers (Tổng quan).",
    ),
    ("shopee", "product_overview"): DatasetSpec(
        "shopee",
        "product_overview",
        ShopeeProductOverviewRow,
        _total_row(_PRODUCT_OVERVIEW_KPIS),
        True,
        "Per day, the shop's product funnel: visits, add-to-cart, buyers (Sản phẩm › Tổng quan).",
    ),
    ("shopee", "promotion_daily"): DatasetSpec(
        "shopee",
        "promotion_daily",
        ShopeePromotionDailyRow,
        _promotion_daily,
        True,
        "Per day, per promotion type (Khuyến mãi › Biểu đồ).",
    ),
    # batch 8 (A7, Connector 0.3.40; gateway CONNECTOR_0_3_40_DATASETS)
    ("shopee", "promotion_programme_daily"): DatasetSpec(
        "shopee",
        "promotion_programme_daily",
        ShopeePromotionProgrammeDailyRow,
        _promotion_programme,
        True,
        "Per day, per promotion programme, Shopee's raw type id (Khuyến mãi › performance list).",
    ),
    ("shopee", "flash_sale_slot_daily"): DatasetSpec(
        "shopee",
        "flash_sale_slot_daily",
        ShopeeFlashSaleSlotDailyRow,
        _flash_sale_slot,
        True,
        "Per Flash Sale slot, on its start day: the slot's totals (Flash Sale › overview list).",
    ),
    ("shopee", "flash_sale_product_daily"): DatasetSpec(
        "shopee",
        "flash_sale_product_daily",
        ShopeeFlashSaleProductDailyRow,
        _flash_sale_product,
        True,
        "Per product and model of a Flash Sale slot, on its start day (product ranking).",
    ),
    ("shopee", "voucher_daily"): DatasetSpec(
        "shopee",
        "voucher_daily",
        ShopeeVoucherDailyRow,
        _voucher_daily,
        True,
        "Per voucher and day (Voucher › performance list); the DVHT smart voucher kept apart.",
    ),
    ("shopee", "traffic_overview_period"): DatasetSpec(
        "shopee",
        "traffic_overview_period",
        ShopeeTrafficOverviewPeriodRow,
        _source_row,
        True,
        "Per period, per L1 / L2 source, shop totals (… › Theo nguồn lưu lượng, total rows).",
        GRANULARITY_PERIOD,
        WRITE_PERIOD,
    ),
    ("shopee", "shop_overview_period"): DatasetSpec(
        "shopee",
        "shop_overview_period",
        ShopeeShopOverviewPeriodRow,
        _total_row(_SHOP_OVERVIEW_KPIS),
        True,
        "Per period (a month of a monthly roll-up), whole shop: sales, orders, visits, buyers.",
        GRANULARITY_PERIOD,
        WRITE_PERIOD,
    ),
    ("shopee", "item_by_source_period"): DatasetSpec(
        "shopee",
        "item_by_source_period",
        ShopeeItemBySourcePeriodRow,
        _source_row,
        True,
        "Per period, per item × L1 source (Tổng quan › Theo sản phẩm).",
        GRANULARITY_PERIOD,
        WRITE_PERIOD,
    ),
    ("shopee", "product_period"): DatasetSpec(
        "shopee",
        "product_period",
        ShopeeProductPeriodRow,
        _product_period,
        True,
        "Per period, per item / variation, 40 metrics (parentskudetail › Sản Phẩm Hiệu Quả Tốt).",
        GRANULARITY_PERIOD,
        WRITE_PERIOD,
    ),
    ("shopee", "ads_campaign_period"): DatasetSpec(
        "shopee",
        "ads_campaign_period",
        ShopeeAdsCampaignPeriodRow,
        _ads_campaign,
        True,
        "Per report window (up to 100 days), per ad campaign x product (CPC / group campaign).",
        GRANULARITY_PERIOD,
        WRITE_PERIOD,
        MAX_ADS_PERIOD_DAYS,
    ),
    ("shopee", "ads_keyword_period"): DatasetSpec(
        "shopee",
        "ads_keyword_period",
        ShopeeAdsKeywordPeriodRow,
        _ads_keyword,
        True,
        "Per report window (up to 100 days), per ad campaign x product x keyword (CPC keyword).",
        GRANULARITY_PERIOD,
        WRITE_PERIOD,
        MAX_ADS_PERIOD_DAYS,
    ),
    ("shopee", "affiliate_product_period"): DatasetSpec(
        "shopee",
        "affiliate_product_period",
        ShopeeAffiliateProductPeriodRow,
        _affiliate_product,
        False,
        "Per period, per product: affiliate sales, units, orders, clicks, est. commission, ROI.",
        GRANULARITY_PERIOD,
        WRITE_PERIOD,
    ),
    ("shopee", "affiliate_open_campaign_period"): DatasetSpec(
        "shopee",
        "affiliate_open_campaign_period",
        ShopeeAffiliateOpenCampaignPeriodRow,
        _affiliate_open_campaign,
        False,
        "Per period, per product in the Open Campaign: KOLs, sales, units, est. commission.",
        GRANULARITY_PERIOD,
        WRITE_PERIOD,
    ),
    ("shopee", "affiliate_partner_period"): DatasetSpec(
        "shopee",
        "affiliate_partner_period",
        ShopeeAffiliatePartnerPeriodRow,
        _affiliate_partner,
        False,
        "Per period, per affiliate (KOL): sales, orders, clicks, buyers, est. commission, ROI.",
        GRANULARITY_PERIOD,
        WRITE_PERIOD,
    ),
    ("shopee", "affiliate_campaign_terms"): DatasetSpec(
        "shopee",
        "affiliate_campaign_terms",
        ShopeeAffiliateCampaignTermsRow,
        _affiliate_terms,
        False,
        "Per export day, per affiliate campaign x product: commission rate, run dates, status.",
        GRANULARITY_PERIOD,
        WRITE_PERIOD,
    ),
    ("shopee", "affiliate_bill_period"): DatasetSpec(
        "shopee",
        "affiliate_bill_period",
        ShopeeAffiliateBillPeriodRow,
        _affiliate_bill,
        False,
        "Per month, the affiliate settlement bill: commission, tax, cost, deductions.",
        GRANULARITY_PERIOD,
        WRITE_PERIOD,
    ),
    ("shopee", "promotion_period"): DatasetSpec(
        "shopee",
        "promotion_period",
        ShopeePromotionPeriodRow,
        _promotion_period,
        True,
        "Per period, per promotion type total (In-shop Flash Sale metrics › Tổng quan).",
        GRANULARITY_PERIOD,
        WRITE_PERIOD,
    ),
    ("shopee", "product_flags"): DatasetSpec(
        "shopee",
        "product_flags",
        ShopeeProductFlagRow,
        _not_metrics,
        False,
        "Per period, the items Seller Centre flagged (parentskudetail flag sheets).",
        GRANULARITY_PERIOD,
        WRITE_FLAGS,
    ),
    ("shopee", "ads_campaign_daily"): DatasetSpec(
        "shopee",
        "ads_campaign_daily",
        ShopeeAdsCampaignDailyRow,
        _ads_campaign_daily,
        True,
        "Per finished day, per ad campaign (Quảng cáo › Tổng quan), plus the day's ROAS target.",
    ),
    ("shopee", "ads_hourly"): DatasetSpec(
        "shopee",
        "ads_hourly",
        ShopeeAdsHourlyRow,
        _ads_hourly,
        True,
        "Per finished ads day, per GMT+7 hour, whole shop (Dịch vụ hiển thị time graph, "
        "buckets summed; ETL-G2, Connector >= 0.3.47).",
    ),
    ("shopee", "ads_campaign_settings"): DatasetSpec(
        "shopee",
        "ads_campaign_settings",
        ShopeeAdsCampaignSettingRow,
        _ads_campaign_setting,
        False,
        "Per capture day, each ad campaign's settings (Quảng cáo list): type, state, run dates, "
        "budget, ROAS target, bidding, placement, what Shopee lets the seller edit.",
        GRANULARITY_PERIOD,
        WRITE_PERIOD,
    ),
    ("shopee", "ads_campaign_detail"): DatasetSpec(
        "shopee",
        "ads_campaign_detail",
        ShopeeAdsCampaignDetailRow,
        _ads_campaign_detail,
        False,
        "Per capture day, an ongoing campaign's edit-page limits: products, ROAS estimate and "
        "bounds, budget min / max / recommended, spend so far.",
        GRANULARITY_PERIOD,
        WRITE_PERIOD,
    ),
    ("shopee", "item_traffic_sources"): DatasetSpec(
        "shopee",
        "item_traffic_sources",
        ShopeeItemTrafficSourceRow,
        _item_traffic_source,
        True,
        "Per finished day, per item x L1 stream x L2 source (product detail › Lưu lượng truy cập).",
    ),
    ("shopee", "voucher_settings"): DatasetSpec(
        "shopee",
        "voucher_settings",
        ShopeeVoucherSettingRow,
        _not_metrics,
        False,
        "Snapshot of each shop voucher's settings and usage (Voucher của shop › Danh sách).",
        GRANULARITY_PERIOD,
        WRITE_PROMOTIONS,
    ),
    ("shopee", "combo_settings"): DatasetSpec(
        "shopee",
        "combo_settings",
        ShopeeComboSettingRow,
        _not_metrics,
        False,
        "Snapshot of each Combo Khuyến Mãi: times, tiers, products, buyer limit (Khuyến Mãi › "
        "Combo; Connector 0.3.35, read when Juli reads a saved combo back).",
        GRANULARITY_PERIOD,
        WRITE_PROMOTIONS,
    ),
    ("shopee", "item_catalog"): DatasetSpec(
        "shopee",
        "item_catalog",
        ShopeeItemCatalogRow,
        _not_metrics,
        False,
        "Snapshot of the shop's items and variations: name, SKU, status (Sản phẩm › Tất cả).",
        GRANULARITY_PERIOD,
        WRITE_ITEMS,
    ),
    ("shopee", "promotions"): DatasetSpec(
        "shopee",
        "promotions",
        ShopeePromotionRow,
        _not_metrics,
        True,
        "Per period, per promotion program (Khuyến mãi › Danh sách hiệu suất).",
        GRANULARITY_PERIOD,
        WRITE_PROMOTIONS,
    ),
    ("shopee", "order_lines"): DatasetSpec(
        "shopee",
        "order_lines",
        ShopeeOrderLineRow,
        _not_metrics,
        False,
        "Per order line (Đơn hàng › Xuất), PII stripped by the sender; order id is a keyed hash.",
        GRANULARITY_PERIOD,
        WRITE_ORDER_LINES,
    ),
    ("shopee", "order_income"): DatasetSpec(
        "shopee",
        "order_income",
        ShopeeOrderIncomeRow,
        _not_metrics,
        False,
        "Per order, the fees and payout Shopee actually applied (Tài chính › Doanh thu); the "
        "order id is a keyed hash.",
        GRANULARITY_PERIOD,
        WRITE_ORDER_INCOME,
    ),
    ("shopee", "affiliate_shop_period"): DatasetSpec(
        "shopee",
        "affiliate_shop_period",
        ShopeeAffiliateShopPeriodRow,
        _affiliate_shop,
        False,
        "Per period (a day, or the page's period), the shop's affiliate programme totals.",
        GRANULARITY_PERIOD,
        WRITE_PERIOD,
    ),
    ("shopee", "affiliate_shop_campaigns"): DatasetSpec(
        "shopee",
        "affiliate_shop_campaigns",
        ShopeeAffiliateShopCampaignRow,
        _affiliate_shop_campaign,
        False,
        "Per capture day, each of the shop's affiliate campaigns: rate, run dates, budget.",
        GRANULARITY_PERIOD,
        WRITE_PERIOD,
    ),
    ("shopee", "affiliate_commission_period"): DatasetSpec(
        "shopee",
        "affiliate_commission_period",
        ShopeeAffiliateCommissionPeriodRow,
        _affiliate_commission,
        False,
        "Per period, per commission campaign x product: KOLs, units, sales, est. commission.",
        GRANULARITY_PERIOD,
        WRITE_PERIOD,
    ),
    ("shopee", "affiliate_content_period"): DatasetSpec(
        "shopee",
        "affiliate_content_period",
        ShopeeAffiliateContentPeriodRow,
        _affiliate_content,
        False,
        "Per period, the shop's affiliate content: sales, orders, contents, views, likes.",
        GRANULARITY_PERIOD,
        WRITE_PERIOD,
    ),
    ("shopee", "order_returns"): DatasetSpec(
        "shopee",
        "order_returns",
        ShopeeOrderReturnRow,
        _not_metrics,
        False,
        "Per order of the returns list (Trả hàng / Hoàn tiền / Hủy): moves its lines' status.",
        GRANULARITY_PERIOD,
        WRITE_ORDER_RETURNS,
    ),
    ("shopee", "affiliate_order_lines"): DatasetSpec(
        "shopee",
        "affiliate_order_lines",
        ShopeeAffiliateOrderLineRow,
        _not_metrics,
        False,
        "Per affiliate order line (SellerConversionReport): marks the matching order lines.",
        GRANULARITY_PERIOD,
        WRITE_AFFILIATE_LINES,
    ),
    ("shopee", "ads_change_log"): DatasetSpec(
        "shopee",
        "ads_change_log",
        ShopeeAdsChangeLogRow,
        _not_metrics,
        False,
        "Per ad change-log line of a campaign (ops_log_*): budget, products, optimiser.",
        GRANULARITY_PERIOD,
        WRITE_ADS_LOG,
    ),
    ("shopee", "item_snapshot"): DatasetSpec(
        "shopee",
        "item_snapshot",
        ShopeeItemSnapshotRow,
        _not_metrics,
        False,
        "The Connector's product-list read: price, stock, counts, tags per item / model.",
        GRANULARITY_PERIOD,
        WRITE_ITEM_SNAPSHOTS,
    ),
    ("shopee", "shop_health_daily"): DatasetSpec(
        "shopee",
        "shop_health_daily",
        ShopeeShopHealthDailyRow,
        _not_metrics,
        False,
        "Per account-health metric per capture day (Tài khoản › Sức khỏe).",
        GRANULARITY_DAY,
        WRITE_SHOP_HEALTH,
    ),
    ("shopee", "sku_performance"): DatasetSpec(
        "shopee",
        "sku_performance",
        ShopeeSkuPerformanceRow,
        _not_metrics,
        False,
        "Per day, per SKU (variation) of the Data Center product list (models[]); no orders or "
        "traffic below item level (D465). Connector 0.3.43+.",
        GRANULARITY_DAY,
        WRITE_SKU_DAILY,
    ),
    ("shopee", "ads_keyword_daily"): DatasetSpec(
        "shopee",
        "ads_keyword_daily",
        ShopeeAdsKeywordDailyRow,
        _not_metrics,
        True,
        "Per finished day, per DVHT Shop+ keyword (ads report, agg_type keyword). Placed orders, "
        "like every ads report. Connector 0.3.43+.",
        GRANULARITY_DAY,
        WRITE_KEYWORD_DAILY,
        # R0.B5: one report per day -- a window total is never spread over days
        max_period_days=1,
    ),
    ("shopee", "ads_keyword_settings"): DatasetSpec(
        "shopee",
        "ads_keyword_settings",
        ShopeeAdsKeywordSettingRow,
        _not_metrics,
        False,
        "Snapshot of each DVHT Shop+ keyword's bid, match type and state. Connector 0.3.43+.",
        GRANULARITY_PERIOD,
        WRITE_KEYWORD_SETTINGS,
    ),
    ("shopee", "market_search"): DatasetSpec(
        "shopee",
        "market_search",
        ShopeeMarketSearchRow,
        _not_metrics,
        False,
        "Page 1 of a public Shopee search for one of the shop's keywords (P92 B-10): the public "
        "market lane, no buyer data.",
        GRANULARITY_PERIOD,
        WRITE_MARKET_SEARCH,
    ),
    ("shopee", "sc_top_keywords"): DatasetSpec(
        "shopee",
        "sc_top_keywords",
        ShopeeScTopKeywordRow,
        _not_metrics,
        False,
        "Seller Centre Top Từ Khóa (Quân Sư Bán Hàng): the shop's top 3 L1 categories x 30 "
        "keywords, search count and 0-100 score as read, dated by the VN read day. Weekly. "
        "Connector 0.3.52+ (SCA-B1).",
        GRANULARITY_PERIOD,
        WRITE_SC_TOP_KEYWORDS,
        # one read day per post: the period is the read day (``sc_advisor.check_post``)
        max_period_days=1,
    ),
    ("shopee", "sc_competing_products"): DatasetSpec(
        "shopee",
        "sc_competing_products",
        ShopeeScCompetingProductRow,
        _not_metrics,
        False,
        "Seller Centre Sản Phẩm Cạnh Tranh (Quân Sư Bán Hàng): at most 5 other shops' products "
        "Shopee matched to each own product read, public listing data only. Connector 0.3.52+ "
        "(SCA-B1).",
        GRANULARITY_PERIOD,
        WRITE_SC_COMPETING,
        max_period_days=1,
    ),
}


#: Datasets a platform API sync fetches itself and watches for drift (batch 6, T6-G): the TikTok
#: poll steps whose answer has field expectations (``integrations/tiktok/schema_expectations``,
#: ``Expectation.dataset``). Batch 7 (b6-gap-drift-unwatched) added returns, inventory and the
#: analytics stage (soft-only: no required field, so it never stops). They share the drift row
#: (``ingest_dataset_status``) with the Connector datasets above but are never in ``DATASETS``:
#: no Connector posts them, so the gateway and the payload allowlist must not accept them, and
#: ``dataset_status`` (the seller's Connector page, the popup) does not list them.
API_DATASETS: frozenset[tuple[str, str]] = frozenset(
    {
        ("tiktok", "orders"),
        ("tiktok", "products"),
        ("tiktok", "returns"),
        ("tiktok", "inventory"),
        ("tiktok", "analytics"),
    }
)


def dataset_spec(platform: str, dataset: str) -> DatasetSpec | None:
    return DATASETS.get((platform, dataset))


def normalize_rows(spec: DatasetSpec, rows: list[DatasetRow]) -> list[NormalizedRow]:
    """Map validated rows; the caller has already refused duplicate keys."""
    return [spec.normalize(row) for row in rows]


def effective_order_type(spec: DatasetSpec, order_type: str | None) -> str:
    return (order_type or ORDER_TYPE_NONE) if spec.has_order_type else ORDER_TYPE_NONE
