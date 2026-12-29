"""The ingest contract (D31.3): request body and one strict row model per dataset.

Rows carry the PLATFORM's own field names (Shopee Seller Centre's, from the
2026-10-12 recon: ``~/shopee-corpus/seller-centre-internal/01..02``) so the
mapping to Juli's streams and KPIs happens once, here on the server
(``mapping.py``), whatever the source -- extension, file upload, vendor or,
later, the official API. Anything a source sees that the contract does not name
goes in the row's ``extra`` object; its numbers, booleans and nulls are kept in
the normalized row. A STRING value there is accepted (a source is not refused for
sending one) and dropped on the server: free text could carry a buyer's name or
message, and the raw copy's allowlist keeps the same three types (owner decision
D16; ``services/privacy/payload_allowlist._filter_open_numeric``).

Units, as Seller Centre's API returns them (rates unverified on non-zero data;
the D31.6 recon confirms them):

- money (``sales``, ``sales_per_order``, ``ads_expense``) in VND, a number;
- counts may be FRACTIONAL (``orders``, ``units``: a multi-item order is
  apportioned across its items);
- rates (``ctr``, ``*_rate``, ``conversion``) are FRACTIONS in [0, 1]; a
  percentage (e.g. 3.2 for 3.2 %) is refused, so a unit change at Shopee
  surfaces as a 422 / drift instead of being stored 100× wrong;
- ``date`` is the Seller Centre calendar day (GMT+7), ``YYYY-MM-DD``.
"""

from __future__ import annotations

import logging
from datetime import date, datetime
from decimal import Decimal
from typing import Annotated, Any, Literal

from pydantic import (
    AwareDatetime,
    BaseModel,
    ConfigDict,
    Field,
    StrictBool,
    StrictInt,
    StringConstraints,
    field_validator,
    model_validator,
)

logger = logging.getLogger(__name__)

#: Hard limits (the route also caps the body at ``MAX_BODY_BYTES``).
#: Below nginx's default 1 MiB `client_max_body_size` on api.app-juli.com.
MAX_BODY_BYTES = 1_000_000
MAX_ROWS = 2_000
MAX_PERIOD_DAYS = 31
#: Seller Centre's ad reports cover a three-month window; only ``ads_campaign_period``
#: may exceed ``MAX_PERIOD_DAYS`` (its ``DatasetSpec.max_period_days``), up to this ceiling.
MAX_ADS_PERIOD_DAYS = 100
MAX_EXTRA_KEYS = 60
MAX_EXTRA_STRING = 200
#: The most gallery images an ``item_snapshot`` row carries (Shopee allows 9; margin kept).
GALLERY_MAX = 12

_BIG = Decimal("1e15")

Count = Annotated[Decimal, Field(ge=0, le=_BIG, allow_inf_nan=False)]
SignedCount = Annotated[Decimal, Field(ge=-_BIG, le=_BIG, allow_inf_nan=False)]
Money = Annotated[Decimal, Field(ge=0, le=_BIG, allow_inf_nan=False)]
Rate = Annotated[Decimal, Field(ge=0, le=1, allow_inf_nan=False)]
Ratio = Annotated[Decimal, Field(ge=0, le=Decimal(100_000), allow_inf_nan=False)]
ItemId = Annotated[str, StringConstraints(pattern=r"^[0-9]{1,32}$")]
ExtraKey = Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9_.\-]{1,64}$")]
ExtraValue = (
    Annotated[str, StringConstraints(max_length=MAX_EXTRA_STRING)] | int | float | bool | None
)

SHOPEE_L1_SOURCES: tuple[str, ...] = (
    "psd_label_product_card",
    "psd_label_seller_live",
    "psd_label_seller_video",
    "psd_label_affiliate",
    "psd_label_shopee_ads",
)
ShopeeL1Source = Literal[
    "psd_label_product_card",
    "psd_label_seller_live",
    "psd_label_seller_video",
    "psd_label_affiliate",
    "psd_label_shopee_ads",
]

_CARD_LIKE: dict[str, str] = {
    "Tìm kiếm": "search",
    "Đề xuất": "recommend",
    "Cửa hàng": "shop_page",
    "Giỏ hàng": "cart",
    "Đơn mua của tôi": "my_orders",
    "Khác": "other",
    # The Connector (traffic/overview ``breakdown[].source``) sends Shopee's raw codes.
    "psd_label_shop": "shop_page",
    "psd_label_search": "search",
    "psd_label_recommendation": "recommend",
    "psd_label_shopping_cart": "cart",
    "psd_label_my_orders": "my_orders",
    "psd_label_my_purchase": "my_orders",  # the code Seller Centre actually sends (seen 2026-11-19)
    "psd_label_others": "other",
}
#: Seller Centre's level-2 source labels (``… › Theo nguồn lưu lượng``, every client shop B export
#: 11/2025-10/2026) → Juli's ``segment`` code, per L1 source (ADR-117 §1). An L2 row is a
#: breakdown of its L1 total (segment ``all``) and is never added to it. A label not
#: listed is refused (422), never filed under ``other``.
SHOPEE_L2_SOURCES: dict[str, dict[str, str]] = {
    "psd_label_product_card": {
        **_CARD_LIKE,
        "Khuyến mãi": "promo",
        "Chat": "chat",
        "psd_label_promotion": "promo",
        "psd_label_chat": "chat",
    },
    "psd_label_seller_live": {
        **_CARD_LIKE,
        "Thẻ Live": "live_tab",
        "Trang chủ Shopee Live": "live_home",
        "Video": "video",
    },
    "psd_label_seller_video": {
        **_CARD_LIKE,
        "Thẻ Video": "video_tab",
        "Trang chủ Shopee Video": "video_home",
    },
    "psd_label_affiliate": {
        "Affiliate Live": "aff_live",
        "Affiliate Video": "aff_video",
        "psd_label_affiliate_live": "aff_live",
        "psd_label_affiliate_video": "aff_video",
    },
    "psd_label_shopee_ads": {
        "Quảng cáo GMV tối đa ROAS tùy chỉnh cho sản phẩm": "ads_roas_custom",
        "Quảng cáo GMV tối đa tự động đấu thầu cho sản phẩm": "ads_auto_bid",
        "Quảng cáo cửa hàng": "ads_shop",
        "Product Ads (GMV Max-Shop)": "ads_gmvmax_shop",
        "Khác": "other",
        "psd_label_productgmvmax_customroas_ads": "ads_roas_custom",
        "psd_label_productgmvmax_autobidding_ads": "ads_auto_bid",  # seen 2026-11-19
        "psd_label_shop_ads": "ads_shop",
    },
}
#: A raw Shopee source code not listed above (``psd_label_*``) is a new Shopee source, not a
#: bad row: it is kept as segment ``o:<code>`` and logged (never refused, never ``other``).
SHOPEE_CODE_PREFIX = "psd_label_"


def l2_segment(source: str, sub_source: str) -> str:
    """The ``segment`` of an L2 row; an unlisted raw ``psd_label_*`` code is kept, logged."""
    known = SHOPEE_L2_SOURCES[source].get(sub_source)
    if known is not None:
        return known
    logger.warning("ingest.traffic_source_drift source=%s sub_source=%s", source, sub_source)
    return f"o:{sub_source.removeprefix(SHOPEE_CODE_PREFIX)}"[:16]


#: Seller Centre's promotion types (``discount`` › ``Biểu đồ`` / ``Danh sách hiệu suất``)
#: → Juli's code. ``all`` is Shopee's own total row.
SHOPEE_PROMO_TYPES: dict[str, str] = {
    "Tất cả": "all",
    "Khuyến Mãi": "discount",
    "Chương Trình Khuyến Mãi": "discount",
    "Combo Khuyến Mãi": "bundle",
    "Mua Kèm Deal Sốc": "add_on_deal",
    "Flash Sale": "flash_sale",
    "Voucher": "voucher",
}


class DatasetRow(BaseModel):
    """Every dataset row: an open ``extra`` object."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    extra: dict[ExtraKey, ExtraValue] = Field(default_factory=dict)

    @field_validator("extra")
    @classmethod
    def _extra_bounded(cls, value: dict[str, Any]) -> dict[str, Any]:
        if len(value) > MAX_EXTRA_KEYS:
            raise ValueError(f"extra has more than {MAX_EXTRA_KEYS} keys")
        # D16: numbers, booleans and nulls only -- a string is dropped, never stored.
        return {key: item for key, item in value.items() if not isinstance(item, str)}

    def key(self) -> tuple[Any, ...]:
        return ()


class RowBase(DatasetRow):
    """A daily row: its platform calendar day."""

    date: date

    def key(self) -> tuple[Any, ...]:
        return (self.date,)


class PeriodRowBase(DatasetRow):
    """A row that totals the body's whole period (``granularity: "period"``, ADR-117 §2)."""


class _SourceMetricFields(BaseModel):
    """The per-source metric set of ``/api/mydata/v1/product/traffic/overview/``."""

    source: ShopeeL1Source
    #: The L2 label (``SHOPEE_L2_SOURCES``); None on the L1 total row.
    sub_source: Annotated[str, StringConstraints(max_length=120)] | None = None
    sales: Money | None = None
    orders: Count | None = None
    units: Count | None = None
    buyers: Count | None = None
    product_impressions: Count | None = None
    unique_product_impressions: Count | None = None
    product_clicks: Count | None = None
    unique_product_clicks: Count | None = None
    ctr: Rate | None = None
    product_clicks_to_orders_rate: Rate | None = None
    conversion: Rate | None = None
    sales_per_order: Money | None = None
    live_views: Count | None = None
    live_viewers: Count | None = None
    video_views: Count | None = None
    video_viewers: Count | None = None
    content_views: Count | None = None
    content_viewers: Count | None = None
    ads_impressions: Count | None = None
    ads_expense: Money | None = None
    ads_roas: Ratio | None = None

    @model_validator(mode="after")
    def _known_sub_source(self) -> _SourceMetricFields:
        if (
            self.sub_source is not None
            and self.sub_source not in SHOPEE_L2_SOURCES[self.source]
            and not self.sub_source.startswith(SHOPEE_CODE_PREFIX)
        ):
            raise ValueError(f"unknown sub_source for {self.source}")
        return self


class ShopeeSourceMetrics(RowBase, _SourceMetricFields):
    """One day of the per-source metric set."""

    def key(self) -> tuple[Any, ...]:
        return (self.date, self.source, self.sub_source)


class ShopeeTrafficOverviewRow(ShopeeSourceMetrics):
    """``shopee.traffic_overview``: one day × one L1 source, shop totals."""


class ShopeeItemBySourceRow(ShopeeSourceMetrics):
    """``shopee.item_by_source``: one day × one item × one L1 source.

    PROVISIONAL: ``/api/mydata/v1/product/traffic/item-list/`` returned no
    items in the first recon; the item row's own field names are pinned by the
    D31.6 second recon. Until then the extension maps whatever it can onto the
    source metric names above and puts the rest in ``extra``.
    """

    item_id: ItemId
    item_name: Annotated[str, StringConstraints(max_length=255)] | None = None

    def key(self) -> tuple[Any, ...]:
        return (self.date, self.item_id, self.source, self.sub_source)


class ShopeeItemPerformanceRow(RowBase):
    """``shopee.item_performance``: one day × one item, all sources.

    PROVISIONAL like ``item_by_source`` (``/api/mydata/v4/product/performance/``
    items were empty): the names follow the shop-level overview (``uv``,
    ``atc_uv``, ``atc_rate``) with the order-type prefix stripped by the source.
    """

    item_id: ItemId
    item_name: Annotated[str, StringConstraints(max_length=255)] | None = None
    sales: Money | None = None
    orders: Count | None = None
    units: Count | None = None
    buyers: Count | None = None
    product_impressions: Count | None = None
    product_clicks: Count | None = None
    ctr: Rate | None = None
    uv: Count | None = None
    pv: Count | None = None
    atc_uv: Count | None = None
    atc_units: Count | None = None
    atc_rate: Rate | None = None
    conversion_rate: Rate | None = None

    def key(self) -> tuple[Any, ...]:
        return (self.date, self.item_id)


#: R0 (D468, G32): the Data Center item list names its traffic fields differently from the
#: canonical item-performance row. ONE list, read by both sides: the Connector maps the key to the
#: value before it posts, the backend test and ``contracts/parity/connector_item_aliases.json``
#: pin it. Every value is a field of :class:`ShopeeItemPerformanceRow`.
ITEM_PERFORMANCE_ALIASES: dict[str, str] = {
    "product_card_clicks": "product_clicks",
    "product_card_impressions": "product_impressions",
    "add_to_cart_units": "atc_units",
    "add_to_cart_buyers": "atc_uv",
    "uv_to_add_to_cart_rate": "atc_rate",
}


class DatasetFreshnessAnswer(BaseModel):
    """``freshness.<dataset>`` of the v2 read-days answer (R0, D468 C4): the wire form of one daily
    dataset's freshness. ISO days (strings), unlike the internal ``freshness.DatasetFreshness``
    record, which holds dates and is converted by ``read_days.freshness_fields``.
    ``reread_days`` are days read before Shopee settled them, to read again."""

    model_config = ConfigDict(extra="allow")

    last_day: str | None = None
    complete: bool
    gaps: list[str] = Field(default_factory=list)
    unavailable: dict[str, str] = Field(default_factory=dict)
    reread_days: list[str] = Field(default_factory=list)


class ReadDaysAnswer(BaseModel):
    """The answer of ``GET /v1/connector/shopee/read-days``: ONE definition of the wire shape (the
    route's ``response_model``). A Connector < 0.3.38 gets the v1 keys only (``as_of``,
    ``window_days``, ``datasets``, and ``unsettled_orders`` from 0.3.37); a later one adds the v2
    keys (all Optional here). ``extra="allow"`` so any key the builder adds passes unchanged and an
    old Connector sees exactly what it saw before."""

    model_config = ConfigDict(extra="allow")

    as_of: str
    window_days: int
    datasets: dict[str, dict[str, list[str]]]
    unsettled_orders: dict[str, list[str]] | None = None
    # v2 (Connector >= 0.3.38)
    contract: int | None = None
    windows: dict[str, int] | None = None
    already_fresh: list[str] | None = None
    not_available: dict[str, dict[str, str]] | None = None
    freshness: dict[str, DatasetFreshnessAnswer] | None = None
    # the route's role / lease keys (v2)
    role: str | None = None
    takeover_at: str | None = None
    skip_reads: bool | None = None
    skip_readers: list[str] | None = None
    others_used: int | None = None


class ShopeeSkuPerformanceRow(RowBase):
    """``shopee.sku_performance`` (R0, D468): one SKU (a ``models[]`` entry of
    ``/api/mydata/v4/product/performance/``) x one GMT+7 day. Key: item x model x day.

    Shopee gives no orders count and no traffic (clicks, impressions, visitors) below item level
    (D465), so the row has no such field (``extra="forbid"`` refuses one). A value Shopee did not
    send is None, never 0. The repeat-order rates and days live in ``extra``."""

    item_id: ItemId
    model_id: ItemId
    model_name: Annotated[str, StringConstraints(max_length=255)] | None = None
    status: Annotated[str, StringConstraints(max_length=32)] | None = None
    add_to_cart_units: Count | None = None
    add_to_cart_buyers: Count | None = None
    placed_sales: Money | None = None
    placed_units: Count | None = None
    placed_buyers: Count | None = None
    paid_sales: Money | None = None
    paid_units: Count | None = None
    paid_buyers: Count | None = None
    confirmed_sales: Money | None = None
    confirmed_units: Count | None = None
    confirmed_buyers: Count | None = None
    paid_sales_per_buyers: Money | None = None
    placed_to_paid_buyers_rate: Rate | None = None
    placed_to_confirmed_buyers_rate: Rate | None = None

    def key(self) -> tuple[Any, ...]:
        return (self.date, self.item_id, self.model_id)


class ShopeeShopTrafficRow(RowBase):
    """``shopee.shop_traffic``: ``/api/mydata/traffic/dashboard/*`` per day × device."""

    device: Literal["all", "pc", "app"]
    visitors: Count | None = None
    page_views: Count | None = None
    avg_page_views: Count | None = None
    avg_stay_time: Count | None = None  # seconds
    bounce_rate: Rate | None = None
    new_visitors: Count | None = None
    existing_visitors: Count | None = None
    #: Net: Seller Centre shows a negative day when more buyers unfollowed.
    new_followers: SignedCount | None = None

    def key(self) -> tuple[Any, ...]:
        return (self.date, self.device)


class _ShopOverviewFields(BaseModel):
    """The shop-level metric set of Phân tích bán hàng › Tổng quan (one order type per post)."""

    sales: Money | None = None
    sales_excl_shopee_subsidy: Money | None = None
    orders: Count | None = None
    sales_per_order: Money | None = None
    product_clicks: Count | None = None
    visitors: Count | None = None
    #: Not posted by the file loader: orders / visitors can exceed 1 on a tiny day (G-01),
    #: and readers recompute it from the counts. Kept for senders that do state it.
    conversion_rate: Rate | None = None
    cancelled_orders: Count | None = None
    cancelled_sales: Money | None = None
    returned_orders: Count | None = None
    returned_sales: Money | None = None
    buyers: Count | None = None
    new_buyers: Count | None = None
    existing_buyers: Count | None = None
    #: Net, like ``new_followers``: Seller Centre shows a small negative on some days.
    potential_buyers: SignedCount | None = None
    repeat_purchase_rate: Rate | None = None


class ShopeeShopOverviewRow(RowBase, _ShopOverviewFields):
    """``shopee.shop_overview``: one day, whole shop (Phân tích bán hàng › Tổng quan).

    One post per order type: the export has a sheet each for placed / confirmed / paid.
    """


class ShopeeShopOverviewPeriodRow(PeriodRowBase, _ShopOverviewFields):
    """``shopee.shop_overview_period``: the shop's totals over the body's period.

    A shop-stats workbook exported with the monthly granularity has one row per month
    (dated the 1st): each month is one post whose period is that month, never a day row.
    """


class ShopeeProductOverviewRow(RowBase):
    """``shopee.product_overview``: one day, the shop's product funnel (Sản phẩm › Tổng quan).

    The export holds placed and confirmed values in one row; the source posts each order
    type separately, repeating the order-independent fields.
    """

    product_visitors: Count | None = None
    product_page_views: Count | None = None
    products_visited: Count | None = None
    bounced_visitors: Count | None = None
    bounce_rate: Rate | None = None
    search_clicks: Count | None = None
    likes: Count | None = None
    atc_visitors: Count | None = None
    atc_units: Count | None = None
    atc_rate: Rate | None = None
    buyers: Count | None = None
    units: Count | None = None
    products_sold: Count | None = None
    sales: Money | None = None
    conversion_rate: Rate | None = None


class ShopeePromotionDailyRow(RowBase):
    """``shopee.promotion_daily``: one day x one promotion type (Khuyến mãi › Biểu đồ)."""

    promo_type: Annotated[str, StringConstraints(max_length=64)]
    sales: Money | None = None
    orders: Count | None = None
    units: Count | None = None
    buyers: Count | None = None
    sales_per_buyer: Money | None = None

    @field_validator("promo_type")
    @classmethod
    def _known_promo_type(cls, value: str) -> str:
        if value not in SHOPEE_PROMO_TYPES:
            raise ValueError("unknown promo_type")
        return value

    def key(self) -> tuple[Any, ...]:
        return (self.date, self.promo_type)


class ShopeePromotionProgrammeDailyRow(RowBase):
    """``shopee.promotion_programme_daily`` (batch 8, Connector 0.3.40): one day x one programme of
    Phân tích bán hàng › Khuyến mãi (the performance-list answer's own rows and field names).
    ``promotion_type`` is Shopee's raw id: 2 (shop programme) and 3 (combo) are confirmed, 4 is not
    (an add-on deal is assumed, unconfirmed), so no label is derived from it here."""

    promotion_id: ItemId
    promotion_type: Annotated[int, Field(ge=0, le=999)]
    promotion_name: Annotated[str, StringConstraints(max_length=255)] | None = None
    #: unix seconds, as Seller Centre answers
    start_time: Annotated[int, Field(ge=0, le=10**10)] | None = None
    end_time: Annotated[int, Field(ge=0, le=10**10)] | None = None
    sales: Money | None = None
    orders: Count | None = None
    units: Count | None = None
    buyers: Count | None = None
    sales_per_buyer: Money | None = None

    def key(self) -> tuple[Any, ...]:
        return (self.date, self.promotion_id)


class ShopeeFlashSaleSlotDailyRow(RowBase):
    """``shopee.flash_sale_slot_daily`` (batch 8, Connector 0.3.40): one Flash Sale slot
    (``flash_sale_id``) of the overview list, on the slot's start day; its totals so far."""

    flash_sale_id: ItemId
    end_day: date | None = None
    sales: Money | None = None
    orders: Count | None = None
    units: Count | None = None
    buyers: Count | None = None
    sales_per_buyer: Money | None = None
    product_impression: Count | None = None
    product_clicks: Count | None = None
    reminder_clicks: Count | None = None
    #: the capture does not show its scale (a fraction or a percent): kept as sent
    conversion_rate: Ratio | None = None

    def key(self) -> tuple[Any, ...]:
        return (self.date, self.flash_sale_id)


#: Seller Centre's "not available" value in the voucher list's contribution columns (capture
#: 2026-12-09): stored as NULL, never as a number.
SC_NOT_AVAILABLE = -1_000_000
#: A Seller Centre enum (status, creator / voucher / reward type, funding type): kept as sent.
ScCode = Annotated[str, StringConstraints(max_length=32)]


def _code_or_none(value: Any) -> Any:
    """A number or a string enum as a short string (``2`` -> ``"2"``)."""
    if isinstance(value, bool) or value is None:
        return value
    if isinstance(value, int | float | Decimal):
        return str(int(value)) if value == int(value) else str(value)
    return value


def _not_available_is_none(value: Any) -> Any:
    """Seller Centre's -1000000 sentinel is "not available": NULL."""
    try:
        if (
            value is not None
            and not isinstance(value, bool)
            and Decimal(str(value)) == SC_NOT_AVAILABLE
        ):
            return None
    except (ArithmeticError, ValueError):
        return value
    return value


#: the voucher list's creator_type / voucher_type of the DVHT smart voucher ("Voucher Thông Minh
#: của Dịch Vụ Hiển Thị"): ads-funded, so its cost is kept apart from the shop's own vouchers
DVHT_SMART_VOUCHER = ("2", "13")


class ShopeeVoucherDailyRow(RowBase):
    """``shopee.voucher_daily`` (batch 8, Connector 0.3.40, A7): one voucher x one day of Phân tích
    bán hàng › Voucher (``/api/mydata/marketing/voucher/performance/``, ``period=day``), the
    answer's own field names. The DVHT smart voucher (:data:`DVHT_SMART_VOUCHER`) is ads-funded:
    :attr:`ads_funded` keeps it apart (its cost is never added on top of the ads spend)."""

    promotion_id: ItemId
    voucher_name: Annotated[str, StringConstraints(max_length=255)] | None = None
    voucher_code: Annotated[str, StringConstraints(max_length=64)] | None = None
    creator_type: ScCode | None = None
    voucher_type: ScCode | None = None
    reward_type: ScCode | None = None
    funding_type: ScCode | None = None
    status: ScCode | None = None
    create_time: Annotated[int, Field(ge=0, le=10**10)] | None = None
    start_time: Annotated[int, Field(ge=0, le=10**10)] | None = None
    end_time: Annotated[int, Field(ge=0, le=10**10)] | None = None
    buyers: Count | None = None
    sales: Money | None = None
    sales_per_buyer: Money | None = None
    claims: Count | None = None
    orders: Count | None = None
    usage_rate: Ratio | None = None
    cost: Money | None = None
    units: Count | None = None
    shopee_contribution: Money | None = None
    seller_contribution: Money | None = None
    rovi: Money | None = None
    new_followers: Count | None = None
    viewers: Count | None = None
    follower_contribution: Money | None = None
    claim_rate: Ratio | None = None

    @field_validator(
        "creator_type", "voucher_type", "reward_type", "funding_type", "status", mode="before"
    )
    @classmethod
    def _codes(cls, value: Any) -> Any:
        return _code_or_none(value)

    @field_validator(
        "shopee_contribution",
        "seller_contribution",
        "follower_contribution",
        "rovi",
        "cost",
        "sales",
        "sales_per_buyer",
        "usage_rate",
        "claim_rate",
        mode="before",
    )
    @classmethod
    def _sentinel(cls, value: Any) -> Any:
        return _not_available_is_none(value)

    @property
    def ads_funded(self) -> bool:
        return (self.creator_type, self.voucher_type) == DVHT_SMART_VOUCHER

    def key(self) -> tuple[Any, ...]:
        return (self.date, self.promotion_id)


class ShopeeFlashSaleProductDailyRow(RowBase):
    """``shopee.flash_sale_product_daily`` (batch 8, Connector 0.3.40, A7): one product (no
    ``model_id``) or one of its models in one Flash Sale slot, on the slot's start day
    (``/api/mydata/v3/marketing/flash-sale-details/product-ranking/``, joined on
    ``flash_sale_id = promotion_id``)."""

    flash_sale_id: ItemId
    item_id: ItemId
    model_id: ItemId | None = None
    end_day: date | None = None
    sequence: Annotated[int, Field(ge=0, le=100_000)] | None = None
    item_name: Annotated[str, StringConstraints(max_length=255)] | None = None
    model_name: Annotated[str, StringConstraints(max_length=255)] | None = None
    sku: Annotated[str, StringConstraints(max_length=100)] | None = None
    parent_sku: Annotated[str, StringConstraints(max_length=100)] | None = None
    status: ScCode | None = None
    deleted: bool | None = None
    campaign_stock: Count | None = None
    discount_price: Money | None = None
    orders: Count | None = None
    units: Count | None = None
    sales: Money | None = None
    reminder_clicks: Count | None = None
    product_impression: Count | None = None
    product_clicks: Count | None = None

    @field_validator("status", mode="before")
    @classmethod
    def _code(cls, value: Any) -> Any:
        return _code_or_none(value)

    def key(self) -> tuple[Any, ...]:
        return (self.date, self.flash_sale_id, self.item_id, self.model_id or "")


# -- period rows (``period.granularity == "period"``, ADR-117 §2) ----------------------


class ShopeeTrafficOverviewPeriodRow(PeriodRowBase, _SourceMetricFields):
    """``shopee.traffic_overview_period``: the period's total per L1 / L2 source."""

    def key(self) -> tuple[Any, ...]:
        return (self.source, self.sub_source)


class ShopeeItemBySourcePeriodRow(PeriodRowBase, _SourceMetricFields):
    """``shopee.item_by_source_period``: the period's total per item x L1 source
    (Tổng quan › ``Theo sản phẩm``)."""

    item_id: ItemId
    item_name: Annotated[str, StringConstraints(max_length=500)] | None = None
    item_status: Annotated[str, StringConstraints(max_length=64)] | None = None

    def key(self) -> tuple[Any, ...]:
        return (self.item_id, self.source, self.sub_source)


class ShopeeProductPeriodRow(PeriodRowBase):
    """``shopee.product_period``: the period's total per item or variation
    (``parentskudetail`` › ``Sản Phẩm Hiệu Quả Tốt``; ``variation_id`` empty = the item).

    The export holds placed and confirmed values in one row; the source posts each order
    type separately, repeating the order-independent fields.
    """

    item_id: ItemId
    variation_id: Annotated[str, StringConstraints(pattern=r"^[0-9]{0,32}$")] = ""
    item_name: Annotated[str, StringConstraints(max_length=500)] | None = None
    variation_name: Annotated[str, StringConstraints(max_length=255)] | None = None
    item_status: Annotated[str, StringConstraints(max_length=64)] | None = None
    variation_status: Annotated[str, StringConstraints(max_length=64)] | None = None
    seller_sku: Annotated[str, StringConstraints(max_length=100)] | None = None
    sales: Money | None = None
    orders: Count | None = None
    units: Count | None = None
    buyers: Count | None = None
    product_impressions: Count | None = None
    product_clicks: Count | None = None
    ctr: Rate | None = None
    unique_product_impressions: Count | None = None
    unique_product_clicks: Count | None = None
    product_clicks_to_orders_rate: Rate | None = None
    conversion_rate: Rate | None = None
    sales_per_order: Money | None = None
    product_visitors: Count | None = None
    product_page_views: Count | None = None
    bounced_visitors: Count | None = None
    bounce_rate: Rate | None = None
    search_clicks: Count | None = None
    likes: Count | None = None
    atc_visitors: Count | None = None
    atc_units: Count | None = None
    atc_rate: Rate | None = None
    repeat_purchase_rate: Rate | None = None
    repeat_purchase_days: Annotated[Decimal, Field(ge=0, le=10_000)] | None = None

    def key(self) -> tuple[Any, ...]:
        return (self.item_id, self.variation_id)


class ShopeeProductFlagRow(PeriodRowBase):
    """``shopee.product_flags``: an item Seller Centre listed in one of its flag sheets for
    the period (``parentskudetail``: Sản Phẩm Mới, Giá (không) cạnh tranh, … DVHT)."""

    item_id: ItemId
    flag: Literal[
        "new_product",
        "price_competitive",
        "price_uncompetitive",
        "ads_grow",
        "ads_optimize",
        "ads_track",
    ]

    def key(self) -> tuple[Any, ...]:
        return (self.item_id, self.flag)


class ShopeePromotionRow(PeriodRowBase):
    """``shopee.promotions``: one program's results over the period
    (Khuyến mãi › ``Danh sách hiệu suất``). Run times are Seller Centre's wall clock."""

    program_name: Annotated[str, StringConstraints(min_length=1, max_length=255)]
    promo_type: Annotated[str, StringConstraints(max_length=64)]
    starts_at: datetime
    ends_at: datetime | None = None
    #: Place among the export's programs sharing type, name and start (no program id).
    ordinal: Annotated[int, Field(ge=0, le=999)] = 0
    status: Annotated[str, StringConstraints(max_length=64)] | None = None
    sales: Money | None = None
    orders: Count | None = None
    units: Count | None = None
    buyers: Count | None = None
    sales_per_buyer: Money | None = None

    @field_validator("promo_type")
    @classmethod
    def _known_promo_type(cls, value: str) -> str:
        if value not in SHOPEE_PROMO_TYPES:
            raise ValueError("unknown promo_type")
        return value

    def key(self) -> tuple[Any, ...]:
        return (self.promo_type, self.program_name, self.starts_at, self.ordinal)


class ShopeeAdsCampaignPeriodRow(PeriodRowBase):
    """``shopee.ads_campaign_period``: one ad campaign x product over the report's window
    (``Báo cáo Dịch vụ Hiển thị trả theo CPC``, ``Chiến dịch nhóm``).

    The export totals a window (about three months), not days, so it is a period row and is
    never spread over days. ``item_id`` is None for a shop-level campaign (no product). The
    campaign name is the seller's own listing text. Rates are fractions; ``acos`` and the
    ROAS fields are ratios that may exceed 1. Counts and money are the ad's own attribution
    (the report counts placed orders); ``direct_*`` is the same measure for the clicked
    product only.
    """

    campaign_name: Annotated[str, StringConstraints(min_length=1, max_length=255)]
    #: F4.5 (Connector 0.3.29): Shopee's campaign id. When present it is the campaign's key
    #: (the same one ``ads_campaign_daily`` uses), so a campaign keeps one key across days and
    #: periods; the name and place are only the fallback (an export has no id).
    campaign_id: Annotated[str, StringConstraints(pattern=r"^[0-9]{1,32}$")] | None = None
    item_id: ItemId | None = None
    #: Place among rows sharing campaign and product in one export.
    ordinal: Annotated[int, Field(ge=0, le=999)] = 0
    running: bool | None = None
    ads_impressions: Count | None = None
    ad_clicks: Count | None = None
    ctr: Ratio | None = None
    add_to_cart: Count | None = None
    add_to_cart_rate: Ratio | None = None
    conversions: Count | None = None
    direct_conversions: Count | None = None
    conversion_rate: Ratio | None = None
    direct_conversion_rate: Ratio | None = None
    cost_per_conversion: Money | None = None
    direct_cost_per_conversion: Money | None = None
    units_sold: Count | None = None
    direct_units_sold: Count | None = None
    sales: Money | None = None
    direct_sales: Money | None = None
    ads_expense: Money | None = None
    ads_roas: Ratio | None = None
    direct_roas: Ratio | None = None
    acos: Ratio | None = None
    direct_acos: Ratio | None = None
    product_views: Count | None = None
    product_clicks: Count | None = None
    product_ctr: Ratio | None = None
    voucher_amount: Money | None = None
    voucher_sales: Money | None = None

    def key(self) -> tuple[Any, ...]:
        return (self.campaign_id or self.campaign_name, self.item_id, self.ordinal)


# -- affiliate, ad keyword and promotion-total period rows (reco loader wave) ------------


class _AffiliateMetrics(PeriodRowBase):
    """What the affiliate dashboard exports share: ``Est.Commission(₫)`` and ``ROI`` are the
    program's own estimate (a ratio that may exceed 1), not an invoice."""

    sales: Money | None = None
    units: Count | None = None
    orders: Count | None = None
    clicks: Count | None = None
    buyers: Count | None = None
    new_buyers: Count | None = None
    est_commission: Money | None = None
    roi: Ratio | None = None


class ShopeeAffiliateProductPeriodRow(_AffiliateMetrics):
    """``shopee.affiliate_product_period``: one product's affiliate results over the period
    (``affiliate_product_YYYYMM.csv``, ``ProductPerformance_<ts>.csv``)."""

    item_id: ItemId
    price: Money | None = None

    def key(self) -> tuple[Any, ...]:
        return (self.item_id,)


class ShopeeAffiliateOpenCampaignPeriodRow(PeriodRowBase):
    """``shopee.affiliate_open_campaign_period``: one product in the Open Campaign
    (``Open Campaign Analytics_<ts>.csv``): how many KOLs sold it, revenue, units, commission."""

    item_id: ItemId
    kols: Count | None = None
    sales: Money | None = None
    units: Count | None = None
    est_commission: Money | None = None

    def key(self) -> tuple[Any, ...]:
        return (self.item_id,)


class ShopeeAffiliatePartnerPeriodRow(_AffiliateMetrics):
    """``shopee.affiliate_partner_period``: one affiliate (KOL) over the period
    (``AMSAffiliatePerformance_<ts>.csv``). ``account`` is the creator's public handle."""

    affiliate_id: Annotated[str, StringConstraints(pattern=r"^[0-9]{1,32}$")]
    account: Annotated[str, StringConstraints(max_length=120)] | None = None

    def key(self) -> tuple[Any, ...]:
        return (self.affiliate_id,)


class ShopeeAffiliateCampaignTermsRow(PeriodRowBase):
    """``shopee.affiliate_campaign_terms``: a commission-rate row of ``target_campaign_<ts>.csv``
    (campaign x product), as it stood on the export day. A terms snapshot, not a result."""

    campaign_id: Annotated[str, StringConstraints(pattern=r"^[0-9]{1,32}$")]
    campaign_name: Annotated[str, StringConstraints(min_length=1, max_length=255)]
    item_id: ItemId
    commission_rate: Rate | None = None
    running: bool | None = None
    starts_on: date | None = None
    #: None = "No limit".
    ends_on: date | None = None
    #: The ``KOL cụ thể[N]`` count: how many specific KOLs the campaign targets.
    targeted_kols: Count | None = None
    ordinal: Annotated[int, Field(ge=0, le=999)] = 0

    def key(self) -> tuple[Any, ...]:
        return (self.campaign_id, self.item_id, self.ordinal)


class ShopeeAffiliateBillPeriodRow(PeriodRowBase):
    """``shopee.affiliate_bill_period``: one month's affiliate settlement
    (``ValidationBill<ts>.csv``)."""

    bill_code: Annotated[str, StringConstraints(min_length=1, max_length=64)]
    commission: Money | None = None
    tax: Money | None = None
    cost: Money | None = None
    total_deduction: Money | None = None
    wallet_offset: Money | None = None
    pending_amount: Money | None = None
    deduction_completed: bool | None = None

    def key(self) -> tuple[Any, ...]:
        return (self.bill_code,)


#: A short ads-service word (campaign type, match type, keyword state), as Seller Centre sends it.
_AdsWord = Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9_]{1,32}$")]


class ShopeeAdsKeywordPeriodRow(ShopeeAdsCampaignPeriodRow):
    """``shopee.ads_keyword_period``: ``ads_keyword_<range>.csv``, one campaign x product x
    keyword over the window. ``keyword`` is None for a campaign-level or automatic-placement
    row (the shop B report lists ``-`` as the type and an "automatic ad" label as the keyword)."""

    keyword: Annotated[str, StringConstraints(min_length=1, max_length=255)] | None = None
    keyword_type: Annotated[str, StringConstraints(max_length=64)] | None = None
    #: True when the report's keyword column said "automatic ad" instead of a phrase.
    auto_placement: bool | None = None
    #: batch 7 (Connector 0.3.39, D366): a DVHT Shop+ keyword read from Seller Centre
    #: (``shop/manual/list_keyword_with_recommended_price`` + ``report/get`` agg_type keyword).
    #: The campaign type as the ads list names it (``shop_manual``); the keyword's match type,
    #: bid and Shopee's suggested bid (VND, the ads service's x100 000 divided out) and state.
    #: A Shop+ keyword has no product: ``item_id`` stays None (shop level).
    ad_type: _AdsWord | None = None
    match_type: _AdsWord | None = None
    bid_price: Money | None = None
    recommended_price: Money | None = None
    keyword_state: _AdsWord | None = None

    def key(self) -> tuple[Any, ...]:
        # A Connector row names its campaign by id (one key across renames); a file row by name.
        campaign = self.campaign_id or self.campaign_name
        return (campaign, self.item_id, self.keyword, self.keyword_type, self.ordinal)


class ShopeeAdsKeywordDailyRow(RowBase):
    """``shopee.ads_keyword_daily`` (R0, D468): one finished GMT+7 day of one DVHT Shop+ keyword,
    named as ``/api/pas/v1/report/get/`` (``agg_type`` keyword) names it. Key: day x campaign x
    keyword x match type. ``ads_keyword_period`` (a window total) is unchanged."""

    campaign_id: ItemId
    keyword: Annotated[str, StringConstraints(min_length=1, max_length=255)]
    match_type: _AdsWord | None = None
    impression: Count | None = None
    click: Count | None = None
    cost: Money | None = None
    broad_gmv: Money | None = None
    broad_order: Count | None = None
    direct_gmv: Money | None = None
    direct_order: Count | None = None

    def key(self) -> tuple[Any, ...]:
        return (self.date, self.campaign_id, self.keyword, self.match_type)


class ShopeeAdsKeywordSettingRow(PeriodRowBase):
    """``shopee.ads_keyword_settings`` (R0, D468): a DVHT Shop+ keyword's settings as the capture
    day showed them (``list_keyword_with_recommended_price``): bid, match type, state. A snapshot,
    no metrics. Key: campaign x keyword x match type."""

    campaign_id: ItemId
    keyword: Annotated[str, StringConstraints(min_length=1, max_length=255)]
    match_type: _AdsWord | None = None
    bid_price: Money | None = None
    recommended_price: Money | None = None
    keyword_state: _AdsWord | None = None

    def key(self) -> tuple[Any, ...]:
        return (self.campaign_id, self.keyword, self.match_type)


class ShopeePromotionPeriodRow(PeriodRowBase):
    """``shopee.promotion_period``: a promotion type's total over the period
    (``In_Shop_Flash_Sale_Metrics`` › ``Tổng quan``). Not a sum of ``promotions`` rows."""

    promo_type: Annotated[str, StringConstraints(max_length=64)]
    sales: Money | None = None
    orders: Count | None = None
    buyers: Count | None = None
    sales_per_buyer: Money | None = None

    @field_validator("promo_type")
    @classmethod
    def _known_promo_type(cls, value: str) -> str:
        if value not in SHOPEE_PROMO_TYPES:
            raise ValueError("unknown promo_type")
        return value

    def key(self) -> tuple[Any, ...]:
        return (self.promo_type,)


# -- connector readers (reco connector wave, ADR-120 d.14) -------------------------------

#: A platform enum that Seller Centre sends as a number or as a short label.
Tag = Annotated[str, StringConstraints(max_length=64)] | int
_Digits = Annotated[str, StringConstraints(pattern=r"^[0-9]{1,32}$")]
_MaybeDigits = Annotated[str, StringConstraints(pattern=r"^[0-9]{0,32}$")]
Percent = Annotated[Decimal, Field(ge=0, le=100, allow_inf_nan=False)]


class ShopeeItemCatalogRow(PeriodRowBase):
    """``shopee.item_catalog``: one item or variation as the Seller Centre product list
    names it (``variation_id`` empty = the item). Lands in ``platform_items`` only: names,
    SKU and status of the newest post; the prices and stock are ``item_snapshot``'s."""

    item_id: ItemId
    variation_id: _MaybeDigits = ""
    item_name: Annotated[str, StringConstraints(max_length=500)] | None = None
    variation_name: Annotated[str, StringConstraints(max_length=255)] | None = None
    seller_sku: Annotated[str, StringConstraints(max_length=100)] | None = None
    status: Annotated[str, StringConstraints(max_length=64)] | None = None
    #: batch-1118g contract D: what the product edit page holds now (first line of the
    #: description) / what the open-campaign page shows (commission %). Optional, item level.
    description_first_line: Annotated[str, StringConstraints(max_length=600)] | None = None
    commission_pct: Percent | None = None

    def key(self) -> tuple[Any, ...]:
        return (self.item_id, self.variation_id)


class ShopeeAdsCampaignDailyRow(RowBase):
    """``shopee.ads_campaign_daily`` (the name ADR-117 §3 reserved): one finished GMT+7 day of
    one ad campaign, from ``/api/pas/v1/homepage/query/`` called for that single day.

    Platform names are kept (``impression``, ``broad_gmv``, ``atc`` ...). ``broad_*`` is the
    attribution to every product of the shop, ``direct_*`` to the clicked product only; the
    order type of the post says whether Shopee counted placed or paid orders
    (``use_paid_gmv``). ``campaign_id`` None = the shop-level ROAS-target row that
    ``/api/pas/v1/report/get_time_graph/`` gives for the day (``roi_target``)."""

    campaign_id: _Digits | None = None
    campaign_name: Annotated[str, StringConstraints(min_length=1, max_length=255)] | None = None
    ad_type: Tag | None = None
    ad_subtype: Tag | None = None
    state: Tag | None = None
    daily_budget: Money | None = None
    total_budget: Money | None = None
    #: The campaign's own ROAS target setting (custom-ROAS campaigns).
    roi_two_target: Ratio | None = None
    impression: Count | None = None
    click: Count | None = None
    ctr: Ratio | None = None
    cost: Money | None = None
    cpc: Money | None = None
    cpm: Money | None = None
    broad_gmv: Money | None = None
    broad_order: Count | None = None
    broad_roi: Ratio | None = None
    broad_cir: Ratio | None = None
    direct_gmv: Money | None = None
    direct_order: Count | None = None
    direct_roi: Ratio | None = None
    direct_cir: Ratio | None = None
    product_impression: Count | None = None
    product_click: Count | None = None
    product_ctr: Ratio | None = None
    avg_rank: Ratio | None = None
    sov: Ratio | None = None
    reach: Count | None = None
    page_views: Count | None = None
    unique_visitors: Count | None = None
    checkout: Count | None = None
    atc: Count | None = None
    voucher_amount: Money | None = None
    voucher_sales: Money | None = None
    #: Shop-level row only: the ROAS target in force that day, and whether it is Shopee's
    #: cold-start default.
    roi_target: Ratio | None = None
    roi_target_cold_start: bool | None = None

    def key(self) -> tuple[Any, ...]:
        return (self.date, self.campaign_id)


class ShopeeAdsHourlyRow(RowBase):
    """``shopee.ads_hourly`` (ETL-G2 gap 15, owner Q198 A, Connector 0.3.46): one GMT+7 hour of
    one finished ads day, the whole shop. The Connector sums the quarter-hour buckets of
    ``/api/pas/v1/report/get_time_graph/`` (``report_by_time``, the call it already makes per ads
    day) into the hour. Platform names as in :class:`ShopeeAdsCampaignDailyRow`; a figure the
    graph did not give stays None."""

    hour: Annotated[int, Field(ge=0, le=23)]
    impression: Count | None = None
    click: Count | None = None
    cost: Money | None = None
    broad_gmv: Money | None = None
    broad_order: Count | None = None
    direct_gmv: Money | None = None
    direct_order: Count | None = None
    product_impression: Count | None = None
    product_click: Count | None = None
    checkout: Count | None = None
    atc: Count | None = None
    voucher_amount: Money | None = None
    voucher_sales: Money | None = None

    def key(self) -> tuple[Any, ...]:
        return (self.date, self.hour)


_PasWord = Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9_]{1,32}$")]


class ShopeeAdsCampaignSettingRow(PeriodRowBase):
    """``shopee.ads_campaign_settings``: one ad campaign's settings as the Quảng cáo list showed
    them on the capture day (Connector 0.3.7, ``/api/pas/v1/homepage/query/`` ``entry_list``). A
    settings snapshot, not a result: the builder's "Chiến dịch đang chạy" reads it. Money in VND
    (the ads service's x100 000 already divided out), ROAS targets as plain ratios."""

    campaign_id: _Digits
    campaign_name: Annotated[str, StringConstraints(min_length=1, max_length=255)] | None = None
    #: product_manual / product_gms / product_mpd / shop_manual ...
    campaign_type: Tag | None = None
    #: ongoing / scheduled / paused / ended / closed / deleted ...
    state: Tag | None = None
    starts_at: datetime | None = None
    #: None = no end date.
    ends_at: datetime | None = None
    daily_budget: Money | None = None
    total_budget: Money | None = None
    roi_two_target: Ratio | None = None
    item_id: ItemId | None = None
    #: all / search_product ...
    product_placement: Tag | None = None
    #: roi_two (custom ROAS) / manual ...
    bidding_strategy: Tag | None = None
    #: The list's ``enhanced_bid_price`` as sent (unit not verified yet).
    enhanced_bid_price: Count | None = None
    #: What Shopee lets the seller change now: status / budget / time / roi_two_target.
    editable: list[_PasWord] = Field(default_factory=list, max_length=10)
    is_group: bool | None = None

    def key(self) -> tuple[Any, ...]:
        return (self.campaign_id,)


class ShopeeAdsCampaignDetailRow(PeriodRowBase):
    """``shopee.ads_campaign_detail``: an ongoing / scheduled campaign's edit page on the capture
    day (Connector 0.3.7: ``product/get``, ``setup_helper/get_recommended_roi_two_target``,
    ``setup_helper/get_budget_data_for_edit``, ``setup_helper/get_campaign_expense_statistics``).
    The limits Shopee applies to an edit, so the builder proposes only what can be saved."""

    campaign_id: _Digits
    product_selection: Tag | None = None
    display_location: Tag | None = None
    rapid_boost: bool | None = None
    item_ids: list[ItemId] = Field(default_factory=list, max_length=100)
    item_count: Count | None = None
    out_of_stock_count: Count | None = None
    price_low: Money | None = None
    price_high: Money | None = None
    #: Shopee's own ROAS estimate for the campaign (``roi_two.estimate``).
    roas_estimate_low: Ratio | None = None
    roas_estimate_high: Ratio | None = None
    #: The suggested targets (exact / lower / upper) with their competitiveness percentiles.
    roas_recommended: Ratio | None = None
    roas_exact: Ratio | None = None
    roas_exact_percentile: Ratio | None = None
    roas_low: Ratio | None = None
    roas_low_percentile: Ratio | None = None
    roas_high: Ratio | None = None
    roas_high_percentile: Ratio | None = None
    #: The hard bounds a custom ROAS target must stay within.
    roas_min: Ratio | None = None
    roas_max: Ratio | None = None
    gmv_order_uplift: Ratio | None = None
    roas_daily_edits: Count | None = None
    budget_min: Money | None = None
    budget_max: Money | None = None
    budget_recommended: Money | None = None
    budget_low_threshold: Money | None = None
    budget_multiple: Money | None = None
    budget_allow_decrease: bool | None = None
    budget_previous_expense: Money | None = None
    total_expense: Money | None = None
    today_expense: Money | None = None
    max_7d_expense: Money | None = None
    avg_7d_expense: Money | None = None

    def key(self) -> tuple[Any, ...]:
        return (self.campaign_id,)


class ShopeeVoucherSettingRow(PeriodRowBase):
    """``shopee.voucher_settings``: one shop voucher's settings and live usage on the day
    the connector read ``/api/marketing/v3/voucher/list/`` (the post's one-day period).
    Results (sales, orders) stay in the ``voucher_*.xlsx`` export. Lands in
    ``platform_promotions`` as ``promo_type = voucher``; ``voucher_code`` is kept in the raw
    copy only (a string in ``extra`` is dropped, D16)."""

    voucher_id: _Digits
    program_name: Annotated[str, StringConstraints(min_length=1, max_length=255)]
    voucher_code: Annotated[str, StringConstraints(max_length=64)] | None = None
    starts_at: datetime
    ends_at: datetime | None = None
    status: Annotated[str, StringConstraints(max_length=64)] | None = None
    #: VND off (a fixed-amount voucher).
    discount_amount: Money | None = None
    #: Percent off, 0..100 (a percentage voucher).
    discount_percent: Percent | None = None
    max_value: Money | None = None
    #: Minimum basket spend.
    min_spend: Money | None = None
    usage_limit: Count | None = None
    current_usage: Count | None = None
    distributed_count: Count | None = None
    usage_limit_per_user: Count | None = None
    use_type: int | None = None
    reward_type: int | None = None
    purpose: int | None = None
    is_seller_absorbed: bool | None = None
    #: How many items the voucher is limited to (0 = no item list: the whole shop).
    item_count: Count | None = None
    item_scope: Annotated[str, StringConstraints(max_length=16)] | None = None

    def key(self) -> tuple[Any, ...]:
        return (self.voucher_id,)


class ShopeeComboTier(BaseModel):
    """One tier of a combo: buy ``qty`` (2..9999), get ``value`` (a percent, or VND off / the
    special price, per the row's ``discount_type``)."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    qty: Annotated[int, Field(ge=1, le=9999)]
    value: Money


class ShopeeComboSettingRow(PeriodRowBase):
    """``shopee.combo_settings`` (Connector 0.3.35, batch-1124-a C4): one Combo Khuyến Mãi of the
    shop on the day the connector read the discount list's Combo tab
    (``POST /api/marketing/v3/public/discount/list/``, ``discount_type`` 3) and, for an upcoming
    or running combo, its detail (``GET /api/marketing/v3/bundle_deal/``). Lands in
    ``platform_promotions`` as ``promo_type = bundle`` with ``extra`` ``{combo_id, tiers,
    discount_type, product_count, usage_limit}``: what the combo read-back compares."""

    combo_id: _Digits
    program_name: Annotated[str, StringConstraints(min_length=1, max_length=255)]
    starts_at: datetime
    ends_at: datetime | None = None
    #: The list's ``time_status`` (2 running, 3 ended; 1 assumed upcoming), as text.
    status: Annotated[str, StringConstraints(max_length=64)] | None = None
    #: The kind of every tier: percent off, VND off, or a special price (fill_queue's codes).
    discount_type: Literal["pct", "amount", "special_price"] | None = None
    tiers: Annotated[list[ShopeeComboTier], Field(max_length=10)] | None = None
    product_count: Count | None = None
    #: "Giới hạn đặt hàng": orders per buyer.
    usage_limit: Count | None = None

    @model_validator(mode="after")
    def _percent_tiers(self) -> ShopeeComboSettingRow:
        if self.discount_type == "pct" and any(t.value > 100 for t in self.tiers or []):
            raise ValueError("a percent tier is above 100")
        if (self.tiers is None) != (self.discount_type is None):
            raise ValueError("tiers and discount_type come together")
        return self

    def key(self) -> tuple[Any, ...]:
        return (self.combo_id,)


#: ``item_traffic_sources`` (the Connector's per-product ``traffic/details`` read): the level-1
#: stream and the level-2 source of one row. ``total`` is the L1 total (``segment = 'all'``).
#: A level-2 label may come with or without Seller Centre's ``psd_label_`` prefix.
ITEM_TRAFFIC_L1: tuple[str, ...] = ("product_card", "live", "video", "affiliate")
ITEM_TRAFFIC_L2: dict[str, str] = {
    "total": "all",
    "search": "search",
    "recommendation": "recommend",
    "my_purchase": "my_orders",
    "shopping_cart": "cart",
    "shop": "shop_page",
    "promotion": "promo",
    "others": "other",
}


class ShopeeItemTrafficSourceRow(RowBase):
    """``shopee.item_traffic_sources``: one finished day x one item x L1 stream x L2 source, from
    ``/api/mydata/v1/product/traffic/details/`` (one call per item and day, confirmed orders).
    Numbers only: the ratios and ``pct_diff`` of the response are dropped by the sender. An L2
    row is a breakdown of its L1 ``total`` row and is never added to it."""

    item_id: ItemId
    l1: Literal["product_card", "live", "video", "affiliate"]
    l2: str
    sales: Money | None = None
    orders: Count | None = None
    units: Count | None = None
    buyers: Count | None = None
    product_impressions: Count | None = None
    unique_product_impressions: Count | None = None
    product_clicks: Count | None = None
    unique_product_clicks: Count | None = None

    @field_validator("l2")
    @classmethod
    def _known_l2(cls, value: str) -> str:
        name = value.removeprefix("psd_label_")
        if name not in ITEM_TRAFFIC_L2:
            raise ValueError("unknown l2 source")
        return name

    def key(self) -> tuple[Any, ...]:
        return (self.date, self.item_id, self.l1, self.l2)


class Period(BaseModel):
    model_config = ConfigDict(extra="forbid")

    start: date
    end: date
    #: ``day``: each row is one day inside the period; ``period``: each row totals it.
    granularity: Literal["day", "period"]

    @model_validator(mode="after")
    def _ordered(self) -> Period:
        if self.end < self.start:
            raise ValueError("period.end is before period.start")
        # The hard ceiling; a dataset's own, shorter limit is checked in ``validate_rows``.
        if (self.end - self.start).days + 1 > MAX_ADS_PERIOD_DAYS:
            raise ValueError(f"period is longer than {MAX_ADS_PERIOD_DAYS} days")
        return self


class IngestBody(BaseModel):
    """``POST /v1/ingest/{platform}/{dataset}``. ``rows`` are checked per dataset."""

    model_config = ConfigDict(extra="forbid")

    source: Literal["extension", "file", "api", "vendor"]
    source_version: Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9._+\-]{1,64}$")]
    captured_at: AwareDatetime
    period: Period
    order_type: Literal["placed", "paid", "confirmed"] | None = None
    #: The platform's own shop id as the source saw it (Seller Centre shop id).
    platform_shop_id: Annotated[str, StringConstraints(pattern=r"^[0-9]{1,32}$")] | None = None
    rows: list[dict[str, Any]] = Field(max_length=MAX_ROWS)
    #: batch-1201-c (C14): False when the sender read only part of the period (a budget stop, a
    #: product it could not ask for). Optional: absent (every Connector before 0.3.38) = complete.
    complete: bool | None = None

    @property
    def is_complete(self) -> bool:
        return self.complete is not False


class DriftReport(BaseModel):
    """``POST /v1/ingest/status``: the extension saw unexpected / missing fields."""

    model_config = ConfigDict(extra="forbid")

    platform: Literal["shopee", "tiktok"]
    dataset: Annotated[str, StringConstraints(pattern=r"^[a-z_]{1,48}$")]
    state: Literal["drift", "ok"]
    source_version: Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9._+\-]{1,64}$")]
    endpoint: Annotated[str, StringConstraints(max_length=200)] | None = None
    unexpected: list[Annotated[str, StringConstraints(max_length=120)]] = Field(
        default_factory=list, max_length=100
    )
    missing: list[Annotated[str, StringConstraints(max_length=120)]] = Field(
        default_factory=list, max_length=100
    )
    observed_at: datetime | None = None
    #: Soft drifts seen since the last report (batch 6, T6-G): parts of an answer with an
    #: unknown shape whose fields were left out while the rest posted. Optional so a Connector
    #: that does not count passes; absent = not counted (unknown), never 0. A backend before
    #: migration 146 refuses the field (``extra="forbid"``): the Connector sends it only to a
    #: backend version that accepts it.
    soft_drift: int | None = Field(default=None, ge=0, le=100_000, strict=True)


class ConnectorEvent(BaseModel):
    """``POST /v1/ingest/connector-events``: a stop that halted every reader of the shop's
    Connector (a CAPTCHA, a login wall, HTTP 429 / 403 or "too many requests" wording).

    Metadata only -- which reader, which page (a path), what happened and when. No body, no
    order, no buyer. Ops reads it from the audit log (``system_connector_stop``)."""

    model_config = ConfigDict(extra="forbid")

    platform: Literal["shopee", "tiktok"]
    reader: Annotated[str, StringConstraints(pattern=r"^[a-z_]{1,48}$")]
    page: Annotated[str, StringConstraints(max_length=120)] = ""
    #: ``password_recheck`` (0.3.25) and ``no_permission`` (0.3.26) block one page, not the run.
    status: Literal["captcha", "login", "rate_limit", "password_recheck", "no_permission"]
    code: Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9_.:\-]{1,40}$")] | None = None
    occurred_at: datetime | None = None
    source_version: Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9._+\-]{1,64}$")]


class PairRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    code: Annotated[str, StringConstraints(min_length=6, max_length=32)]
    platform: Literal["shopee", "tiktok"] = "shopee"
    platform_shop_id: Annotated[str, StringConstraints(pattern=r"^[0-9]{1,32}$")] | None = None
    client_label: Annotated[str, StringConstraints(max_length=120)] | None = None
    #: The Connector's random per-install id (R7): a re-pair from the same install supersedes.
    install_id: Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9_\-]{8,64}$")] | None = None


# -- order lines, ad change log, item snapshots, shop health (P90 step 2, migration 113) --

Text64 = Annotated[str, StringConstraints(max_length=64)]
Text120 = Annotated[str, StringConstraints(max_length=120)]


#: The canonical order-line statuses (migration 134, T5 §3): the writer stores one of these; any
#: other value a sender posts is stored as NULL, read as unknown (``writers.canonical_status``,
#: logged; migration 143).
#: The same tuple as ``models.shopee_profit.ORDER_LINE_STATUSES`` (a unit test keeps them equal).
ORDER_STATUSES: tuple[str, ...] = (
    "pending",
    "confirmed",
    "in_transit",
    "delivered",
    "cancelled",
    "refunded_accepted",
    "refunded_not_received",
    "returned",
    "on_hold",
)
PROMO_KIND_NAMES = Literal["none", "voucher", "discount", "flash_sale", "bundle", "add_on"]


class ShopeeOrderLineRow(PeriodRowBase):
    """``order_lines``: one line of an order export (Đơn hàng › Xuất), PII-stripped before it
    reaches here. There is no field for a buyer, a recipient, an address, a contact number,
    a tracking id, a comment or a note, and the raw order id never arrives: ``order_ref`` is a
    keyed hash.

    Money is VND. ``status`` is an :data:`ORDER_STATUSES` value (another value is stored as
    NULL, read as unknown; the wire keeps ``shopee_subsidy``, stored as
    ``order_lines.platform_subsidy``). Naive times are Vietnam local. Order-level amounts
    (shop voucher, Shopee voucher, combo, buyer shipping, bank promotion, actual fees) are
    already SPLIT across the order's lines by line value (``Σ`` of the lines is the order's
    amount); fees are None when the export left them unfilled (never 0). The item is known
    by SKU (the export has no numeric item id); ``item_id`` is filled by the gateway from
    ``platform_items.seller_sku`` when the catalogue knows the SKU."""

    order_ref: Annotated[str, StringConstraints(pattern=r"^[0-9a-f]{32}$")]
    #: Place of the line in its order after a canonical sort (stable across downloads).
    line_no: Annotated[int, Field(ge=0, le=999)] = 0
    ordered_at: datetime
    status: Text64
    sku: Text120 | None = None
    variation_sku: Text120 | None = None
    #: "Tên phân loại hàng": the variation's NAME (a product attribute, not buyer data).
    variation_name: Text120 | None = None
    qty: Count
    returned_qty: Count = Decimal(0)
    original_price: Money
    deal_price: Money
    #: Seller-funded promotion on the line (original - deal) x qty, and Shopee-funded.
    seller_subsidy: Money = Decimal(0)
    shopee_subsidy: Money = Decimal(0)
    shop_voucher_share: Money = Decimal(0)
    #: Shopee-funded voucher and Shopee combo discount (not a seller cost).
    platform_voucher_share: Money = Decimal(0)
    #: The shop's own combo (Combo khuyến mãi / Mua kèm) discount.
    bundle_discount: Money = Decimal(0)
    promo_kind: PROMO_KIND_NAMES = "none"
    buyer_shipping_fee: Money | None = None
    bank_promo: Money | None = None
    fee_fixed: Money | None = None
    fee_service: Money | None = None
    fee_payment: Money | None = None
    completed_at: datetime | None = None
    paid_at: datetime | None = None

    def key(self) -> tuple[Any, ...]:
        return (self.order_ref, self.line_no)


#: statuses a post may set on a line, then the two that move nothing but are counted:
#: ``keeps_own`` (request withdrawn / rejected: no refund, the order keeps its own status) and
#: ``unresolved`` (the capture cannot decide; explicit, never in_transit, never dropped silently)
ORDER_RETURN_STATUSES = (
    "cancelled",
    "returned",
    "refunded_accepted",
    "refunded_not_received",
    "keeps_own",
    "unresolved",
)


class ShopeeOrderReturnRow(PeriodRowBase):
    """``order_returns``: one order of the Connector's returns list (Trả hàng / Hoàn tiền / Hủy),
    reduced in the page to the order number, a mapped status and the refund amount. It only
    moves the STATUS of lines that already exist (never creates one). There is no field for a
    buyer, a product name or a free-text reason; ``order_ref`` is the shop's keyed hash.
    ``refund_amount`` is what the list states; absent stays absent, never 0 (it is not stored on
    the lines: the refund cost is the settlement's)."""

    order_ref: Annotated[str, StringConstraints(pattern=r"^[0-9a-f]{32}$")]
    status: Literal[
        "cancelled",
        "returned",
        "refunded_accepted",
        "refunded_not_received",
        "keeps_own",
        "unresolved",
    ]
    refund_amount: Money | None = None
    return_id: Annotated[str, StringConstraints(pattern=r"^[0-9A-Za-z_-]{1,64}$")] | None = None
    #: the (entity_type | solution | status key) combination the status came from, for the counted
    #: log line of ``keeps_own`` / ``unresolved`` rows (a code, never free text)
    combo: (
        Annotated[
            str, StringConstraints(pattern=r"^[0-9x]{1,2}\|[a-z0-9 ]{0,40}\|[a-z0-9_]{0,40}$")
        ]
        | None
    ) = None

    def key(self) -> tuple[Any, ...]:
        return (self.order_ref,)


class ShopeeOrderIncomeRow(PeriodRowBase):
    """``order_income``: what Shopee actually charged and paid for one order (the income export,
    Tài chính › Doanh thu), PII-stripped by the sender. The order id never arrives: ``order_ref``
    is the same keyed hash as on ``order_lines``, so the two join.

    Every cost is a POSITIVE amount the seller bore (a reversal is negative); ``payout`` is signed.
    ``fee_service`` (Phí Dịch Vụ) INCLUDES ``fee_infra`` and ``fee_voucher_xtra``; the three are
    never added together. ``net_shipping_cost`` is the shipping actually charged minus Shopee's
    subsidy, the buyer's share and PiShip's refund. ``transaction_fee_rate`` is a fraction.
    A field the source did not state is absent (None), never 0."""

    order_ref: Annotated[str, StringConstraints(pattern=r"^[0-9a-f]{32}$")]
    ordered_on: date | None = None
    paid_on: date | None = None
    payout: SignedCount | None = None
    product_price: SignedCount | None = None
    refund_amount: SignedCount | None = None
    fee_fixed: SignedCount | None = None
    fee_service: SignedCount | None = None
    fee_infra: SignedCount | None = None
    fee_voucher_xtra: SignedCount | None = None
    fee_payment: SignedCount | None = None
    fee_piship: SignedCount | None = None
    fee_nttd: SignedCount | None = None
    affiliate_commission: SignedCount | None = None
    ship_actual_cost: SignedCount | None = None
    ship_shopee_subsidy: SignedCount | None = None
    ship_buyer_paid: SignedCount | None = None
    ship_piship_refund: SignedCount | None = None
    ship_seller_support: SignedCount | None = None
    net_shipping_cost: SignedCount | None = None
    return_ship_refund: SignedCount | None = None
    return_ship_failed: SignedCount | None = None
    lost_compensation: SignedCount | None = None
    vat_withheld: SignedCount | None = None
    pit_withheld: SignedCount | None = None
    seller_voucher_borne: SignedCount | None = None
    seller_coin_borne: SignedCount | None = None
    trade_in_bonus_seller: SignedCount | None = None
    transaction_fee_rate: Rate | None = None
    #: batch-1124-a S1 (order page "Thanh toán của Người Mua", P-S3 capture 24/11): what the buyer
    #: saved with the shop's voucher and with a Shopee voucher. NOT the seller's cost (that is
    #: ``seller_voucher_borne``) and not stored on ``order_settlements``: the gateway splits them
    #: onto the order's ``order_lines`` (``shop_voucher_share`` / ``platform_voucher_share``).
    order_shop_voucher: Money | None = None
    order_platform_voucher: Money | None = None
    #: Owner decision #49: the voucher code of the income export ("Mã voucher"), code-shaped
    #: only; filled onto the order's lines where ``order_lines.voucher_code`` is still NULL.
    voucher_code: Annotated[str, StringConstraints(pattern=r"^[A-Z0-9]{1,64}$")] | None = None

    def key(self) -> tuple[Any, ...]:
        return (self.order_ref,)


class ShopeeAffiliateShopPeriodRow(_AffiliateMetrics):
    """``shopee.affiliate_shop_period``: the shop's affiliate programme results over the period
    (Connector 0.3.6, "Dữ liệu phân tích chính" ``dashboard/seller_daily``: one post per day, plus
    the page's period with the direct / indirect split). ``est_commission`` is the programme's
    gross commission estimate, ``actual_commission`` what was actually charged."""

    actual_commission: Money | None = None
    direct_orders: Count | None = None
    indirect_orders: Count | None = None
    direct_sales: Money | None = None
    indirect_sales: Money | None = None


class ShopeeAffiliateShopCampaignRow(PeriodRowBase):
    """``shopee.affiliate_shop_campaigns``: one of the shop's own affiliate campaigns as it stood
    on the capture day (Connector 0.3.6, "Chiến dịch mở rộng" ``GetShopCampaign``): rate, run
    dates, budget. A terms snapshot, not a result."""

    campaign_id: Annotated[str, StringConstraints(pattern=r"^[0-9]{1,32}$")]
    campaign_name: Annotated[str, StringConstraints(min_length=1, max_length=255)]
    commission_rate: Rate | None = None
    status: Text64 | None = None
    starts_on: date | None = None
    #: None = no end.
    ends_on: date | None = None
    budget: Money | None = None

    def key(self) -> tuple[Any, ...]:
        return (self.campaign_id,)


class ShopeeAffiliateCommissionPeriodRow(PeriodRowBase):
    """``shopee.affiliate_commission_period``: one commission campaign x product over the period
    (Connector 0.3.6, "Phân tích chiến dịch" ``QueryCommissionList``)."""

    campaign_id: Annotated[str, StringConstraints(pattern=r"^[0-9]{1,32}$")]
    item_id: ItemId | None = None
    kols: Count | None = None
    units: Count | None = None
    sales: Money | None = None
    est_commission: Money | None = None

    def key(self) -> tuple[Any, ...]:
        return (self.campaign_id, self.item_id)


class ShopeeAffiliateContentPeriodRow(PeriodRowBase):
    """``shopee.affiliate_content_period``: the shop's affiliate content over the period
    (Connector 0.3.6, "Phân tích Nội dung" ``QuerySellerContentSummaryQuery``)."""

    sales: Money | None = None
    units: Count | None = None
    orders: Count | None = None
    contents: Count | None = None
    views: Count | None = None
    likes: Count | None = None
    comments: Count | None = None
    #: GMV per thousand views, as the page shows it.
    gpm: Money | None = None


class ShopeeAffiliateOrderLineRow(PeriodRowBase):
    """``affiliate_order_lines``: one affiliate-attributed order line. It marks the matching
    ``order_lines`` row (``affiliate`` true, ``commission`` from ``cost``) and never creates one:
    the order export owns the line. Stored in ``affiliate_lines`` (``model_id`` ->
    ``variation_id``, ``order_status`` -> ``status``); naive times are Vietnam local."""

    #: Keyed hash of the order id (HMAC-SHA256, 32 hex): the same function the browser-side
    #: order strip uses, so the two lanes agree on an order.
    order_ref: Annotated[str, StringConstraints(pattern=r"^[0-9a-f]{32}$")]
    #: Place among lines sharing order, item and model in one export.
    line_no: Annotated[int, Field(ge=0, le=999)] = 0
    affiliate: bool = True
    item_id: ItemId
    model_id: Annotated[str, StringConstraints(pattern=r"^[0-9]{0,32}$")] = ""
    price: Money | None = None
    qty: Count | None = None
    order_value: Money | None = None
    refund_amount: Money | None = None
    order_status: Text64 | None = None
    #: False when the platform's fraud check did not say "valid".
    valid: bool | None = None
    ordered_at: datetime
    completed_at: datetime | None = None
    conversion_at: datetime | None = None
    campaign_type: Text64 | None = None
    campaign_partner: Text120 | None = None
    commission_code: Text64 | None = None
    #: The creator's public account handle (not a buyer); the display name is not read.
    affiliate_account: Text120 | None = None
    mcn: Text120 | None = None
    order_kind: Text64 | None = None
    channel: Text64 | None = None
    xtra_product_commission: Money | None = None
    xtra_product_commission_kols: Money | None = None
    xtra_product_commission_kols_rate: Rate | None = None
    xtra_product_commission_mcn: Money | None = None
    xtra_product_commission_mcn_rate: Rate | None = None
    xtra_order_commission: Money | None = None
    xtra_order_commission_kols: Money | None = None
    xtra_order_commission_mcn: Money | None = None
    cost: Money | None = None
    deduction_status: Text64 | None = None
    deduction_method: Text64 | None = None
    deducted_at: datetime | None = None

    def key(self) -> tuple[Any, ...]:
        return (self.order_ref, self.item_id, self.model_id, self.line_no)


class ShopeeAdsChangeLogRow(PeriodRowBase):
    """``ads_change_log``: one line of an ad campaign's change history (``ops_log_*.csv``).
    Times are Seller Centre's wall clock (GMT+7)."""

    campaign_id: Annotated[str, StringConstraints(pattern=r"^[0-9]{1,32}$")]
    item_id: ItemId | None = None
    occurred_at: datetime
    #: ``system`` = Shopee's own optimiser; ``user`` = a person or sub-account of the shop.
    actor_kind: Annotated[str, StringConstraints(pattern=r"^(system|user)$")]
    actor: Text120 | None = None
    surface: Text64 | None = None
    event_type: Annotated[str, StringConstraints(min_length=1, max_length=120)]
    detail: Annotated[str, StringConstraints(max_length=500)] | None = None
    #: Parsed from "Ngân sách hàng ngày: ₫a -> ₫b".
    budget_from: Money | None = None
    budget_to: Money | None = None
    #: Parsed from "Thay đổi số lượng sản phẩm …: a -> b".
    products_from: Count | None = None
    products_to: Count | None = None
    ordinal: Annotated[int, Field(ge=0, le=999)] = 0

    def key(self) -> tuple[Any, ...]:
        return (self.campaign_id, self.occurred_at, self.event_type, self.ordinal)


class ShopeeItemSnapshotRow(PeriodRowBase):
    """``item_snapshot``: one item (``model_id`` empty) or one of its models on the day the
    Connector read the Seller Centre product list. Item rows carry the item's price range,
    stock totals, counts and tags; model rows carry the model's own price and stock.
    Money in VND; ``discount_percent`` 0..100; times are timezone-aware."""

    item_id: ItemId
    model_id: Annotated[str, StringConstraints(pattern=r"^[0-9]{0,32}$")] = ""
    #: Cover image (item row) or the model's image: Seller Centre's image id / URL.
    image: Annotated[str, StringConstraints(max_length=300)] | None = None
    #: D666 (SAPI-R1-unhoused): the item's gallery as the Shopee API reads it, in gallery order:
    #: the URLs and Shopee's own image id of each (the id is the snapshot's image hash; no image
    #: is fetched). Item row only; ``None`` = not sent (the Connector sends the cover only).
    image_urls: (
        Annotated[
            list[Annotated[str, StringConstraints(pattern=r"^https://\S{1,292}$")]],
            Field(max_length=GALLERY_MAX),
        ]
        | None
    ) = None
    image_ids: (
        Annotated[
            list[Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9_.-]{1,128}$")]],
            Field(max_length=GALLERY_MAX),
        ]
        | None
    ) = None
    create_time: datetime | None = None
    modify_time: datetime | None = None
    price_min: Money | None = None
    price_max: Money | None = None
    selling_price_min: Money | None = None
    selling_price_max: Money | None = None
    origin_price: Money | None = None
    promotion_price: Money | None = None
    has_discount: bool | None = None
    discount_percent: Percent | None = None
    max_discount: Money | None = None
    total_available_stock: Count | None = None
    total_seller_stock: Count | None = None
    total_shopee_stock: Count | None = None
    sellable_stock: Count | None = None
    in_transit_stock: Count | None = None
    low_stock_status: Tag | None = None
    view_count: Count | None = None
    liked_count: Count | None = None
    sold_count: Count | None = None
    promo_has_discount: bool | None = None
    promo_has_bundle_deal: bool | None = None
    promo_has_add_on_deal: bool | None = None
    promo_has_ams_commission: bool | None = None
    promo_wholesale: bool | None = None
    unlisted: bool | None = None
    #: Active campaigns the item is in (``get_campaign_info_by_item_list``), when read.
    campaign_count: Count | None = None
    #: batch-1204 T1-5: the model's ongoing campaign(s) (``promotion_detail.ongoing_campaigns``).
    #: With 2 or more the lowest ``promotion_price`` is kept (window and type are that campaign's)
    #: and ``promo_campaign_count`` says how many there were. The type's meaning is unmapped.
    promo_campaign_type: Count | None = None
    promo_start: datetime | None = None
    promo_end: datetime | None = None
    promo_campaign_price: Money | None = None
    promo_campaign_count: Count | None = None
    tier_index: Annotated[str, StringConstraints(max_length=32)] | None = None
    is_default: bool | None = None
    #: batch-1204 T3-4: the item's category ids, root to leaf (digit strings, no names), from the
    #: product-list call the Connector already makes. Item row only; an old Connector omits it
    #: (``None`` = no change, never "changed to empty"). Ids stay internal (decision #316).
    category_path: Annotated[list[ItemId], Field(max_length=8)] | None = None

    def key(self) -> tuple[Any, ...]:
        return (self.item_id, self.model_id)


class ShopeeShopHealthDailyRow(RowBase):
    """``shop_health_daily``: one Seller Centre account-health metric on one day
    (``/api/accounthealth/v1/sc/shops/metric_list`` + ``metric/configs``); ``metric_id`` None
    is the day's overview row (failed-metric count, penalty points, rating)."""

    metric_id: Annotated[str, StringConstraints(pattern=r"^[0-9]{1,32}$")] | None = None
    #: The metric's title from ``metric/configs``.
    label: Annotated[str, StringConstraints(max_length=255)] | None = None
    display_value: Annotated[str, StringConstraints(max_length=64)] | None = None
    value: SignedCount | None = None
    target_display: Annotated[str, StringConstraints(max_length=64)] | None = None
    target: SignedCount | None = None
    compare_result: Tag | None = None
    #: Derived from ``compare_result`` when it says so unambiguously; None otherwise.
    passed: bool | None = None
    metric_tag: Tag | None = None
    failed_metric_count: Count | None = None
    penalty_point: Count | None = None
    performance_rating: Tag | None = None

    def key(self) -> tuple[Any, ...]:
        return (self.date, self.metric_id)


class ShopeeMarketSearchRow(PeriodRowBase):
    """``market_search`` (P92 B-10): one card of page 1 of a PUBLIC Shopee search for one of the
    shop's keywords, read by the Connector in a background tab without a login. Public listing
    data only -- there is no field for a buyer, a review or a reviewer. The keyword must be one of
    the shop's own keyword seeds (the gateway refuses others). Money is VND; ``pos`` is the
    card's true position on the page (ads included, ``is_ad`` true). The listing text is
    ``title`` / ``shop_title`` (never a key containing ``name``: the privacy test).

    ETL-I2 category half (Connector 0.3.57+, migration 173): a card of a Shopee category page
    carries ``capture_kind: "category"`` and ``category_id`` (the leaf ``catid``) and no keyword;
    the gateway checks the category against the shop's own leaf categories. A row without
    ``capture_kind`` is a keyword card, exactly as before."""

    #: Required on a keyword card, absent on a category card (``_kind_shape``).
    keyword: Annotated[str, StringConstraints(min_length=1, max_length=200)] | None = None
    capture_kind: Literal["keyword", "category"] | None = None
    category_id: ItemId | None = None
    sort: Literal["relevancy", "sales"] = "relevancy"
    page: Annotated[int, Field(ge=1, le=3)] = 1
    pos: Annotated[int, Field(ge=1, le=200)]
    is_ad: bool = False
    item_id: ItemId
    shop_id: ItemId | None = None
    shop_title: Annotated[str, StringConstraints(max_length=120)] | None = None
    #: batch-1204 T3: the card's own Shopee category id (``catid``, a digit string); ids stay
    #: internal (decision #316), an old Connector sends none.
    category: ItemId | None = None
    title: Annotated[str, StringConstraints(min_length=1, max_length=500)]
    price: Money
    price_min: Money | None = None
    price_max: Money | None = None
    price_before_discount: Money | None = None
    discount_pct: Percent | None = None
    rating: Annotated[Decimal, Field(ge=0, le=5, allow_inf_nan=False)] | None = None
    sold_monthly: Count | None = None
    sold_lifetime: Count | None = None
    sold_text: Annotated[str, StringConstraints(max_length=120)] | None = None
    image_id: Annotated[str, StringConstraints(max_length=100)] | None = None
    #: ETL-I2 (Connector 0.3.48, owner Q242): ``official`` for the Mall label (``OFFICIAL_SHOP``),
    #: ``other`` for any other label or none; absent when the card had no ``seller_flag`` field.
    #: Shopee has no distributor label, so there is no third value in W4.
    shop_type: Literal["official", "other"] | None = None
    #: The raw label name the type came from (``OFFICIAL_SHOP`` / ``PREFERRED_PLUS`` / ...).
    seller_flag: Annotated[str, StringConstraints(pattern=r"^[A-Z][A-Z0-9_]{0,31}$")] | None = None
    #: The card's brand (``global_brand.display_name``); absent when the card states none.
    brand: Annotated[str, StringConstraints(min_length=1, max_length=200)] | None = None
    #: The card's category path (``global_cat.catid``), root first, digit strings (Q243).
    category_path: Annotated[list[ItemId], Field(min_length=1, max_length=8)] | None = None

    @model_validator(mode="after")
    def _kind_shape(self) -> ShopeeMarketSearchRow:
        if self.capture_kind == "category":
            ok = self.category_id is not None and self.keyword is None
        else:
            ok = self.keyword is not None and self.category_id is None
        if not ok:
            raise ValueError(
                "a keyword card has a keyword and no category_id; a category card the reverse"
            )
        return self

    @model_validator(mode="after")
    def _range_ordered(self) -> ShopeeMarketSearchRow:
        if (
            self.price_min is not None
            and self.price_max is not None
            and self.price_min > self.price_max
        ):
            raise ValueError("price_min is above price_max")
        if self.seller_flag is not None:
            expected = "official" if self.seller_flag == "OFFICIAL_SHOP" else "other"
            if self.shop_type != expected:
                raise ValueError("shop_type does not match seller_flag")
        return self

    def key(self) -> tuple[Any, ...]:
        if self.capture_kind == "category":
            return (f"category:{self.category_id}", self.sort, self.page, self.pos)
        return (self.keyword, self.sort, self.page, self.pos)


# -- Seller Centre advisor (SCA-B1, spec G-1221-sc-advisor v1 §6) ---------------------------------
#: Quân Sư Bán Hàng's two reads, posted by the Connector (0.3.53+, D661) with Shopee's own field
#: names, flattened to one scalar row per data item (the payload allowlist keeps scalars only).
#: Ids are digit strings like every other row. Shopee's envelope ``code`` rides on every row: a
#: non-zero code is a refused read and its post holds ONE marker row with no data fields; an
#: answer with no data (``result: []``) is ONE marker row with code 0 and no data fields.
#: ``l1_cat_name`` is posted as ``l1_cat_title`` (the privacy test refuses any allowlisted key
#: containing ``name``; ``market_search``'s ``shop_title`` is the precedent); the table keeps
#: the spec's column name.
SC_ENVELOPE_CODE = Annotated[int, Field(ge=-(2**31), le=2**31 - 1, strict=True)]
#: Shopee's 32-char image hash (no URL: a ``/`` or ``:`` is refused).
SC_IMAGE_HASH = Annotated[str, StringConstraints(pattern=r"^[0-9A-Za-z_\-]{8,100}$")]
#: Micro-units as read (x100000 per the SCA-P0 page check), stored as read, never scaled here.
SC_MICRO_PRICE = Annotated[int, Field(ge=0, le=10**15, strict=True)]
SC_COUNT = Annotated[int, Field(ge=0, le=10**15, strict=True)]


class ShopeeScTopKeywordRow(PeriodRowBase):
    """``sc_top_keywords``: one keyword of Top Từ Khóa (``result[].items[]``), with its L1
    category; or the one marker row of a refused / empty read. ``rank`` is the keyword's position
    in its category (1 = first). ``search_cnt`` and ``score`` are stored as read: Shopee states no
    window for them (SCA-P0: the period is unconfirmed) and a missing one stays NULL, never 0."""

    code: SC_ENVELOPE_CODE = 0
    l1_cat_id: ItemId | None = None
    l1_cat_title: Annotated[str, StringConstraints(max_length=200)] | None = None
    rank: Annotated[int, Field(ge=1, le=200)] | None = None
    keyword: Annotated[str, StringConstraints(min_length=1, max_length=200)] | None = None
    search_cnt: SC_COUNT | None = None
    score: Annotated[Decimal, Field(ge=0, le=100, allow_inf_nan=False)] | None = None

    @model_validator(mode="after")
    def _marker_or_keyword(self) -> ShopeeScTopKeywordRow:
        data = (self.l1_cat_id, self.l1_cat_title, self.rank, self.keyword, self.search_cnt)
        if self.code != 0 and (any(v is not None for v in data) or self.score is not None):
            raise ValueError("a refused read (non-zero code) carries no data fields")
        if self.keyword is not None and self.l1_cat_id is None:
            raise ValueError("a keyword needs its l1_cat_id")
        if self.keyword is None and any(v is not None for v in data):
            raise ValueError("a row without a keyword is a marker row and carries no data")
        return self

    @property
    def is_marker(self) -> bool:
        return self.keyword is None

    def key(self) -> tuple[Any, ...]:
        return (self.l1_cat_id, self.keyword)


class ShopeeScCompetingProductRow(PeriodRowBase):
    """``sc_competing_products``: one match of Sản Phẩm Cạnh Tranh for one own product, or the
    one marker row of that product's refused / empty read. ``own_itemid``, ``l2catid`` and
    ``l3catid`` are the REQUEST's (Shopee does not echo the own item in the answer); the rest is
    the answer's ``result[]`` item, public marketplace data only (no seller or buyer field)."""

    code: SC_ENVELOPE_CODE = 0
    own_itemid: ItemId
    l2catid: ItemId | None = None
    l3catid: ItemId | None = None
    shopid: ItemId | None = None
    itemid: ItemId | None = None
    title: Annotated[str, StringConstraints(max_length=500)] | None = None
    image: SC_IMAGE_HASH | None = None
    price: SC_MICRO_PRICE | None = None
    price_min: SC_MICRO_PRICE | None = None
    price_max: SC_MICRO_PRICE | None = None
    units_sold: SC_COUNT | None = None

    @model_validator(mode="after")
    def _marker_or_match(self) -> ShopeeScCompetingProductRow:
        data = (
            self.shopid,
            self.itemid,
            self.title,
            self.image,
            self.price,
            self.price_min,
            self.price_max,
            self.units_sold,
        )
        if self.code != 0 and any(v is not None for v in data):
            raise ValueError("a refused read (non-zero code) carries no data fields")
        if (self.shopid is None) != (self.itemid is None):
            raise ValueError("a match needs both shopid and itemid")
        if self.itemid is None and any(v is not None for v in data):
            raise ValueError("a row without a match is a marker row and carries no data")
        if (
            self.price_min is not None
            and self.price_max is not None
            and self.price_min > self.price_max
        ):
            raise ValueError("price_min is above price_max")
        return self

    @property
    def is_marker(self) -> bool:
        return self.itemid is None

    def key(self) -> tuple[Any, ...]:
        return (self.own_itemid, self.shopid, self.itemid)


# -- shopeeanalytics_market (ETL-I4 phase 2, D601; ADR-126 "The post contract") -------------------
#: The Connector's ShopeeAnalytics market read: ONE post per keyword, its own body (not
#: :class:`IngestBody`), mirroring the Connector's ``SaMarketPost`` (its Shopee SA market
#: reader). camelCase on the wire; an unlisted field
#: inside ``data`` is dropped here (the privacy cut), an unknown top-level field is refused.

SA_MARKET_DATASET = "shopeeanalytics_market"
#: Page 1 of the market tool (Q236).
SA_MARKET_MAX_ROWS = 20
SA_MARKET_MAX_TOP_SHOPS = 10

_SaId = Annotated[str, StringConstraints(pattern=r"^[0-9]{1,32}$")]
_SaNumber = int | float
_SaScalar = int | float | str | bool | None
_SaText20 = Annotated[str, StringConstraints(max_length=20)]
_SaText120 = Annotated[str, StringConstraints(max_length=120)]
_SaText200 = Annotated[str, StringConstraints(max_length=200)]
_SaText300 = Annotated[str, StringConstraints(max_length=300)]
_SaText500 = Annotated[str, StringConstraints(max_length=500)]


class SaMarketRow(BaseModel):
    """One ``sanPham`` row. A missing value is ``None``, never 0; unknown fields are dropped."""

    model_config = ConfigDict(extra="ignore", allow_inf_nan=False)

    item_id: _SaId | None = Field(default=None, alias="itemId")
    shop_id: _SaId | None = Field(default=None, alias="shopId")
    shop_name: _SaText200 | None = Field(default=None, alias="shopName")
    product_name: _SaText500 | None = Field(default=None, alias="productName")
    product_link: _SaText300 | None = Field(default=None, alias="productLink")
    cat_id: _SaId | None = Field(default=None, alias="catId")
    cat_l1: _SaText120 | int | float | None = Field(default=None, alias="catL1")
    image_url: _SaText300 | None = Field(default=None, alias="imageUrl")
    price: _SaNumber | None = None
    price_min: _SaNumber | None = Field(default=None, alias="priceMin")
    price_max: _SaNumber | None = Field(default=None, alias="priceMax")
    price_cv: _SaNumber | None = Field(default=None, alias="priceCv")
    sold_30d: _SaNumber | None = Field(default=None, alias="sold30d")
    sold_7d: _SaNumber | None = Field(default=None, alias="sold7d")
    historical_sold: _SaNumber | None = Field(default=None, alias="historicalSold")
    revenue_30d: _SaNumber | None = Field(default=None, alias="revenue30d")
    revenue_all: _SaNumber | None = Field(default=None, alias="revenueAll")
    sales: _SaNumber | None = None
    sales_window: _SaText20 | None = Field(default=None, alias="salesWindow")
    rating: _SaNumber | None = None
    commission_rate: _SaNumber | None = Field(default=None, alias="commissionRate")
    days_tracked: _SaNumber | None = Field(default=None, alias="daysTracked")
    growth: _SaNumber | None = None


class SaMarketData(BaseModel):
    """The trimmed page answer. The page-level blocks are checked for shape; only ``sanPham``
    becomes stored rows (``market_upload_raw.rows`` holds listing rows)."""

    model_config = ConfigDict(extra="ignore", allow_inf_nan=False)

    san_pham: list[SaMarketRow] = Field(
        alias="sanPham", min_length=1, max_length=SA_MARKET_MAX_ROWS
    )
    toan_canh: dict[str, _SaScalar] | None = Field(default=None, alias="toanCanh")
    top_shop: list[dict[str, _SaScalar]] = Field(
        default_factory=list, alias="topShop", max_length=SA_MARKET_MAX_TOP_SHOPS
    )
    tu_khoa: dict[str, _SaScalar] | None = Field(default=None, alias="tuKhoa")
    phan_trang: dict[str, _SaScalar] | None = Field(default=None, alias="phanTrang")


class SaMarketPost(BaseModel):
    """``POST /v1/ingest/shopee/shopeeanalytics_market``: one keyword's page-1 read.

    ``data`` is present exactly when ``outcome`` is ``ok``: a wall, a changed answer or an error
    carries no data, so it can never be stored as zero demand."""

    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)

    dataset: Literal["shopeeanalytics_market"]
    keyword: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=200)]
    collected_at: date
    captured_at: AwareDatetime
    source_version: Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9._+\-]{1,64}$")]
    outcome: Literal["ok", "blocked", "drift", "error"]
    reason: Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9_.\[\]\-]{1,48}$")] | None = None
    data: SaMarketData | None = None

    @model_validator(mode="after")
    def _data_only_when_ok(self) -> SaMarketPost:
        if (self.outcome == "ok") != (self.data is not None):
            raise ValueError("data is required for an ok outcome and must be null otherwise")
        return self


# -- ETL-I4 keyword half (Q249, Q236; ADR-126 "Keyword half") ------------------------------------

SA_KEYWORD_DATASET = "shopeeanalytics_keyword"
#: ``ul.kw-related`` shows about 12; the Connector keeps at most this many.
SA_KEYWORD_MAX_RELATED = 50

_SaCount = Annotated[StrictInt, Field(ge=0)]
_SaKeyword = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=200)]


class SaKeywordRelated(BaseModel):
    """One ``ul.kw-related`` keyword and its monthly volume; unknown fields are dropped."""

    model_config = ConfigDict(extra="ignore")

    keyword: _SaKeyword
    volume: _SaCount


class SaKeywordData(BaseModel):
    """The keyword page's ``#keyword-summary`` card, as the Connector read it. A part the card
    leaves out is ``None``, never 0; numbers are whole (the Connector parsed the VN format)."""

    model_config = ConfigDict(extra="ignore")

    volume: _SaCount
    difficulty: Annotated[StrictInt, Field(ge=0, le=100)] | None = None
    difficulty_word: Annotated[str, StringConstraints(max_length=40)] | None = None
    cpc_min: _SaCount | None = None
    cpc_max: _SaCount | None = None
    suggestions: _SaCount | None = None
    shown_count: _SaCount | None = None
    shown_total: _SaCount | None = None
    peak_month: Annotated[str, StringConstraints(pattern=r"^[0-9]{4}-(0[1-9]|1[0-2])$")] | None = (
        None
    )
    #: The page's own "Cập nhật" date: the data's age, not the collected day.
    updated_on: date
    related: list[SaKeywordRelated] = Field(max_length=SA_KEYWORD_MAX_RELATED)
    #: Q253: the browser's 5 anonymous lookups were spent (the planner wall or the "hết 5 lượt"
    #: modal) but the server-rendered card still read; it is stored, marked.
    walled: StrictBool = False


class SaKeywordPost(BaseModel):
    """``POST /v1/ingest/shopee/shopeeanalytics_keyword``: one keyword page's read.

    ``data`` is present exactly when ``outcome`` is ``ok``: a wall without a readable card, a
    changed page or an error carries no data, so it is never stored as zero demand. A card read
    behind the lookup wall is ``ok`` with ``data.walled`` (Q253)."""

    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)

    dataset: Literal["shopeeanalytics_keyword"]
    keyword: _SaKeyword
    collected_at: date
    captured_at: AwareDatetime
    source_version: Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9._+\-]{1,64}$")]
    outcome: Literal["ok", "blocked", "drift", "error"]
    reason: Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9_.\[\]\-]{1,48}$")] | None = None
    data: SaKeywordData | None = None

    @model_validator(mode="after")
    def _data_only_when_ok(self) -> SaKeywordPost:
        if (self.outcome == "ok") != (self.data is not None):
            raise ValueError("data is required for an ok outcome and must be null otherwise")
        return self
