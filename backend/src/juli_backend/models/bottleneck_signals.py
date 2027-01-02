"""The stored bottleneck engine result: ``bottleneck_signals`` (ETL-B4, migration 172).

Spec G-1217-bottleneck-engine v3 §6 (storage table "signals"): one row per engine ``Signal`` or
``Skipped`` of one (shop, window 7 / 30 / 90, end day), keyed by the card key (level, item,
metric). The row holds what ``bottleneck_engine.run_engine`` returned, nothing a reader
recomputes (G-ONE-CALC): card sync, Phân tích, the builder and Chat read the same row (ETL-B5,
ETL-B20).

- ``status`` ``signal`` (``rank`` = the engine's one ranked list, 1 = first), ``skipped``
  (``skip_reason``; every figure NULL), so a reader can say "not enough data" instead of
  "normal", or ``judged`` (the marker below).
- ``judged``: ONE marker row per written (shop, window, end day), key (``shop``, ``''``,
  :data:`JUDGED_METRIC`), every figure NULL. Only the marker = judged clear; no row at all = not
  judged (the step did not run). Written in the same DELETE + INSERT as the rest.
- Figures (rulings 2026-12-28): VND (``delta_gmv``, ``delta_profit``) ``numeric(18, 2)`` as money
  is elsewhere (``metric_windows``); the metric's own figures (``current``, ``reference``,
  ``bound``, ``sigma``: a count, a ratio or VND, by metric) ``numeric`` with no scale, so each
  holds the engine float's shortest decimal exactly whatever the metric; shares and percentages
  (``drop_pct``, ``share_of_period_gmv``, ``explained_share``) double precision. NULL = unknown,
  never 0.
- ``stale``: three-valued. ``true`` / ``false`` = the shop's own gold days judged it at write
  time (Shopee: the newest complete day is 2 or more days before yesterday VN,
  ``jobs/bottleneck_signals``);
  NULL = not checked (TikTok today, and the deploy backfill's older days).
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
from decimal import Decimal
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
    Numeric,
    SmallInteger,
    String,
    func,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from juli_backend.orm_base import Base

STATUS_SIGNAL = "signal"
STATUS_SKIPPED = "skipped"
STATUS_JUDGED = "judged"
#: the marker row's metric (its level is ``shop``, its item ``SHOP_ITEM``)
JUDGED_METRIC = "__judged__"
#: the shop level's ``item_id`` (the engine's ``CardKey.item_id`` ``None``)
SHOP_ITEM = ""
_JSONB = JSON().with_variant(JSONB(), "postgresql")


class BottleneckSignal(Base):
    __tablename__ = "bottleneck_signals"
    __table_args__ = (
        CheckConstraint("window_days IN (7, 30, 90)", name="ck_bottleneck_signals_window_days"),
        CheckConstraint("level IN ('shop', 'product')", name="ck_bottleneck_signals_level"),
        CheckConstraint(
            "status IN ('signal', 'skipped', 'judged')", name="ck_bottleneck_signals_status"
        ),
        CheckConstraint(
            "(status = 'skipped') = (skip_reason IS NOT NULL)",
            name="ck_bottleneck_signals_skip_reason",
        ),
        CheckConstraint(
            "(status = 'judged') = (level = 'shop' AND item_id = '' AND metric = '__judged__')",
            name="ck_bottleneck_signals_judged",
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
    current: Mapped[Decimal | None] = mapped_column(Numeric, nullable=True)
    reference: Mapped[Decimal | None] = mapped_column(Numeric, nullable=True)
    bound: Mapped[Decimal | None] = mapped_column(Numeric, nullable=True)
    sigma: Mapped[Decimal | None] = mapped_column(Numeric, nullable=True)
    drop_pct: Mapped[float | None] = mapped_column(Float, nullable=True)
    delta_gmv: Mapped[Decimal | None] = mapped_column(Numeric(18, 2), nullable=True)
    delta_profit: Mapped[Decimal | None] = mapped_column(Numeric(18, 2), nullable=True)
    share_of_period_gmv: Mapped[float | None] = mapped_column(Float, nullable=True)
    explained_share: Mapped[float | None] = mapped_column(Float, nullable=True)
    strategies: Mapped[list[dict[str, Any]] | None] = mapped_column(_JSONB, nullable=True)
    hidden_strategies: Mapped[list[dict[str, Any]] | None] = mapped_column(_JSONB, nullable=True)
    notes: Mapped[list[str] | None] = mapped_column(_JSONB, nullable=True)
    engine_version: Mapped[str] = mapped_column(String(32))
    #: NULL = not checked (not checked: TikTok, the backfill's days); never defaulted to false
    stale: Mapped[bool | None] = mapped_column(Boolean, nullable=True)
    computed_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )


__all__ = [
    "JUDGED_METRIC",
    "SHOP_ITEM",
    "STATUS_JUDGED",
    "STATUS_SIGNAL",
    "STATUS_SKIPPED",
    "BottleneckSignal",
]
