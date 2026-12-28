"""The public Shopee market lane (ADR-116 §1, ADR-117 §5), migration 108.

Public search pages are not any client's data: no ``shop_id``, shared, allowed in shared
models. Both tables are Ops-only (``juli_ops``; ``juli_app`` has no grant) until a
seller-facing reader exists.

- ``market_listing_snapshots`` -- one row per search card seen (keyword x sort x page x
  position x collection time). ``page`` / ``pos`` are provenance only, never a model
  feature (D61.9). The platform's shop id is ``platform_shop_id`` so the tenant sweep
  never reads it as Juli's ``shop_id``.
- ``market_keyword_snapshots`` -- one row per keyword x sort x collection day.
- Migration 173 (ETL-I2 category half): both tables carry ``capture_kind`` ('keyword' /
  'category') and ``category_id``; a category page's rows have no keyword. Each table has one
  partial unique key per kind (the writer's ``ON CONFLICT`` names it by columns + ``WHERE``).
- ``market_upload_raw`` (ETL-I1, migration 161) -- raw (L0): one row per uploaded file, the
  market-tool CSV or the keyword collection, as parsed, with its source, collected day, keyword,
  uploader and file hash. Nothing is computed from it here (ETL-I3 cleans it).
- ``shop_competitor_pins`` (ETL-I2 schema, migration 161) -- CLIENT LANE: a shop's pins and
  removals on its competitor list. t2 builds its writer.
- ``market_keyword_metrics`` (ADR-119, migration 111) -- shopeeanalytics.com lookups the
  owner makes in their own browser: one row per (source, keyword, seed, collection day).
  A refused (``blocked``) or empty (``no_match``) lookup is one row ``keyword = seed`` with
  no numbers, never a zero.

Frozen test sets (``ml_guard``) are never loaded here. Timestamps naive UTC.
"""

from __future__ import annotations

import uuid
from datetime import date, datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import (
    CheckConstraint,
    Date,
    ForeignKey,
    Index,
    Integer,
    Numeric,
    SmallInteger,
    String,
    Text,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column

import juli_backend.ingest.market_raw_model as _raw
from juli_backend.models.ingest import JSONBType
from juli_backend.orm_base import Base

#: Migration 173 (ETL-I2 category half, S1 Q2): what a market snapshot row was read from.
CAPTURE_KEYWORD = "keyword"
CAPTURE_CATEGORY = "category"
CAPTURE_KINDS: tuple[str, ...] = (CAPTURE_KEYWORD, CAPTURE_CATEGORY)
CAPTURE_WHERE_KEYWORD = "capture_kind = 'keyword'"
CAPTURE_WHERE_CATEGORY = "capture_kind = 'category'"
CAPTURE_KIND_CHECK = "capture_kind IN ('keyword', 'category')"
CAPTURE_SUBJECT_CHECK = (
    "(capture_kind = 'keyword' AND keyword IS NOT NULL AND category_id IS NULL) OR "
    "(capture_kind = 'category' AND category_id IS NOT NULL AND keyword IS NULL)"
)


class MarketListingSnapshot(Base):
    __tablename__ = "market_listing_snapshots"
    __table_args__ = (
        # migration 173 (ETL-I2 category half): one partial unique key per capture kind
        Index(
            "uq_market_listing_snapshots_keyword_card",
            "platform",
            "keyword",
            "sort",
            "page",
            "pos",
            "collected_at",
            unique=True,
            postgresql_where=text(CAPTURE_WHERE_KEYWORD),
            sqlite_where=text(CAPTURE_WHERE_KEYWORD),
        ),
        Index(
            "uq_market_listing_snapshots_category_card",
            "platform",
            "category_id",
            "sort",
            "page",
            "pos",
            "collected_at",
            unique=True,
            postgresql_where=text(CAPTURE_WHERE_CATEGORY),
            sqlite_where=text(CAPTURE_WHERE_CATEGORY),
        ),
        CheckConstraint(
            "platform IN ('tiktok', 'shopee')", name="ck_market_listing_snapshots_platform"
        ),
        CheckConstraint(CAPTURE_KIND_CHECK, name="ck_market_listing_snapshots_capture_kind"),
        CheckConstraint(CAPTURE_SUBJECT_CHECK, name="ck_market_listing_snapshots_capture_subject"),
        Index("ix_market_listing_snapshots_item", "platform", "platform_item_id", "collected_at"),
        Index("ix_market_listing_snapshots_shop", "platform", "platform_shop_id", "collected_at"),
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    platform: Mapped[str] = mapped_column(String(16))
    #: NULL only on a category capture (``ck_..._capture_subject``, migration 173). Typed ``str``
    #: until the category intake opens: no category row can be posted before it, and every
    #: keyword reader then filters ``capture_kind = 'keyword'`` (ETL-I2 category half, t2 report).
    keyword: Mapped[str] = mapped_column(String(200), nullable=True)
    #: migration 173: ``keyword`` (a keyword search page) or ``category`` (a category page)
    capture_kind: Mapped[str] = mapped_column(
        String(16), default=CAPTURE_KEYWORD, server_default=CAPTURE_KEYWORD
    )
    #: the category page's Shopee leaf ``catid``; NULL on a keyword capture
    category_id: Mapped[str | None] = mapped_column(String(32), nullable=True)
    category: Mapped[str | None] = mapped_column(String(64), nullable=True)
    sort: Mapped[str] = mapped_column(String(16))
    page: Mapped[int] = mapped_column(SmallInteger)
    pos: Mapped[int] = mapped_column(SmallInteger)
    collected_at: Mapped[datetime] = mapped_column()
    platform_item_id: Mapped[str] = mapped_column(String(32))
    platform_shop_id: Mapped[str | None] = mapped_column(String(32), nullable=True)
    title: Mapped[str | None] = mapped_column(String(500), nullable=True)
    price: Mapped[Decimal | None] = mapped_column(Numeric(20, 4), nullable=True)
    discount_pct: Mapped[Decimal | None] = mapped_column(Numeric(6, 2), nullable=True)
    rating: Mapped[Decimal | None] = mapped_column(Numeric(4, 2), nullable=True)
    #: The card's own "đã bán" text, kept so a parser change can be replayed.
    sold_text: Mapped[str | None] = mapped_column(String(120), nullable=True)
    sold_monthly: Mapped[Decimal | None] = mapped_column(Numeric(20, 4), nullable=True)
    sold_lifetime: Mapped[Decimal | None] = mapped_column(Numeric(20, 4), nullable=True)
    #: ETL-I2 (migration 161, Q223): the listing's seller kind and brand, NULL until read.
    shop_type: Mapped[str | None] = mapped_column(String(32), nullable=True)
    brand: Mapped[str | None] = mapped_column(Text, nullable=True)
    collector: Mapped[str] = mapped_column(String(64))
    extra: Mapped[dict[str, Any]] = mapped_column(JSONBType, default=dict)
    created_at: Mapped[datetime] = mapped_column(server_default=func.now())


class MarketKeywordSnapshot(Base):
    __tablename__ = "market_keyword_snapshots"
    __table_args__ = (
        Index(
            "uq_market_keyword_snapshots_keyword_key",
            "platform",
            "keyword",
            "sort",
            "collected_on",
            unique=True,
            postgresql_where=text(CAPTURE_WHERE_KEYWORD),
            sqlite_where=text(CAPTURE_WHERE_KEYWORD),
        ),
        Index(
            "uq_market_keyword_snapshots_category_key",
            "platform",
            "category_id",
            "sort",
            "collected_on",
            unique=True,
            postgresql_where=text(CAPTURE_WHERE_CATEGORY),
            sqlite_where=text(CAPTURE_WHERE_CATEGORY),
        ),
        CheckConstraint(
            "platform IN ('tiktok', 'shopee')", name="ck_market_keyword_snapshots_platform"
        ),
        CheckConstraint(CAPTURE_KIND_CHECK, name="ck_market_keyword_snapshots_capture_kind"),
        CheckConstraint(CAPTURE_SUBJECT_CHECK, name="ck_market_keyword_snapshots_capture_subject"),
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    platform: Mapped[str] = mapped_column(String(16))
    #: NULL only on a category capture (``ck_..._capture_subject``, migration 173). Typed ``str``
    #: until the category intake opens: no category row can be posted before it, and every
    #: keyword reader then filters ``capture_kind = 'keyword'`` (ETL-I2 category half, t2 report).
    keyword: Mapped[str] = mapped_column(String(200), nullable=True)
    #: migration 173: ``keyword`` (a keyword search page) or ``category`` (a category page)
    capture_kind: Mapped[str] = mapped_column(
        String(16), default=CAPTURE_KEYWORD, server_default=CAPTURE_KEYWORD
    )
    #: the category page's Shopee leaf ``catid``; NULL on a keyword capture
    category_id: Mapped[str | None] = mapped_column(String(32), nullable=True)
    category: Mapped[str | None] = mapped_column(String(64), nullable=True)
    sort: Mapped[str] = mapped_column(String(16))
    collected_on: Mapped[date] = mapped_column(Date)
    pages: Mapped[int] = mapped_column(SmallInteger)
    n_cards: Mapped[int] = mapped_column(Integer)
    n_shops: Mapped[int] = mapped_column(Integer)
    median_price_page1: Mapped[Decimal | None] = mapped_column(Numeric(20, 4), nullable=True)
    share_discounted: Mapped[Decimal | None] = mapped_column(Numeric(6, 4), nullable=True)
    sold_monthly_median: Mapped[Decimal | None] = mapped_column(Numeric(20, 4), nullable=True)
    sold_monthly_p75: Mapped[Decimal | None] = mapped_column(Numeric(20, 4), nullable=True)
    extra: Mapped[dict[str, Any]] = mapped_column(JSONBType, default=dict)
    created_at: Mapped[datetime] = mapped_column(server_default=func.now())


KEYWORD_SOURCE_SHOPEEANALYTICS = "shopeeanalytics"
KEYWORD_SOURCES: tuple[str, ...] = (KEYWORD_SOURCE_SHOPEEANALYTICS,)
KEYWORD_STATUS_OK = "ok"
KEYWORD_STATUS_BLOCKED = "blocked"
KEYWORD_STATUS_NO_MATCH = "no_match"
KEYWORD_STATUSES: tuple[str, ...] = (
    KEYWORD_STATUS_OK,
    KEYWORD_STATUS_BLOCKED,
    KEYWORD_STATUS_NO_MATCH,
)


class MarketKeywordMetric(Base):
    """One keyword row of one seed lookup on one collection day (public lane)."""

    __tablename__ = "market_keyword_metrics"
    __table_args__ = (
        UniqueConstraint(
            "source", "keyword", "seed", "collected_on", name="uq_market_keyword_metrics_key"
        ),
        CheckConstraint(
            "platform IN ('tiktok', 'shopee')", name="ck_market_keyword_metrics_platform"
        ),
        CheckConstraint("source IN ('shopeeanalytics')", name="ck_market_keyword_metrics_source"),
        CheckConstraint(
            "status IN ('ok', 'blocked', 'no_match')", name="ck_market_keyword_metrics_status"
        ),
        CheckConstraint(
            "status = 'ok' OR (keyword = seed AND volume IS NULL AND cpc_min IS NULL "
            "AND cpc_max IS NULL AND difficulty IS NULL AND competition IS NULL "
            "AND opportunity IS NULL)",
            name="ck_market_keyword_metrics_no_numbers",
        ),
        CheckConstraint("volume IS NULL OR volume >= 0", name="ck_market_keyword_metrics_volume"),
        Index("ix_market_keyword_metrics_keyword", "keyword", "collected_on"),
        Index("ix_market_keyword_metrics_seed", "seed", "collected_on"),
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    platform: Mapped[str] = mapped_column(String(16))
    source: Mapped[str] = mapped_column(String(32))
    keyword: Mapped[str] = mapped_column(String(200))
    #: The keyword that was looked up; ``keyword`` is one row of its result.
    seed: Mapped[str] = mapped_column(String(200))
    collected_on: Mapped[date] = mapped_column(Date)
    status: Mapped[str] = mapped_column(String(16))
    volume: Mapped[int | None] = mapped_column(Integer, nullable=True)
    cpc_min: Mapped[Decimal | None] = mapped_column(Numeric(14, 2), nullable=True)
    cpc_max: Mapped[Decimal | None] = mapped_column(Numeric(14, 2), nullable=True)
    difficulty: Mapped[Decimal | None] = mapped_column(Numeric(8, 2), nullable=True)
    competition: Mapped[Decimal | None] = mapped_column(Numeric(8, 2), nullable=True)
    opportunity: Mapped[Decimal | None] = mapped_column(Numeric(8, 2), nullable=True)
    #: The seed row carries the lookup's ``total_volume`` here.
    extra: Mapped[dict[str, Any]] = mapped_column(JSONBType, default=dict)
    created_at: Mapped[datetime] = mapped_column(server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(server_default=func.now())


#: ``market_upload_raw`` and the raw-intake constants live at L0 since w4-r4 (D646 / D655),
#: in ``juli_backend/ingest/market_raw_model.py``; the old names stay here.
RAW_SOURCE_MARKET_TOOL = _raw.RAW_SOURCE_MARKET_TOOL
RAW_SOURCE_KEYWORDS = _raw.RAW_SOURCE_KEYWORDS
RAW_SOURCE_KEYWORD_PAGE = _raw.RAW_SOURCE_KEYWORD_PAGE
RAW_SOURCES = _raw.RAW_SOURCES
RAW_ORIGIN_UPLOAD = _raw.RAW_ORIGIN_UPLOAD
RAW_ORIGIN_CONNECTOR = _raw.RAW_ORIGIN_CONNECTOR
RAW_ORIGINS = _raw.RAW_ORIGINS
MarketUploadRaw = _raw.MarketUploadRaw


COMPETITOR_PIN = "pin"
COMPETITOR_REMOVE = "remove"
COMPETITOR_ACTIONS: tuple[str, ...] = (COMPETITOR_PIN, COMPETITOR_REMOVE)


class ShopCompetitorPin(Base):
    """A shop's pin or removal of one competitor shop or item (client lane, ETL-I2 schema).

    INTERIM (D599): in W4 the pins are set through Ops; seller pins come later (D494).
    Tenant-direct RLS; the privacy purge (094) removes them with every other uuid ``shop_id``
    table, as it does ``shop_keyword_seeds``.

    ``platform_item_id`` NULL means the whole competitor shop. One row per
    (shop, platform, competitor shop, item); the unique index treats a NULL item as one value.
    """

    __tablename__ = "shop_competitor_pins"
    __table_args__ = (
        CheckConstraint(
            "platform IN ('tiktok', 'shopee')", name="ck_shop_competitor_pins_platform"
        ),
        CheckConstraint("action IN ('pin', 'remove')", name="ck_shop_competitor_pins_action"),
        Index(
            "uq_shop_competitor_pins_key",
            "shop_id",
            "platform",
            "platform_shop_id",
            text("coalesce(platform_item_id, '')"),
            unique=True,
        ),
        {
            "comment": "grain: one shop x platform x competitor shop x item (NULL = whole shop); "
            "action pin or remove"
        },
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    shop_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("shops.id"))
    platform: Mapped[str] = mapped_column(String(16))
    platform_shop_id: Mapped[str] = mapped_column(String(32))
    platform_item_id: Mapped[str | None] = mapped_column(String(32), nullable=True)
    action: Mapped[str] = mapped_column(String(8))
    #: The staff member (or, later, seller user) who set it; a plain uuid, no foreign key.
    set_by: Mapped[uuid.UUID | None] = mapped_column(nullable=True)
    created_at: Mapped[datetime] = mapped_column(server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(server_default=func.now())


# -- ETL-I3 market gold (migration 166, D495, D597, D602) ---------------------------------------
# Three shared public-lane tables, Ops-only like the listings they are built from (no ``shop_id``,
# D568). ONE writer: ``features/market/services/market_gold.py`` (the chain's ``market`` step),
# idempotent upserts on the keys below. ``input_created_max`` is the newest
# ``market_listing_snapshots.created_at`` of the day the row was built from: the step's "new
# input" marker. Nothing reads them yet (no consumer switch in W4); the registry declares them
# (``services/metrics/registry.py`` ``MARKET_GOLD_SOURCES``).


class MarketProductGroup(Base):
    """One product (brand + normalised model + pack count + net size) seen on one day."""

    __tablename__ = "market_product_groups"
    __table_args__ = (
        UniqueConstraint("platform", "group_key", "day", name="uq_market_product_groups_key"),
        CheckConstraint(
            "platform IN ('tiktok', 'shopee')", name="ck_market_product_groups_platform"
        ),
        {
            "comment": "grain: one product group (brand x model x pack count x net size) x day; "
            "gold L3, public lane, Ops-only; sellers keep their shop type"
        },
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    platform: Mapped[str] = mapped_column(String(16))
    day: Mapped[date] = mapped_column(Date)
    #: a sha256 prefix of (platform, brand key, model, pack count, net size); a listing without a
    #: brand is keyed on its own item id
    group_key: Mapped[str] = mapped_column(String(32))
    brand: Mapped[str | None] = mapped_column(Text, nullable=True)
    brand_key: Mapped[str | None] = mapped_column(Text, nullable=True)
    model: Mapped[str] = mapped_column(Text)
    pack_count: Mapped[int] = mapped_column(SmallInteger)
    net_size: Mapped[str | None] = mapped_column(String(32), nullable=True)
    category_leaf: Mapped[str | None] = mapped_column(String(32), nullable=True)
    listing_count: Mapped[int] = mapped_column(Integer)
    seller_count: Mapped[int] = mapped_column(Integer)
    #: ``[{shop_id, shop_type, items, price, sold_monthly}]`` (the platform's shop ids)
    sellers: Mapped[list[dict[str, Any]]] = mapped_column(JSONBType, default=list)
    #: the median of the sellers' prices: the group's ONE price point in a band
    price: Mapped[Decimal | None] = mapped_column(Numeric(20, 4), nullable=True)
    #: the sellers' monthly sold, summed over the sellers that state one (none: NULL, never 0)
    sold_monthly: Mapped[Decimal | None] = mapped_column(Numeric(20, 4), nullable=True)
    keywords: Mapped[list[str]] = mapped_column(JSONBType, default=list)
    input_created_max: Mapped[datetime] = mapped_column()
    built_at: Mapped[datetime] = mapped_column()


class MarketKeywordDemand(Base):
    """One keyword's page counted in product groups on one day (rank by group)."""

    __tablename__ = "market_keyword_demand"
    __table_args__ = (
        UniqueConstraint("platform", "keyword", "day", name="uq_market_keyword_demand_key"),
        CheckConstraint(
            "platform IN ('tiktok', 'shopee')", name="ck_market_keyword_demand_platform"
        ),
        {
            "comment": "grain: one keyword x day; groups, sellers and rank by product group; "
            "gold L3, public lane, Ops-only"
        },
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    platform: Mapped[str] = mapped_column(String(16))
    keyword: Mapped[str] = mapped_column(String(200))
    day: Mapped[date] = mapped_column(Date)
    listing_count: Mapped[int] = mapped_column(Integer)
    group_count: Mapped[int] = mapped_column(Integer)
    seller_count: Mapped[int] = mapped_column(Integer)
    sold_monthly_total: Mapped[Decimal | None] = mapped_column(Numeric(20, 4), nullable=True)
    #: ``[{group_key, rank, page, pos}]``, ranked by the group's best card
    group_ranks: Mapped[list[dict[str, Any]]] = mapped_column(JSONBType, default=list)
    input_created_max: Mapped[datetime] = mapped_column()
    built_at: Mapped[datetime] = mapped_column()


class MarketCategoryBand(Base):
    """One category leaf's price band over product groups on one day (Q3: path leaf)."""

    __tablename__ = "market_category_bands"
    __table_args__ = (
        UniqueConstraint("platform", "category_leaf", "day", name="uq_market_category_bands_key"),
        CheckConstraint(
            "platform IN ('tiktok', 'shopee')", name="ck_market_category_bands_platform"
        ),
        {
            "comment": "grain: one category leaf x day; price band over product group prices; "
            "gold L3, public lane, Ops-only"
        },
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    platform: Mapped[str] = mapped_column(String(16))
    category_leaf: Mapped[str] = mapped_column(String(32))
    day: Mapped[date] = mapped_column(Date)
    #: the groups with a price (each one price point)
    group_count: Mapped[int] = mapped_column(Integer)
    #: the groups of this leaf with no price (left out of the band)
    left_out_count: Mapped[int] = mapped_column(Integer)
    price_min: Mapped[Decimal | None] = mapped_column(Numeric(20, 4), nullable=True)
    price_p25: Mapped[Decimal | None] = mapped_column(Numeric(20, 4), nullable=True)
    price_median: Mapped[Decimal | None] = mapped_column(Numeric(20, 4), nullable=True)
    price_p75: Mapped[Decimal | None] = mapped_column(Numeric(20, 4), nullable=True)
    price_max: Mapped[Decimal | None] = mapped_column(Numeric(20, 4), nullable=True)
    input_created_max: Mapped[datetime] = mapped_column()
    built_at: Mapped[datetime] = mapped_column()
