"""L3 gold windows and baselines (ETL-B18, migration 162; design note §11c).

Two tenant-direct tables (``shop_id``, RLS by ``app_current_shop_id()``; ``juli_app`` SELECT,
INSERT, UPDATE, DELETE, as the gold day tables since migration 156). One writer each: the
windows step of the per-shop chain (``jobs/metric_windows``) through
``repositories/metric_windows``.

- ``metric_windows``: one row per (shop, item or NULL = the shop, window 7 / 30 / 90, end day):
  the additive sums of the window's gold day rows (``services.metrics.window_sum.WINDOW_FIELDS``;
  NULL = no day of the window states it, never 0) and ``days_with_data``. ETL-B3 (migration
  168): a product's ``ads_gmv`` / ``ads_gmv_direct`` are Shopee's per-product ads GMV on the
  PLACED basis (B9), and ``affiliate_gmv`` / ``affiliate_orders`` come from the channel tables;
  each is NULL unless every order day of the window states it (``jobs/metric_windows``). Ratios
  (CTR, CTOR, AOV, margins, ROAS) are never stored: they are evaluated at read from the sums.
- ``metric_baselines``: one row per (shop, item, window, end day, engine metric): the baseline,
  σ, floor (funnel) or ceiling (cost) and the rolling windows used, from the engine's own
  ``bottleneck_engine.floors.floor_of`` (D662 2). A thin metric keeps its row with NULLs.

Gold basis: ``order_type = 'confirmed'`` only (the one order type the gold tables hold, and what
the screens read, ``shopee_analytics.stored.ORDER_TYPE``); there is no ``order_type`` column. A
placed-order basis would be a later migration.

Keys: a UNIQUE index on (shop_id, window_days, end_day, item_id[, metric]) serves the one
indexed lookup per (shop, window, end day); a partial UNIQUE index keeps one shop row (item_id
NULL never collides in a plain unique index), as ``source_metrics_daily`` does.

Not imported by ``models/__init__`` (level X must not import an L3 module: the layers ratchet);
``repositories/metric_windows`` imports it, which maps it before any read or write.
"""

from __future__ import annotations

import uuid
from datetime import date, datetime
from decimal import Decimal

from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    Date,
    DateTime,
    Float,
    ForeignKey,
    Index,
    Integer,
    Numeric,
    SmallInteger,
    String,
    func,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column

from juli_backend.orm_base import Base

WINDOW_SIZES: tuple[int, ...] = (7, 30, 90)
BASELINE_KINDS: tuple[str, ...] = ("floor", "ceiling")
_MONEY = Numeric(18, 2)


class MetricWindow(Base):
    __tablename__ = "metric_windows"
    __table_args__ = (
        CheckConstraint("window_days IN (7, 30, 90)", name="ck_metric_windows_window_days"),
        Index(
            "uq_metric_windows_key",
            "shop_id",
            "window_days",
            "end_day",
            "item_id",
            unique=True,
        ),
        Index(
            "uq_metric_windows_shop",
            "shop_id",
            "window_days",
            "end_day",
            unique=True,
            postgresql_where=text("item_id IS NULL"),
            sqlite_where=text("item_id IS NULL"),
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    shop_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("shops.id"))
    #: NULL = the shop's row
    item_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    window_days: Mapped[int] = mapped_column(SmallInteger)
    end_day: Mapped[date] = mapped_column(Date)
    days_with_data: Mapped[int] = mapped_column(Integer, default=0)
    #: the window starts before the item's (or the shop's) first gold day with order data: a
    #: partial window, never a baseline window (``bottleneck_engine.adapters``)
    partial: Mapped[bool] = mapped_column(Boolean, default=False, server_default="false")
    views: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    clicks: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    orders: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    gmv: Mapped[Decimal | None] = mapped_column(_MONEY, nullable=True)
    ads_spend: Mapped[Decimal | None] = mapped_column(_MONEY, nullable=True)
    ads_gmv: Mapped[Decimal | None] = mapped_column(_MONEY, nullable=True)
    ads_gmv_direct: Mapped[Decimal | None] = mapped_column(_MONEY, nullable=True)
    net_revenue: Mapped[Decimal | None] = mapped_column(_MONEY, nullable=True)
    net_revenue_known: Mapped[Decimal | None] = mapped_column(_MONEY, nullable=True)
    buyer_paid_known: Mapped[Decimal | None] = mapped_column(_MONEY, nullable=True)
    cogs: Mapped[Decimal | None] = mapped_column(_MONEY, nullable=True)
    packaging: Mapped[Decimal | None] = mapped_column(_MONEY, nullable=True)
    fees: Mapped[Decimal | None] = mapped_column(_MONEY, nullable=True)
    shipping_net: Mapped[Decimal | None] = mapped_column(_MONEY, nullable=True)
    affiliate_commission: Mapped[Decimal | None] = mapped_column(_MONEY, nullable=True)
    offer_promo: Mapped[Decimal | None] = mapped_column(_MONEY, nullable=True)
    offer_voucher: Mapped[Decimal | None] = mapped_column(_MONEY, nullable=True)
    offer_combo: Mapped[Decimal | None] = mapped_column(_MONEY, nullable=True)
    other_marketing: Mapped[Decimal | None] = mapped_column(_MONEY, nullable=True)
    profit: Mapped[Decimal | None] = mapped_column(_MONEY, nullable=True)
    known_cost_gmv: Mapped[Decimal | None] = mapped_column(_MONEY, nullable=True)
    #: ETL-B3 (migration 168): the affiliate channel's GMV and đơn from the channel tables; NULL
    #: = a day of the window with order data has no channel row (unknown, never 0)
    affiliate_gmv: Mapped[Decimal | None] = mapped_column(_MONEY, nullable=True)
    affiliate_orders: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    derivation_version: Mapped[str | None] = mapped_column(String(32), nullable=True)
    built_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class MetricBaseline(Base):
    __tablename__ = "metric_baselines"
    __table_args__ = (
        CheckConstraint("window_days IN (7, 30, 90)", name="ck_metric_baselines_window_days"),
        CheckConstraint("kind IN ('floor', 'ceiling')", name="ck_metric_baselines_kind"),
        Index(
            "uq_metric_baselines_key",
            "shop_id",
            "window_days",
            "end_day",
            "item_id",
            "metric",
            unique=True,
        ),
        Index(
            "uq_metric_baselines_shop",
            "shop_id",
            "window_days",
            "end_day",
            "metric",
            unique=True,
            postgresql_where=text("item_id IS NULL"),
            sqlite_where=text("item_id IS NULL"),
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    shop_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("shops.id"))
    item_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    window_days: Mapped[int] = mapped_column(SmallInteger)
    end_day: Mapped[date] = mapped_column(Date)
    #: the engine metric (``bottleneck_engine.floors.FUNNEL`` / ``COST_RATIO`` keys)
    metric: Mapped[str] = mapped_column(String(24))
    kind: Mapped[str] = mapped_column(String(8))
    baseline: Mapped[float | None] = mapped_column(Float, nullable=True)
    sigma: Mapped[float | None] = mapped_column(Float, nullable=True)
    #: the floor (funnel) or ceiling (cost); NULL = thin (fewer than 6 known windows)
    bound: Mapped[float | None] = mapped_column(Float, nullable=True)
    windows_used: Mapped[int] = mapped_column(Integer, default=0)
    #: baseline windows left out because they are partial (start of the item's history)
    partial_windows: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    #: the current window is partial (then every baseline window before it is too)
    current_partial: Mapped[bool] = mapped_column(Boolean, default=False, server_default="false")
    built_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


__all__ = ["BASELINE_KINDS", "WINDOW_SIZES", "MetricBaseline", "MetricWindow"]
