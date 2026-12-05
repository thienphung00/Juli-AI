"""Shopee profit and history tables (ADR-120), migration 112; canonical names since migration 134.

Migration 134 (T5) renames the order fact tables to platform-neutral names, so the TikTok mapper
writes where Shopee does: ``order_lines`` (was ``shopee_order_lines``), ``order_settlements``
(``shopee_order_income``), ``affiliate_lines`` (``shopee_affiliate_lines``). Their times are
``timestamptz`` (:class:`CanonicalTime`): a naive order time is Vietnam local, a naive audit time
UTC; ``day`` is the stored GMT+7 calendar day of ``ordered_at`` and every reader groups by it.

Migration 119 (P91 D-12) adds ``shopee_order_income`` (the income export, per order) and
``shopee_order_lines.variation_name``.

Migration 113 (P90 step 2) adds order-export columns to ``shopee_order_lines`` and the two
append-only tables ``shop_health_daily`` and ``ads_change_log``.

Client lane, tenant-direct (``shop_id``, RLS by ``app_current_shop_id()``):

- ``platform_item_snapshots`` -- append-only history of an item / variation as the
  platform showed it (title, images, prices, promo, stock, rating ...). Written by the
  ingest gateway only when a tracked field changed since the latest snapshot; that
  "insert only on change" rule lives in the service, not in SQL. ``juli_app`` SELECT,
  INSERT.
- ``product_image_assets`` -- Juli's private copy of each image version, keyed by content
  hash, so the gallery history survives the platform replacing the image. SELECT, INSERT.
- ``shopee_order_lines`` -- one row per order line, PII-free by construction: there is no
  column for a buyer name, contact number or address, and ``order_ref`` is a keyed hash made in the
  browser, never the platform's order id. SELECT, INSERT, UPDATE (a status or payout
  moves as the order completes). Money is VND.
- ``shop_rule_versions`` -- append-only history of seller / team rule values; ``shop_rules``
  (models/run_changes.py) stays the CURRENT projection. See ``run_changes.ShopRuleVersion``.
- ``ad_campaign_purposes`` -- what each ad campaign is FOR (views, shop visits,
  conversion, launch). Append-only: a change of purpose is a new row, the latest
  ``set_at`` wins.

Reference (no ``shop_id``):

- ``platform_fee_formulas`` -- the platform's public fee policy, versioned by
  ``effective_from`` / ``effective_to``. ``juli_ops`` writes, ``juli_app`` may only read.
  Classified ``non_tenant`` (as ``ops_system_settings``), because the seller-side profit
  calculation reads it.

Timestamps of the tables outside T5 are naive UTC; dates are the platform's calendar day
(Shopee VN: GMT+7).
"""

from __future__ import annotations

import uuid
from datetime import UTC, date, datetime, timedelta, timezone, tzinfo
from decimal import Decimal
from typing import Any

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    Date,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    Numeric,
    SmallInteger,
    String,
    Text,
    UniqueConstraint,
    desc,
    false,
    func,
    text,
)
from sqlalchemy.engine import Dialect
from sqlalchemy.orm import Mapped, mapped_column
from sqlalchemy.types import TypeDecorator

from juli_backend.models.ingest import JSONBType
from juli_backend.orm_base import Base

PLATFORMS: tuple[str, ...] = ("tiktok", "shopee")
#: ``variation_id`` of an item-level row (a NULL would defeat the unique key).
ITEM_LEVEL_VARIATION = ""

PROMO_KINDS: tuple[str, ...] = ("none", "voucher", "discount", "flash_sale", "bundle", "add_on")
FEE_COMPONENT_KINDS: tuple[str, ...] = ("pct", "fixed")
AD_PURPOSES: tuple[str, ...] = ("hien_thi", "luot_vao_shop", "chuyen_doi", "ra_mat")
PURPOSE_LAUNCH = "ra_mat"
SET_BY: tuple[str, ...] = ("team", "seller")


#: Shopee VN / TikTok VN calendar: GMT+7, no daylight saving (as ``sample_shop.seed.GMT7``).
VN_TZ = timezone(timedelta(hours=7))

#: The order-line status vocabulary across platforms (migration 134, T5 §3 + owner D2):
#: ``returned`` = goods back with the seller, buyer refunded; ``refunded_accepted`` = the refund
#: window is still open; ``refunded_not_received`` = the return parcel is on its way back.
ORDER_LINE_STATUSES: tuple[str, ...] = (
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


def _in(values: tuple[str, ...]) -> str:
    return ", ".join(f"'{v}'" for v in values)


class CanonicalTime(TypeDecorator[datetime]):
    """``timestamptz`` with one rule for naive values (migration 134, Q-T5-4).

    A naive value is read in ``naive_as`` (Vietnam local for order times, as the Connector and the
    file exports send them; UTC for read / audit times); an aware value is kept. Results come
    back aware, in ``naive_as``'s zone, so ``.date()`` of an order time is its GMT+7 day.
    SQLite (unit tests) stores the UTC wall clock, so both dialects compare the same instants."""

    impl = DateTime(timezone=True)
    cache_ok = True

    def __init__(self, naive_as: tzinfo = UTC) -> None:
        super().__init__()
        self.naive_as = naive_as

    def process_bind_param(self, value: datetime | None, dialect: Dialect) -> datetime | None:
        if value is None:
            return None
        if value.tzinfo is None:
            value = value.replace(tzinfo=self.naive_as)
        return value.astimezone(UTC)

    def process_result_value(self, value: datetime | None, dialect: Dialect) -> datetime | None:
        if value is None:
            return None
        if value.tzinfo is None:
            value = value.replace(tzinfo=UTC)
        return value.astimezone(self.naive_as)


def as_vn(value: datetime | None) -> datetime | None:
    """An order time as the writers store it: naive = Vietnam local, aware kept."""
    if value is None:
        return None
    return value.replace(tzinfo=VN_TZ) if value.tzinfo is None else value


def vn_day(value: datetime) -> date:
    """The GMT+7 calendar day of an order time (naive = Vietnam local)."""
    aware = as_vn(value)
    assert aware is not None
    return aware.astimezone(VN_TZ).date()


def _day_default(context: Any) -> date:
    """``day`` of an ORM / Core insert that did not state it: the GMT+7 day of ``ordered_at``."""
    return vn_day(context.get_current_parameters()["ordered_at"])


#: Order times (naive = Vietnam local) and audit times (naive = UTC).
ORDER_TIME = CanonicalTime(VN_TZ)
UTC_TIME = CanonicalTime(UTC)


class PlatformItemSnapshot(Base):
    """One observed state of an item / variation (append-only, insert only on change)."""

    __tablename__ = "platform_item_snapshots"
    __table_args__ = (
        Index(
            "ix_platform_item_snapshots_item_time",
            "shop_id",
            "platform",
            "item_id",
            "variation_id",
            desc("captured_at"),
            unique=True,
        ),
        # the shop's newest capture / newest-first reads (migration 139)
        Index("ix_platform_item_snapshots_capture", "shop_id", "platform", "captured_at"),
        CheckConstraint(
            f"platform IN ({_in(PLATFORMS)})", name="ck_platform_item_snapshots_platform"
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    shop_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("shops.id"))
    platform: Mapped[str] = mapped_column(String(16))
    item_id: Mapped[str] = mapped_column(String(64))
    variation_id: Mapped[str] = mapped_column(
        String(64), default=ITEM_LEVEL_VARIATION, server_default=ITEM_LEVEL_VARIATION
    )
    captured_at: Mapped[datetime] = mapped_column()
    title: Mapped[str | None] = mapped_column(String(500), nullable=True)
    image_urls: Mapped[list[str]] = mapped_column(JSONBType, default=list)
    #: Content hashes of the images, in gallery order; join to ``product_image_assets``.
    image_hashes: Mapped[list[str]] = mapped_column(JSONBType, default=list)
    list_price: Mapped[Decimal | None] = mapped_column(Numeric(18, 2), nullable=True)
    current_price: Mapped[Decimal | None] = mapped_column(Numeric(18, 2), nullable=True)
    promo_label: Mapped[str | None] = mapped_column(String(255), nullable=True)
    promo_start: Mapped[datetime | None] = mapped_column(nullable=True)
    promo_end: Mapped[datetime | None] = mapped_column(nullable=True)
    #: Migration 142 (batch-1204 T1): the model's ongoing campaign read from the product list
    #: (``promo_start`` / ``promo_end`` are its window). Type meanings are unmapped; with 2 or more
    #: campaigns the lowest promotion price is kept and ``promo_campaign_count`` counts them.
    promo_campaign_type: Mapped[int | None] = mapped_column(SmallInteger, nullable=True)
    promo_campaign_price: Mapped[Decimal | None] = mapped_column(Numeric(18, 2), nullable=True)
    promo_campaign_count: Mapped[int | None] = mapped_column(SmallInteger, nullable=True)
    #: Migration 142: the latest read that saw this state unchanged (an unchanged read updates it
    #: instead of inserting). NULL = never re-read; naive UTC like ``captured_at``.
    last_confirmed_at: Mapped[datetime | None] = mapped_column(nullable=True)
    stock: Mapped[int | None] = mapped_column(Integer, nullable=True)
    sold_total: Mapped[int | None] = mapped_column(Integer, nullable=True)
    rating: Mapped[Decimal | None] = mapped_column(Numeric(4, 2), nullable=True)
    rating_count: Mapped[int | None] = mapped_column(Integer, nullable=True)
    likes: Mapped[int | None] = mapped_column(Integer, nullable=True)
    category_path: Mapped[list[str]] = mapped_column(JSONBType, default=list)
    status: Mapped[str | None] = mapped_column(String(64), nullable=True)
    #: The date the item was created on the platform.
    created_on: Mapped[date | None] = mapped_column(Date, nullable=True)
    source: Mapped[str] = mapped_column(String(16))
    source_rank: Mapped[int] = mapped_column(SmallInteger)
    raw_payload_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("ingest_raw_payloads.id"), nullable=True
    )


class ProductImageAsset(Base):
    """Juli's private copy of one image version, unique per shop and content hash."""

    __tablename__ = "product_image_assets"
    __table_args__ = (
        UniqueConstraint("shop_id", "image_hash", name="uq_product_image_assets_hash"),
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    shop_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("shops.id"))
    image_hash: Mapped[str] = mapped_column(String(128))
    storage_path: Mapped[str] = mapped_column(String(500))
    width: Mapped[int | None] = mapped_column(Integer, nullable=True)
    height: Mapped[int | None] = mapped_column(Integer, nullable=True)
    mime: Mapped[str | None] = mapped_column(String(64), nullable=True)
    first_seen_at: Mapped[datetime] = mapped_column()


class ShopeeOrderLine(Base):
    """One order line (``order_lines``, any platform). No buyer name / contact number / address
    column exists, by design."""

    __tablename__ = "order_lines"
    __table_args__ = (
        UniqueConstraint("shop_id", "platform", "order_ref", "line_no", name="uq_order_lines_key"),
        CheckConstraint(f"platform IN ({_in(PLATFORMS)})", name="ck_order_lines_platform"),
        CheckConstraint(f"promo_kind IN ({_in(PROMO_KINDS)})", name="ck_order_lines_promo_kind"),
        CheckConstraint(f"status IN ({_in(ORDER_LINE_STATUSES)})", name="ck_order_lines_status"),
        CheckConstraint("qty >= 0", name="ck_order_lines_qty"),
        Index("ix_order_lines_item_time", "shop_id", "item_id", "ordered_at"),
        Index("ix_order_lines_time", "shop_id", "ordered_at"),
        Index("ix_order_lines_day", "shop_id", "day"),
        Index(
            "ix_order_lines_kol",
            "shop_id",
            "kol_key",
            "ordered_at",
            postgresql_where=text("kol_key IS NOT NULL"),
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    shop_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("shops.id"))
    platform: Mapped[str] = mapped_column(String(16))
    #: A keyed hash of the platform's order id, made in the browser. Never the raw id.
    order_ref: Mapped[str] = mapped_column(String(128))
    line_no: Mapped[int] = mapped_column(SmallInteger)
    ordered_at: Mapped[datetime] = mapped_column(ORDER_TIME)
    #: The GMT+7 calendar day of ``ordered_at``; every per-day reader groups by it.
    day: Mapped[date] = mapped_column(Date, default=_day_default)
    #: One of :data:`ORDER_LINE_STATUSES`; NULL = a status text no mapping knows (migration 143,
    #: batch-1204 T8-5): read as unknown, never a guess.
    status: Mapped[str | None] = mapped_column(String(64), nullable=True)
    item_id: Mapped[str] = mapped_column(String(64))
    variation_id: Mapped[str] = mapped_column(
        String(64), default=ITEM_LEVEL_VARIATION, server_default=ITEM_LEVEL_VARIATION
    )
    qty: Mapped[int] = mapped_column(Integer)
    original_price: Mapped[Decimal] = mapped_column(Numeric(18, 2))
    deal_price: Mapped[Decimal] = mapped_column(Numeric(18, 2))
    shop_voucher_share: Mapped[Decimal] = mapped_column(
        Numeric(18, 2), default=Decimal(0), server_default="0"
    )
    platform_voucher_share: Mapped[Decimal] = mapped_column(
        Numeric(18, 2), default=Decimal(0), server_default="0"
    )
    bundle_discount: Mapped[Decimal] = mapped_column(
        Numeric(18, 2), default=Decimal(0), server_default="0"
    )
    promo_kind: Mapped[str] = mapped_column(String(16), default="none", server_default="none")
    voucher_code: Mapped[str | None] = mapped_column(String(64), nullable=True)
    traffic_source: Mapped[str | None] = mapped_column(String(32), nullable=True)
    affiliate: Mapped[bool] = mapped_column(Boolean, default=False, server_default=false())
    #: Fees and payout stay NULL when the export does not carry them; NULL is not zero.
    commission: Mapped[Decimal | None] = mapped_column(Numeric(18, 2), nullable=True)
    fee_fixed: Mapped[Decimal | None] = mapped_column(Numeric(18, 2), nullable=True)
    fee_service: Mapped[Decimal | None] = mapped_column(Numeric(18, 2), nullable=True)
    fee_payment: Mapped[Decimal | None] = mapped_column(Numeric(18, 2), nullable=True)
    fee_other: Mapped[Decimal | None] = mapped_column(Numeric(18, 2), nullable=True)
    payout: Mapped[Decimal | None] = mapped_column(Numeric(18, 2), nullable=True)
    source: Mapped[str] = mapped_column(String(16))
    #: Migration 134: the writer's precedence (``models.ingest.SOURCE_RANK``), as on
    #: ``order_settlements`` and ``platform_*``.
    source_rank: Mapped[int] = mapped_column(SmallInteger, default=0, server_default="0")
    source_version: Mapped[str] = mapped_column(String(64))
    raw_payload_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("ingest_raw_payloads.id"), nullable=True
    )
    created_at: Mapped[datetime] = mapped_column(UTC_TIME, server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(UTC_TIME, server_default=func.now())
    # Migration 113 (order export): order-level amounts split across the order's lines by line
    # value, the seller / Shopee split of the line promotion, returns and the two settlement
    # times. ``ad_attributed`` has no source yet (G-04): NULL = unknown, never False.
    buyer_shipping_fee: Mapped[Decimal | None] = mapped_column(Numeric(18, 2), nullable=True)
    bank_promo: Mapped[Decimal | None] = mapped_column(Numeric(18, 2), nullable=True)
    ad_attributed: Mapped[bool | None] = mapped_column(Boolean, nullable=True)
    seller_subsidy: Mapped[Decimal] = mapped_column(
        Numeric(18, 2), default=Decimal(0), server_default="0"
    )
    #: Migration 134: was ``shopee_subsidy`` -- the platform-funded discount on the line.
    platform_subsidy: Mapped[Decimal] = mapped_column(
        Numeric(18, 2), default=Decimal(0), server_default="0"
    )
    returned_qty: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    completed_at: Mapped[datetime | None] = mapped_column(ORDER_TIME, nullable=True)
    paid_at: Mapped[datetime | None] = mapped_column(ORDER_TIME, nullable=True)
    #: The export names the product by SKU only; the gateway fills ``item_id`` from the
    #: catalogue when it knows the SKU (else ``item_id`` is ``sku:<sku>``).
    sku: Mapped[str | None] = mapped_column(String(128), nullable=True)
    variation_sku: Mapped[str | None] = mapped_column(String(128), nullable=True)
    # Migration 118 (P91 D-9): the KOL on an affiliate-marked line. ``kol_key`` is a keyed-free
    # short hash of the creator's PUBLIC account handle (never the platform's raw affiliate id);
    # ``kol_handle`` is that public handle; no buyer data.
    kol_key: Mapped[str | None] = mapped_column(String(16), nullable=True)
    kol_handle: Mapped[str | None] = mapped_column(String(120), nullable=True)
    affiliate_channel: Mapped[str | None] = mapped_column(String(64), nullable=True)
    affiliate_campaign_type: Mapped[str | None] = mapped_column(String(64), nullable=True)
    affiliate_mcn: Mapped[bool | None] = mapped_column(Boolean, nullable=True)
    #: Migration 119: the export's "Tên phân loại hàng" (a product's variation NAME, no buyer
    #: data). Variations that share one SKU (combos) tell apart by it; the pack count
    #: ("Combo 3 hộp") is read from it when the seller has set none.
    variation_name: Mapped[str | None] = mapped_column(String(128), nullable=True)
    #: Migration 142 (batch-1204 T1): ``as_of_snapshot`` when Juli derived ``original_price`` from
    #: the catalogue snapshot as of the order (``shopee_profit.as_of_list_price``); NULL when the
    #: source stated it. A same-rank Connector re-read overwrites the line and clears it; the
    #: recompute job derives it again.
    price_source: Mapped[str | None] = mapped_column(String(16), nullable=True)


class ShopeeAffiliateLine(Base):
    """One affiliate order line of the conversion report, stored on its own (migration 122, P96).

    The KOL tab reads these, so a KOL sale shows without the order export; when the export holds
    the same order (``order_ref`` is the same keyed hash), its line supplies the real fees and the
    two are never counted twice. Only the creator's PUBLIC handle is kept, never a buyer."""

    __tablename__ = "affiliate_lines"
    __table_args__ = (
        UniqueConstraint(
            "shop_id",
            "platform",
            "order_ref",
            "line_no",
            "item_id",
            "variation_id",
            name="uq_affiliate_lines_line",
        ),
        CheckConstraint(f"platform IN ({_in(PLATFORMS)})", name="ck_affiliate_lines_platform"),
        Index("ix_affiliate_lines_time", "shop_id", "platform", "ordered_at"),
        Index("ix_affiliate_lines_day", "shop_id", "platform", "day"),
        Index(
            "ix_affiliate_lines_kol",
            "shop_id",
            "kol_key",
            "ordered_at",
            postgresql_where=text("kol_key IS NOT NULL"),
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    shop_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("shops.id"))
    platform: Mapped[str] = mapped_column(String(16))
    order_ref: Mapped[str] = mapped_column(String(128))
    line_no: Mapped[int] = mapped_column(SmallInteger)
    item_id: Mapped[str] = mapped_column(String(64))
    #: Migration 134: was ``model_id`` (the Connector's wire field keeps that name).
    variation_id: Mapped[str] = mapped_column(String(32), default="", server_default="")
    price: Mapped[Decimal | None] = mapped_column(Numeric(18, 2), nullable=True)
    qty: Mapped[int | None] = mapped_column(Integer, nullable=True)
    order_value: Mapped[Decimal | None] = mapped_column(Numeric(18, 2), nullable=True)
    refund_amount: Mapped[Decimal | None] = mapped_column(Numeric(18, 2), nullable=True)
    commission: Mapped[Decimal | None] = mapped_column(Numeric(18, 2), nullable=True)
    valid: Mapped[bool | None] = mapped_column(Boolean, nullable=True)
    #: Migration 134: was ``order_status``. The report's own status text (a TikTok writer may
    #: store an :data:`ORDER_LINE_STATUSES` value); ``kol_affiliate.status_of`` reads both.
    status: Mapped[str | None] = mapped_column(String(64), nullable=True)
    ordered_at: Mapped[datetime] = mapped_column(ORDER_TIME)
    #: The GMT+7 calendar day of ``ordered_at``.
    day: Mapped[date] = mapped_column(Date, default=_day_default)
    completed_at: Mapped[datetime | None] = mapped_column(ORDER_TIME, nullable=True)
    conversion_at: Mapped[datetime | None] = mapped_column(ORDER_TIME, nullable=True)
    kol_key: Mapped[str | None] = mapped_column(String(16), nullable=True)
    kol_handle: Mapped[str | None] = mapped_column(String(120), nullable=True)
    affiliate_channel: Mapped[str | None] = mapped_column(String(64), nullable=True)
    affiliate_campaign_type: Mapped[str | None] = mapped_column(String(64), nullable=True)
    affiliate_mcn: Mapped[bool | None] = mapped_column(Boolean, nullable=True)
    source: Mapped[str] = mapped_column(String(16))
    #: Migration 134: the writer's precedence (``models.ingest.SOURCE_RANK``).
    source_rank: Mapped[int] = mapped_column(SmallInteger, default=0, server_default="0")
    source_version: Mapped[str] = mapped_column(String(64))
    raw_payload_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("ingest_raw_payloads.id"), nullable=True
    )
    created_at: Mapped[datetime] = mapped_column(UTC_TIME, server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(UTC_TIME, server_default=func.now())


class ShopeeOrderIncome(Base):
    """What the platform ACTUALLY charged and paid for one order (``order_settlements``; the
    Shopee income export, migration 119).

    One row per (shop, platform, ``order_ref``); ``order_ref`` is the same keyed hash as on
    ``order_lines``, so the two join on it. Every cost column is a POSITIVE amount the
    seller bore (a reversal is negative); ``payout`` is signed; ``net_shipping_cost`` is the
    shipping actually charged minus what Shopee, the buyer and PiShip paid back. NULL = the
    source did not state it (never 0). A per-order table, not columns on the lines: an income row
    exists for orders the order export may not hold, and an order's amounts are split across its
    lines by value only when the engine reads them.
    """

    __tablename__ = "order_settlements"
    __table_args__ = (
        UniqueConstraint("shop_id", "platform", "order_ref", name="uq_order_settlements_key"),
        CheckConstraint(f"platform IN ({_in(PLATFORMS)})", name="ck_order_settlements_platform"),
        Index("ix_order_settlements_paid", "shop_id", "paid_on"),
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    shop_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("shops.id"))
    platform: Mapped[str] = mapped_column(String(16))
    order_ref: Mapped[str] = mapped_column(String(128))
    ordered_on: Mapped[date | None] = mapped_column(Date, nullable=True)
    paid_on: Mapped[date | None] = mapped_column(Date, nullable=True)
    payout: Mapped[Decimal | None] = mapped_column(Numeric(18, 2), nullable=True)
    product_price: Mapped[Decimal | None] = mapped_column(Numeric(18, 2), nullable=True)
    refund_amount: Mapped[Decimal | None] = mapped_column(Numeric(18, 2), nullable=True)
    fee_fixed: Mapped[Decimal | None] = mapped_column(Numeric(18, 2), nullable=True)
    #: Phí Dịch Vụ as stated: it INCLUDES ``fee_infra`` and ``fee_voucher_xtra``.
    fee_service: Mapped[Decimal | None] = mapped_column(Numeric(18, 2), nullable=True)
    fee_infra: Mapped[Decimal | None] = mapped_column(Numeric(18, 2), nullable=True)
    fee_voucher_xtra: Mapped[Decimal | None] = mapped_column(Numeric(18, 2), nullable=True)
    fee_payment: Mapped[Decimal | None] = mapped_column(Numeric(18, 2), nullable=True)
    fee_piship: Mapped[Decimal | None] = mapped_column(Numeric(18, 2), nullable=True)
    fee_nttd: Mapped[Decimal | None] = mapped_column(Numeric(18, 2), nullable=True)
    #: Migration 134: a settlement fee no named column holds (the TikTok mapper's other fees).
    fee_other: Mapped[Decimal | None] = mapped_column(Numeric(18, 2), nullable=True)
    affiliate_commission: Mapped[Decimal | None] = mapped_column(Numeric(18, 2), nullable=True)
    ship_actual_cost: Mapped[Decimal | None] = mapped_column(Numeric(18, 2), nullable=True)
    #: Migration 134: was ``ship_shopee_subsidy``.
    ship_platform_subsidy: Mapped[Decimal | None] = mapped_column(Numeric(18, 2), nullable=True)
    ship_buyer_paid: Mapped[Decimal | None] = mapped_column(Numeric(18, 2), nullable=True)
    ship_piship_refund: Mapped[Decimal | None] = mapped_column(Numeric(18, 2), nullable=True)
    #: A reference value of the export, not part of the payout.
    ship_seller_support: Mapped[Decimal | None] = mapped_column(Numeric(18, 2), nullable=True)
    net_shipping_cost: Mapped[Decimal | None] = mapped_column(Numeric(18, 2), nullable=True)
    return_ship_refund: Mapped[Decimal | None] = mapped_column(Numeric(18, 2), nullable=True)
    return_ship_failed: Mapped[Decimal | None] = mapped_column(Numeric(18, 2), nullable=True)
    lost_compensation: Mapped[Decimal | None] = mapped_column(Numeric(18, 2), nullable=True)
    vat_withheld: Mapped[Decimal | None] = mapped_column(Numeric(18, 2), nullable=True)
    pit_withheld: Mapped[Decimal | None] = mapped_column(Numeric(18, 2), nullable=True)
    seller_voucher_borne: Mapped[Decimal | None] = mapped_column(Numeric(18, 2), nullable=True)
    seller_coin_borne: Mapped[Decimal | None] = mapped_column(Numeric(18, 2), nullable=True)
    trade_in_bonus_seller: Mapped[Decimal | None] = mapped_column(Numeric(18, 2), nullable=True)
    #: A fraction, 0.06 for 6 %.
    transaction_fee_rate: Mapped[Decimal | None] = mapped_column(Numeric(8, 6), nullable=True)
    source: Mapped[str] = mapped_column(String(16))
    source_rank: Mapped[int] = mapped_column(SmallInteger)
    source_version: Mapped[str] = mapped_column(String(64))
    raw_payload_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("ingest_raw_payloads.id"), nullable=True
    )
    created_at: Mapped[datetime] = mapped_column(UTC_TIME, server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(UTC_TIME, server_default=func.now())


class PlatformFeeFormula(Base):
    """One version of a platform's fee policy for a category (public reference data)."""

    __tablename__ = "platform_fee_formulas"
    __table_args__ = (
        UniqueConstraint(
            "platform", "category_path", "effective_from", name="uq_platform_fee_formulas_key"
        ),
        CheckConstraint(
            f"platform IN ({_in(PLATFORMS)})", name="ck_platform_fee_formulas_platform"
        ),
        CheckConstraint(
            "effective_to IS NULL OR effective_to >= effective_from",
            name="ck_platform_fee_formulas_period",
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    platform: Mapped[str] = mapped_column(String(16))
    #: Category names from the root; ``[]`` is the platform-wide default.
    category_path: Mapped[list[str]] = mapped_column(JSONBType, default=list)
    effective_from: Mapped[date] = mapped_column(Date)
    effective_to: Mapped[date | None] = mapped_column(Date, nullable=True)
    #: A list of ``{code, kind: pct|fixed, base, rate|amount, cap}``.
    components: Mapped[list[dict[str, Any]]] = mapped_column(JSONBType, default=list)
    source_note: Mapped[str | None] = mapped_column(Text, nullable=True)
    #: A plain staff uuid, not a foreign key into an Ops-only table (as 109).
    created_by: Mapped[uuid.UUID | None] = mapped_column(nullable=True)
    created_at: Mapped[datetime] = mapped_column(server_default=func.now())


class ShopHealthDaily(Base):
    """One Seller Centre account-health metric as the Connector read it (append-only: every
    capture is a row, the latest ``captured_at`` per day and metric is the reading).
    ``metric_id`` is ``''`` on the day's overview row (failed count, penalty points, rating)."""

    __tablename__ = "shop_health_daily"
    __table_args__ = (
        UniqueConstraint(
            "shop_id",
            "platform",
            "day",
            "metric_id",
            "captured_at",
            name="uq_shop_health_daily_key",
        ),
        CheckConstraint(f"platform IN ({_in(PLATFORMS)})", name="ck_shop_health_daily_platform"),
        Index("ix_shop_health_daily_day", "shop_id", "platform", "day"),
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    shop_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("shops.id"))
    platform: Mapped[str] = mapped_column(String(16))
    day: Mapped[date] = mapped_column(Date)
    metric_id: Mapped[str] = mapped_column(String(32), default="", server_default="")
    captured_at: Mapped[datetime] = mapped_column()
    label: Mapped[str | None] = mapped_column(String(255), nullable=True)
    display_value: Mapped[str | None] = mapped_column(String(64), nullable=True)
    value: Mapped[Decimal | None] = mapped_column(Numeric(18, 4), nullable=True)
    target_display: Mapped[str | None] = mapped_column(String(64), nullable=True)
    target: Mapped[Decimal | None] = mapped_column(Numeric(18, 4), nullable=True)
    compare_result: Mapped[str | None] = mapped_column(String(64), nullable=True)
    passed: Mapped[bool | None] = mapped_column(Boolean, nullable=True)
    metric_tag: Mapped[str | None] = mapped_column(String(64), nullable=True)
    failed_metric_count: Mapped[int | None] = mapped_column(Integer, nullable=True)
    penalty_point: Mapped[int | None] = mapped_column(Integer, nullable=True)
    performance_rating: Mapped[str | None] = mapped_column(String(64), nullable=True)
    source: Mapped[str] = mapped_column(String(16))
    source_rank: Mapped[int] = mapped_column(SmallInteger)
    source_version: Mapped[str] = mapped_column(String(64))
    raw_payload_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("ingest_raw_payloads.id"), nullable=True
    )
    created_at: Mapped[datetime] = mapped_column(server_default=func.now())


class AdsChangeLog(Base):
    """One line of an ad campaign's change history (``ops_log_*``): budget changes, product
    changes, Shopee's own optimiser. Append-only; a re-read of an overlapping window inserts
    nothing new (same key). Times are Seller Centre's wall clock (GMT+7), naive."""

    __tablename__ = "ads_change_log"
    __table_args__ = (
        UniqueConstraint(
            "shop_id",
            "platform",
            "campaign_id",
            "item_id",
            "occurred_at",
            "event_type",
            "ordinal",
            name="uq_ads_change_log_key",
        ),
        CheckConstraint(f"platform IN ({_in(PLATFORMS)})", name="ck_ads_change_log_platform"),
        CheckConstraint("actor_kind IN ('system', 'user')", name="ck_ads_change_log_actor_kind"),
        Index("ix_ads_change_log_time", "shop_id", "platform", "occurred_at"),
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    shop_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("shops.id"))
    platform: Mapped[str] = mapped_column(String(16))
    campaign_id: Mapped[str] = mapped_column(String(32))
    #: ``''`` for a campaign-level log (a NULL would defeat the unique key).
    item_id: Mapped[str] = mapped_column(String(64), default="", server_default="")
    occurred_at: Mapped[datetime] = mapped_column()
    actor_kind: Mapped[str] = mapped_column(String(8))
    actor: Mapped[str | None] = mapped_column(String(120), nullable=True)
    surface: Mapped[str | None] = mapped_column(String(64), nullable=True)
    event_type: Mapped[str] = mapped_column(String(120))
    detail: Mapped[str | None] = mapped_column(String(500), nullable=True)
    budget_from: Mapped[Decimal | None] = mapped_column(Numeric(18, 2), nullable=True)
    budget_to: Mapped[Decimal | None] = mapped_column(Numeric(18, 2), nullable=True)
    products_from: Mapped[int | None] = mapped_column(Integer, nullable=True)
    products_to: Mapped[int | None] = mapped_column(Integer, nullable=True)
    ordinal: Mapped[int] = mapped_column(SmallInteger, default=0, server_default="0")
    source: Mapped[str] = mapped_column(String(16))
    source_version: Mapped[str] = mapped_column(String(64))
    raw_payload_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("ingest_raw_payloads.id"), nullable=True
    )
    created_at: Mapped[datetime] = mapped_column(server_default=func.now())


class AdCampaignPurpose(Base):
    """What an ad campaign is for. Append-only: the latest ``set_at`` per campaign wins."""

    __tablename__ = "ad_campaign_purposes"
    __table_args__ = (
        UniqueConstraint(
            "shop_id", "platform", "campaign_key", "set_at", name="uq_ad_campaign_purposes_key"
        ),
        CheckConstraint(f"platform IN ({_in(PLATFORMS)})", name="ck_ad_campaign_purposes_platform"),
        CheckConstraint(f"purpose IN ({_in(AD_PURPOSES)})", name="ck_ad_campaign_purposes_purpose"),
        CheckConstraint(f"set_by IN ({_in(SET_BY)})", name="ck_ad_campaign_purposes_set_by"),
        CheckConstraint(
            "purpose <> 'ra_mat' OR (budget_cap_daily IS NOT NULL AND ends_on IS NOT NULL)",
            name="ck_ad_campaign_purposes_launch_capped",
        ),
        Index(
            "ix_ad_campaign_purposes_latest",
            "shop_id",
            "platform",
            "campaign_key",
            desc("set_at"),
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    shop_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("shops.id"))
    platform: Mapped[str] = mapped_column(String(16))
    campaign_key: Mapped[str] = mapped_column(String(128))
    purpose: Mapped[str] = mapped_column(String(16))
    budget_cap_daily: Mapped[Decimal | None] = mapped_column(Numeric(18, 2), nullable=True)
    ends_on: Mapped[date | None] = mapped_column(Date, nullable=True)
    set_by: Mapped[str] = mapped_column(String(10))
    set_by_user_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id"), nullable=True)
    set_at: Mapped[datetime] = mapped_column()


__all__ = [
    "AD_PURPOSES",
    "FEE_COMPONENT_KINDS",
    "ITEM_LEVEL_VARIATION",
    "ORDER_LINE_STATUSES",
    "ORDER_TIME",
    "PROMO_KINDS",
    "UTC_TIME",
    "VN_TZ",
    "AdCampaignPurpose",
    "AdsChangeLog",
    "CanonicalTime",
    "PlatformFeeFormula",
    "PlatformItemSnapshot",
    "ProductImageAsset",
    "ShopHealthDaily",
    "ShopeeAffiliateLine",
    "ShopeeOrderIncome",
    "ShopeeOrderLine",
    "as_vn",
    "vn_day",
]
