"""The stored bottleneck engine result: ``bottleneck_signals`` (ETL-B4, migration 172).

Spec G-1217-bottleneck-engine v3 §6 (storage table "signals"): one row per engine ``Signal`` or
``Skipped`` of one (shop, window 7 / 30 / 90, end day), keyed by the card key (level, item,
metric). The row holds what ``bottleneck_engine.run_engine`` returned, nothing a reader
recomputes (G-ONE-CALC): card sync, Phân tích, the builder and Chat read the same row (ETL-B5,
ETL-B20).

- ``status`` ``signal`` (``rank`` = the engine's one ranked list, 1 = first) or ``skipped``
  (``skip_reason``; every figure NULL), so a reader can say "not enough data" instead of
  "normal".
- Figures are the engine's floats, stored as double precision (as ``metric_baselines`` stores the
  engine's floor and σ); NULL = unknown, never 0.
- ``stale``: three-valued. ``true`` / ``false`` = the chain's ``data_check`` judged the shop at
  write time (Shopee); NULL = not checked (TikTok today, and the deploy backfill's older days).
- ``engine_version`` (``bottleneck_engine.ENGINE_VERSION``) stamps the rows: the deploy backfill
  rewrites an end day whose rows another engine version wrote.
- ``item_id`` is ``''`` for the shop level (NOT NULL keeps one plain unique key).

Tenant-direct (``shop_id``, RLS by ``app_current_shop_id()``; ``juli_app`` SELECT, INSERT,
DELETE: no UPDATE). One writer: ``repositories/bottleneck_signals`` (DELETE + INSERT of one
shop, window and end day), called by ``jobs/bottleneck_signals`` only. Full history (D500): one
row set per end day, never purged. No ``business_id``: ``metric_windows``, which it is computed
from, carries none (DEBT-metric-windows-business-id covers both).
"""

from __future__ import annotations

import uuid
from datetime import date, datetime
from typing import Any

from sqlalchemy import (
    JSON,
    Boolean,
    CheckConstraint,
    Date,
    DateTime,
    Float,
    ForeignKey,
    Index,
    Integer,
    SmallInteger,
    String,
    func,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from juli_backend.orm_base import Base

STATUS_SIGNAL = "signal"
STATUS_SKIPPED = "skipped"
#: the shop level's ``item_id`` (the engine's ``CardKey.item_id`` ``None``)
SHOP_ITEM = ""
_JSONB = JSON().with_variant(JSONB(), "postgresql")


class BottleneckSignal(Base):
    __tablename__ = "bottleneck_signals"
    __table_args__ = (
        CheckConstraint("window_days IN (7, 30, 90)", name="ck_bottleneck_signals_window_days"),
        CheckConstraint("level IN ('shop', 'product')", name="ck_bottleneck_signals_level"),
        CheckConstraint(
            "(status = 'signal' AND skip_reason IS NULL) "
            "OR (status = 'skipped' AND skip_reason IS NOT NULL)",
            name="ck_bottleneck_signals_status",
        ),
        Index(
            "uq_bottleneck_signals_key",
            "shop_id",
            "window_days",
            "end_day",
            "level",
            "item_id",
            "metric",
            unique=True,
        ),
        Index("ix_bottleneck_signals_lookup", "shop_id", "window_days", "end_day"),
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    shop_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("shops.id"))
    platform: Mapped[str] = mapped_column(String(16))
    window_days: Mapped[int] = mapped_column(SmallInteger)
    end_day: Mapped[date] = mapped_column(Date)
    level: Mapped[str] = mapped_column(String(8))
    item_id: Mapped[str] = mapped_column(String(64), default=SHOP_ITEM, server_default="")
    metric: Mapped[str] = mapped_column(String(32))
    status: Mapped[str] = mapped_column(String(8))
    skip_reason: Mapped[str | None] = mapped_column(String(32), nullable=True)
    rank: Mapped[int | None] = mapped_column(Integer, nullable=True)
    kind: Mapped[str | None] = mapped_column(String(8), nullable=True)
    path: Mapped[str | None] = mapped_column(String(24), nullable=True)
    current: Mapped[float | None] = mapped_column(Float, nullable=True)
    reference: Mapped[float | None] = mapped_column(Float, nullable=True)
    bound: Mapped[float | None] = mapped_column(Float, nullable=True)
    sigma: Mapped[float | None] = mapped_column(Float, nullable=True)
    drop_pct: Mapped[float | None] = mapped_column(Float, nullable=True)
    delta_gmv: Mapped[float | None] = mapped_column(Float, nullable=True)
    delta_profit: Mapped[float | None] = mapped_column(Float, nullable=True)
    share_of_period_gmv: Mapped[float | None] = mapped_column(Float, nullable=True)
    explained_share: Mapped[float | None] = mapped_column(Float, nullable=True)
    strategies: Mapped[list[dict[str, Any]] | None] = mapped_column(_JSONB, nullable=True)
    hidden_strategies: Mapped[list[dict[str, Any]] | None] = mapped_column(_JSONB, nullable=True)
    notes: Mapped[list[str] | None] = mapped_column(_JSONB, nullable=True)
    engine_version: Mapped[str] = mapped_column(String(32))
    #: NULL = not checked (no ``data_check`` for the shop); never defaulted to false
    stale: Mapped[bool | None] = mapped_column(Boolean, nullable=True)
    computed_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )


__all__ = ["SHOP_ITEM", "STATUS_SIGNAL", "STATUS_SKIPPED", "BottleneckSignal"]
