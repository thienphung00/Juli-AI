"""R0 silver tables (D467, D468, migration 154): what the Connector sends below item level.

Silver (GLOSSARY "silver"): cleaned, typed per-shop per-day rows, never aggregated. Every table
carries ``shop_id``, ``business_id`` (the shop's business when known, ``shops.business_id``) and
``platform``, and is tenant-direct (RLS ``shop_id = app_current_shop_id()``).

- ``sku_metrics_daily``: one SKU-day (GLOSSARY "SKU-day"): one variation (Shopee ``model``) x one
  GMT+7 day from the Data Center product call's ``models[]``. Shopee gives no orders and no
  traffic below item level (D465): there is no orders, clicks or impressions column. A value
  Shopee did not send is NULL, never 0.
- ``ads_keyword_metrics_daily``: one DVHT Shop+ keyword x one finished day (the ads report read
  per day, never a window spread over days). ``ads_keyword_period`` (window totals) is unchanged.
- ``ads_keyword_settings``: a keyword's newest settings snapshot (bid, match type, state), with
  the ``captured_at`` of the capture that showed it.

``match_type`` is ``''`` when the report names none, so the unique key holds (NULLs never
conflict). A newer capture of the same key replaces the stored row (later post wins).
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
    Numeric,
    SmallInteger,
    String,
    UniqueConstraint,
    func,
)
from sqlalchemy.orm import Mapped, mapped_column

from juli_backend.models.ingest import JSONBType
from juli_backend.orm_base import Base

_MONEY = Numeric(18, 2)
_COUNT = Numeric(18, 4)
_RATE = Numeric(10, 8)
_PLATFORMS = "platform IN ('shopee', 'tiktok')"


class _Silver:
    """The columns every R0 silver row carries: tenant, business, platform and provenance."""

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    shop_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("shops.id"))
    business_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("businesses.id"), nullable=True
    )
    platform: Mapped[str] = mapped_column(String(16))
    source: Mapped[str] = mapped_column(String(16))
    source_rank: Mapped[int] = mapped_column(SmallInteger)
    source_version: Mapped[str] = mapped_column(String(64))
    raw_payload_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("ingest_raw_payloads.id"), nullable=True
    )
    captured_at: Mapped[datetime] = mapped_column()
    created_at: Mapped[datetime] = mapped_column(server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(server_default=func.now())


class SkuMetricsDaily(_Silver, Base):
    __tablename__ = "sku_metrics_daily"
    __table_args__ = (
        UniqueConstraint(
            "shop_id", "platform", "day", "item_id", "model_id", name="uq_sku_metrics_daily_key"
        ),
        CheckConstraint(_PLATFORMS, name="ck_sku_metrics_daily_platform"),
        Index("ix_sku_metrics_daily_item", "shop_id", "item_id", "day"),
        {
            "comment": "silver grain: one shop x SKU (variation) x GMT+7 day; no orders or "
            "clicks below item level (D465); NULL = not sent"
        },
    )

    day: Mapped[date] = mapped_column(Date)
    item_id: Mapped[str] = mapped_column(String(64))
    model_id: Mapped[str] = mapped_column(String(64))
    model_name: Mapped[str | None] = mapped_column(String(255), nullable=True)
    status: Mapped[str | None] = mapped_column(String(32), nullable=True)
    add_to_cart_units: Mapped[Decimal | None] = mapped_column(_COUNT, nullable=True)
    add_to_cart_buyers: Mapped[Decimal | None] = mapped_column(_COUNT, nullable=True)
    placed_sales: Mapped[Decimal | None] = mapped_column(_MONEY, nullable=True)
    placed_units: Mapped[Decimal | None] = mapped_column(_COUNT, nullable=True)
    placed_buyers: Mapped[Decimal | None] = mapped_column(_COUNT, nullable=True)
    paid_sales: Mapped[Decimal | None] = mapped_column(_MONEY, nullable=True)
    paid_units: Mapped[Decimal | None] = mapped_column(_COUNT, nullable=True)
    paid_buyers: Mapped[Decimal | None] = mapped_column(_COUNT, nullable=True)
    confirmed_sales: Mapped[Decimal | None] = mapped_column(_MONEY, nullable=True)
    confirmed_units: Mapped[Decimal | None] = mapped_column(_COUNT, nullable=True)
    confirmed_buyers: Mapped[Decimal | None] = mapped_column(_COUNT, nullable=True)
    paid_sales_per_buyers: Mapped[Decimal | None] = mapped_column(_MONEY, nullable=True)
    placed_to_paid_buyers_rate: Mapped[Decimal | None] = mapped_column(_RATE, nullable=True)
    placed_to_confirmed_buyers_rate: Mapped[Decimal | None] = mapped_column(_RATE, nullable=True)
    #: the numbers Shopee sends beside the fields above (repeat-order rates and days)
    extra: Mapped[dict[str, Any]] = mapped_column(JSONBType, default=dict)


class AdsKeywordMetricsDaily(_Silver, Base):
    __tablename__ = "ads_keyword_metrics_daily"
    __table_args__ = (
        UniqueConstraint(
            "shop_id",
            "platform",
            "day",
            "campaign_id",
            "keyword",
            "match_type",
            name="uq_ads_keyword_metrics_daily_key",
        ),
        CheckConstraint(_PLATFORMS, name="ck_ads_keyword_metrics_daily_platform"),
        Index("ix_ads_keyword_metrics_daily_day", "shop_id", "day"),
        {"comment": "silver grain: one shop x DVHT Shop+ keyword x finished day"},
    )

    day: Mapped[date] = mapped_column(Date)
    campaign_id: Mapped[str] = mapped_column(String(64))
    keyword: Mapped[str] = mapped_column(String(255))
    match_type: Mapped[str] = mapped_column(String(32), default="", server_default="")
    impressions: Mapped[Decimal | None] = mapped_column(_COUNT, nullable=True)
    clicks: Mapped[Decimal | None] = mapped_column(_COUNT, nullable=True)
    cost: Mapped[Decimal | None] = mapped_column(_MONEY, nullable=True)
    broad_gmv: Mapped[Decimal | None] = mapped_column(_MONEY, nullable=True)
    broad_orders: Mapped[Decimal | None] = mapped_column(_COUNT, nullable=True)
    direct_gmv: Mapped[Decimal | None] = mapped_column(_MONEY, nullable=True)
    direct_orders: Mapped[Decimal | None] = mapped_column(_COUNT, nullable=True)


class AdsKeywordSetting(_Silver, Base):
    __tablename__ = "ads_keyword_settings"
    __table_args__ = (
        UniqueConstraint(
            "shop_id",
            "platform",
            "campaign_id",
            "keyword",
            "match_type",
            name="uq_ads_keyword_settings_key",
        ),
        CheckConstraint(_PLATFORMS, name="ck_ads_keyword_settings_platform"),
        {"comment": "silver grain: one shop x keyword, the newest settings snapshot"},
    )

    campaign_id: Mapped[str] = mapped_column(String(64))
    keyword: Mapped[str] = mapped_column(String(255))
    match_type: Mapped[str] = mapped_column(String(32), default="", server_default="")
    bid_price: Mapped[Decimal | None] = mapped_column(_MONEY, nullable=True)
    recommended_price: Mapped[Decimal | None] = mapped_column(_MONEY, nullable=True)
    keyword_state: Mapped[str | None] = mapped_column(String(32), nullable=True)
