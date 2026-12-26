"""ETL-G4 agent tables: five L3 day tables Chat reads by key (migration 170; D693, D467, D500).

Built from the shop's order lines on the PRODUCT basis (D693 Q3, D672 "kept paid lines": the
profit engine's kept lines, ``facts.order_status.counts_in_product_sales``), one row set per shop
and day, so any window is a sum of day rows (D467 (4), D468 (b)). Ratios (AOV per band, price per
pack unit) are never stored: they are evaluated at read (D500).

- ``basket_mix_daily``: what one order holds (sorted ``item:variation×qty`` key) per channel.
- ``order_value_bands_daily``: orders by order value in 50 000 VND steps, the shop (item_id NULL)
  and each product (that product's own lines' value in the order), with multi-product orders.
- ``product_pairs_daily``: two products bought in the same order (item_a < item_b).
- ``sales_by_hour_daily``: orders, units, GMV per GMT+7 hour of ``ordered_at`` and channel.
- ``pack_prices_daily``: per variation, units and pack units (the seller's pack rule, else the
  line name, else single; unknown = NULL pack, counted, D488 / Q9).

Channel (D693 Q4): Shopee ``affiliate`` -> ``ttlk``, else ``other``; TikTok ``unknown``.

Every table is tenant-direct (``shop_id``, RLS by ``app_current_shop_id()``; ``juli_app`` SELECT,
INSERT, DELETE: the one writer replaces a day's rows) and carries ``business_id`` and
``platform`` (repo-split rule 5, D467). One writer: ``domains/agent_tables`` (module metrics).
The ``comment`` of each table is the migration's ``COMMENT ON TABLE`` text (autogenerate compares
comments).
"""

from __future__ import annotations

import uuid
from datetime import date, datetime
from decimal import Decimal

from sqlalchemy import (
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
    func,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column

from juli_backend.orm_base import Base

CHANNELS: tuple[str, ...] = ("ttlk", "other", "unknown")
PACK_SOURCES: tuple[str, ...] = ("seller", "name", "single", "unknown")
_MONEY = Numeric(18, 2)
_PLATFORM_CHECK = "platform IN ('shopee', 'tiktok')"
_CHANNEL_CHECK = "channel IN ('ttlk', 'other', 'unknown')"

BASKET_MIX_COMMENT = "grain: shop_id x day x basket_key x channel; product basis (ETL-G4)"
ORDER_VALUE_BANDS_COMMENT = (
    "grain: shop_id x day x item_id (NULL = shop) x band_floor (50k VND); product basis (ETL-G4)"
)
PRODUCT_PAIRS_COMMENT = "grain: shop_id x day x item_a x item_b (item_a < item_b); product basis"
SALES_BY_HOUR_COMMENT = (
    "grain: shop_id x day x item_id (NULL = shop) x hour (GMT+7) x channel; product basis"
)
PACK_PRICES_COMMENT = "grain: shop_id x day x item_id x variation_id; product basis (ETL-G4)"


class _Common:
    """The columns every agent table carries (rule 5, D467)."""

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    shop_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("shops.id"))
    #: the shop's business at write time; NULL while the shop has none (as campaign_metrics_daily)
    business_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("businesses.id"), nullable=True
    )
    platform: Mapped[str] = mapped_column(String(16))
    day: Mapped[date] = mapped_column(Date)
    derivation_version: Mapped[str | None] = mapped_column(String(32), nullable=True)
    built_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class BasketMixDaily(_Common, Base):
    __tablename__ = "basket_mix_daily"
    __table_args__ = (
        CheckConstraint(_PLATFORM_CHECK, name="ck_basket_mix_daily_platform"),
        CheckConstraint(_CHANNEL_CHECK, name="ck_basket_mix_daily_channel"),
        Index("uq_basket_mix_daily_key", "shop_id", "day", "basket_key", "channel", unique=True),
        {"comment": BASKET_MIX_COMMENT},
    )

    #: the order's lines as sorted ``item:variation×qty`` joined by ``+``
    basket_key: Mapped[str] = mapped_column(Text)
    channel: Mapped[str] = mapped_column(String(8))
    orders: Mapped[int] = mapped_column(Integer)
    units: Mapped[int] = mapped_column(Integer)
    #: NULL when a line's pack is unknown (D488, Q9)
    pack_units: Mapped[int | None] = mapped_column(Integer, nullable=True)
    gmv: Mapped[Decimal] = mapped_column(_MONEY)
    #: distinct products in the basket
    products: Mapped[int] = mapped_column(SmallInteger)


class OrderValueBandDaily(_Common, Base):
    __tablename__ = "order_value_bands_daily"
    __table_args__ = (
        CheckConstraint(_PLATFORM_CHECK, name="ck_order_value_bands_daily_platform"),
        Index(
            "uq_order_value_bands_daily_key",
            "shop_id",
            "day",
            "item_id",
            "band_floor",
            unique=True,
        ),
        Index(
            "uq_order_value_bands_daily_shop",
            "shop_id",
            "day",
            "band_floor",
            unique=True,
            postgresql_where=text("item_id IS NULL"),
            sqlite_where=text("item_id IS NULL"),
        ),
        {"comment": ORDER_VALUE_BANDS_COMMENT},
    )

    #: NULL = the shop's band (the whole order's value)
    item_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    band_floor: Mapped[int] = mapped_column(Integer)
    orders: Mapped[int] = mapped_column(Integer)
    #: orders holding >= 2 distinct products
    multi_product_orders: Mapped[int] = mapped_column(Integer)
    gmv: Mapped[Decimal] = mapped_column(_MONEY)


class ProductPairDaily(_Common, Base):
    __tablename__ = "product_pairs_daily"
    __table_args__ = (
        CheckConstraint(_PLATFORM_CHECK, name="ck_product_pairs_daily_platform"),
        CheckConstraint("item_a < item_b", name="ck_product_pairs_daily_order"),
        Index("uq_product_pairs_daily_key", "shop_id", "day", "item_a", "item_b", unique=True),
        {"comment": PRODUCT_PAIRS_COMMENT},
    )

    item_a: Mapped[str] = mapped_column(String(64))
    item_b: Mapped[str] = mapped_column(String(64))
    orders: Mapped[int] = mapped_column(Integer)
    #: the value of the two products' own lines in those orders
    gmv: Mapped[Decimal] = mapped_column(_MONEY)


class SalesByHourDaily(_Common, Base):
    __tablename__ = "sales_by_hour_daily"
    __table_args__ = (
        CheckConstraint(_PLATFORM_CHECK, name="ck_sales_by_hour_daily_platform"),
        CheckConstraint(_CHANNEL_CHECK, name="ck_sales_by_hour_daily_channel"),
        CheckConstraint("hour BETWEEN 0 AND 23", name="ck_sales_by_hour_daily_hour"),
        Index(
            "uq_sales_by_hour_daily_key",
            "shop_id",
            "day",
            "item_id",
            "hour",
            "channel",
            unique=True,
        ),
        Index(
            "uq_sales_by_hour_daily_shop",
            "shop_id",
            "day",
            "hour",
            "channel",
            unique=True,
            postgresql_where=text("item_id IS NULL"),
            sqlite_where=text("item_id IS NULL"),
        ),
        {"comment": SALES_BY_HOUR_COMMENT},
    )

    #: NULL = the shop
    item_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    #: GMT+7 hour of ``ordered_at``
    hour: Mapped[int] = mapped_column(SmallInteger)
    channel: Mapped[str] = mapped_column(String(8))
    orders: Mapped[int] = mapped_column(Integer)
    units: Mapped[int] = mapped_column(Integer)
    gmv: Mapped[Decimal] = mapped_column(_MONEY)


class PackPriceDaily(_Common, Base):
    __tablename__ = "pack_prices_daily"
    __table_args__ = (
        CheckConstraint(_PLATFORM_CHECK, name="ck_pack_prices_daily_platform"),
        CheckConstraint(
            "pack_source IN ('seller', 'name', 'single', 'unknown')",
            name="ck_pack_prices_daily_pack_source",
        ),
        Index(
            "uq_pack_prices_daily_key",
            "shop_id",
            "day",
            "item_id",
            "variation_id",
            unique=True,
        ),
        {"comment": PACK_PRICES_COMMENT},
    )

    item_id: Mapped[str] = mapped_column(String(64))
    #: ``''`` = an item-level line (as ``order_lines.variation_id``)
    variation_id: Mapped[str] = mapped_column(String(64))
    orders: Mapped[int] = mapped_column(Integer)
    units: Mapped[int] = mapped_column(Integer)
    #: single items per sold unit; NULL = unknown (D488)
    pack_count: Mapped[int | None] = mapped_column(SmallInteger, nullable=True)
    pack_source: Mapped[str] = mapped_column(String(8))
    #: units x pack_count; NULL = unknown
    pack_units: Mapped[int | None] = mapped_column(Integer, nullable=True)
    gmv: Mapped[Decimal] = mapped_column(_MONEY)


AGENT_TABLE_MODELS: tuple[type[Base], ...] = (
    BasketMixDaily,
    OrderValueBandDaily,
    ProductPairDaily,
    SalesByHourDaily,
    PackPriceDaily,
)

__all__ = [
    "AGENT_TABLE_MODELS",
    "CHANNELS",
    "PACK_SOURCES",
    "BasketMixDaily",
    "OrderValueBandDaily",
    "PackPriceDaily",
    "ProductPairDaily",
    "SalesByHourDaily",
]
