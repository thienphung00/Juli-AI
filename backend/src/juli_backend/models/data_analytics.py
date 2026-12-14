"""Module 3, Data and analytics tables.

Alerts, impact readings, backfill progress, KPI envelopes and the bronze raw payloads.

Split out of ``models/models.py`` (split Phase 2, P2-A1); ``models.models`` re-exports
every name, so existing imports keep working.
"""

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
    ForeignKey,
    Index,
    Integer,
    Numeric,
    String,
    Text,
    UniqueConstraint,
    func,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from juli_backend.orm_base import Base


class AlertConfig(Base):
    __tablename__ = "alert_configs"

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    shop_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("shops.id"), nullable=False)
    alert_type: Mapped[str] = mapped_column(String(50), nullable=False)
    channel: Mapped[str] = mapped_column(String(50), nullable=False)
    threshold_json: Mapped[str | None] = mapped_column(Text)
    is_active: Mapped[bool] = mapped_column(default=True)
    created_at: Mapped[datetime] = mapped_column(server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(server_default=func.now(), onupdate=func.now())

    history: Mapped[list["AlertHistory"]] = relationship(back_populates="alert_config")

    __table_args__ = (
        Index("ix_alert_configs_shop", "shop_id"),
        Index("ix_alert_configs_shop_type", "shop_id", "alert_type", unique=True),
    )


class AlertHistory(Base):
    __tablename__ = "alert_history"

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    shop_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("shops.id"), nullable=False)
    alert_config_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("alert_configs.id"), nullable=False
    )
    triggered_at: Mapped[datetime] = mapped_column(nullable=False)
    payload: Mapped[str | None] = mapped_column(Text)
    status: Mapped[str] = mapped_column(String(20), nullable=False)
    created_at: Mapped[datetime] = mapped_column(server_default=func.now())

    alert_config: Mapped["AlertConfig"] = relationship(back_populates="history")

    __table_args__ = (
        Index("ix_alert_history_shop", "shop_id"),
        Index("ix_alert_history_config", "alert_config_id"),
    )


class ImpactReading(Base):
    """Incremental-impact reading — control-adjusted pre/post per (execution, metric,
    kind) — ADR-077 decision 5, I9 (#1040).

    Source of truth for every impact reading computed by the daily impact-reader
    beat task: the four-metric business-impact aggregation and the eval pipeline
    need cross-run *queries* over this table, not JSON parsing of the legacy
    outcome envelope.

    ``run_id`` was a deliberate deferred constraint, not an oversight: ADR-077
    d.5 names ``run_id`` alongside ``tool_execution_id``, but the
    ``workflow_runs`` table (W3-A, ADR-073) did not exist when migration 033
    landed — P-IM "depends on nothing in the agent stack" per the wave
    handoff, so the column shipped as a plain nullable UUID with no foreign
    key. Migration 034 (#1117 / AGT-W3A) adds
    ``ForeignKeyConstraint(["run_id"], ["workflow_runs.id"])`` now that
    ``workflow_runs`` exists; no data is backfilled by that migration, and
    ``run_id`` stays nullable — legacy readings predate ``workflow_runs``.

    Numeric precision deliberately reuses the two scales
    ``AnalyticsPerformanceInterval`` already established rather than inventing a
    third: ``pre``/``post``/``expected``/``incremental`` carry the raw metric
    reading on the same money/count scale as ``gmv`` (``Numeric(18, 2)``);
    ``impact_pct`` is always a ratio (``incremental / expected``) regardless of
    which underlying metric produced it, so it uses the same rate scale as
    ``ctr``/``conversion_rate`` (``Numeric(10, 6)``).

    ``series_source`` (ADR-099 d.2, #1766) tracks whether the underlying series
    data is 'measured' (real data) or 'synthetic' (simulated data). A writer
    that omits provenance must FAIL, not silently default — hence no default
    is used, even transiently during the expand-contract migration.
    """

    __tablename__ = "impact_readings"

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    # FK added by migration 034 (#1117 / AGT-W3A) — see class docstring.
    run_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("workflow_runs.id"))
    tool_execution_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("tool_executions.id"), nullable=False
    )
    metric: Mapped[str] = mapped_column(String(50), nullable=False)
    kind: Mapped[str] = mapped_column(String(20), nullable=False)
    pre: Mapped[Decimal | None] = mapped_column(Numeric(18, 2))
    post: Mapped[Decimal | None] = mapped_column(Numeric(18, 2))
    expected: Mapped[Decimal | None] = mapped_column(Numeric(18, 2))
    incremental: Mapped[Decimal | None] = mapped_column(Numeric(18, 2))
    impact_pct: Mapped[Decimal | None] = mapped_column(Numeric(10, 6))
    confidence: Mapped[str] = mapped_column(String(20), nullable=False)
    # Chosen control set (IDs, correlations, windows) — required on every reading
    # for audit and placebo verification (ADR-077 d.3), not only on Cao/Trung
    # binh readings.
    control_set_json: Mapped[str] = mapped_column(Text, nullable=False, default="{}")
    computed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    # ADR-099 d.2: provenance of underlying series data — 'measured' (real) or
    # 'synthetic' (simulated). No default: a writer that omits provenance must FAIL.
    series_source: Mapped[str] = mapped_column(String(20), nullable=False)

    __table_args__ = (
        Index("ix_impact_readings_run_id", "run_id"),
        Index("ix_impact_readings_tool_execution", "tool_execution_id"),
        UniqueConstraint(
            "tool_execution_id",
            "metric",
            "kind",
            name="uq_impact_readings_execution_metric_kind",
        ),
        CheckConstraint(
            "kind IN ('preliminary', 'final')",
            name="ck_impact_readings_kind",
        ),
        CheckConstraint(
            "confidence IN ('cao', 'trung_binh', 'thap', 'suppressed', 'confounded')",
            name="ck_impact_readings_confidence",
        ),
        CheckConstraint(
            "series_source IN ('measured', 'synthetic')",
            name="ck_impact_readings_series_source",
        ),
    )


class AnalyticsBackfillPartition(Base):
    """Durable (shop_id, bucket, date) progress for resumable analytics backfill."""

    __tablename__ = "analytics_backfill_partitions"

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    shop_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("shops.id"), nullable=False)
    bucket: Mapped[str] = mapped_column(String(20), nullable=False)
    partition_date: Mapped[date] = mapped_column(Date, nullable=False)
    status: Mapped[str] = mapped_column(String(20), nullable=False, default="pending")
    attempt_count: Mapped[int] = mapped_column(nullable=False, default=0)
    last_error: Mapped[str | None] = mapped_column(Text)
    retryable: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    updated_at: Mapped[datetime] = mapped_column(server_default=func.now(), onupdate=func.now())

    __table_args__ = (
        Index(
            "ix_analytics_backfill_partitions_shop_bucket_date",
            "shop_id",
            "bucket",
            "partition_date",
        ),
        UniqueConstraint(
            "shop_id",
            "bucket",
            "partition_date",
            name="uq_analytics_backfill_partitions_shop_bucket_date",
        ),
        {"schema": "ops"},
    )


class GoldKpiEnvelope(Base):
    """Serving gold KPI envelope — one row per shop (ADR-046 Q3 / #606)."""

    __tablename__ = "kpi_envelopes"
    __table_args__ = {"schema": "gold"}

    shop_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("shops.id"), primary_key=True)
    computed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    envelope_version: Mapped[int] = mapped_column(Integer, nullable=False)
    payload: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        onupdate=func.now(),
    )


class AnalyticsKpiEnvelope(Base):
    """Legacy public envelope table — read-only after gold cutover (#606)."""

    __tablename__ = "analytics_kpi_envelopes"

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    shop_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("shops.id"), nullable=False)
    kind: Mapped[str] = mapped_column(Text, nullable=False)
    envelope_version: Mapped[int] = mapped_column(Integer, nullable=False)
    payload: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False)
    computed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        onupdate=func.now(),
    )

    __table_args__ = (
        UniqueConstraint(
            "shop_id",
            "kind",
            name="uq_analytics_kpi_envelopes_shop_kind",
        ),
    )


class BronzeOrderRawPayload(Base):
    """Append-only raw order payloads from webhooks or targeted fetch."""

    __tablename__ = "order_raw_payloads"
    __table_args__ = (
        Index(
            "ix_bronze_order_raw_payloads_shop_received",
            "shop_id",
            "received_at",
        ),
        {"schema": "bronze"},
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    shop_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("shops.id"), nullable=False)
    received_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
    )
    ingest_source: Mapped[str] = mapped_column(String(32), nullable=False)
    payload: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False)
    tiktok_order_id: Mapped[str | None] = mapped_column(String(100))
    source_event_id: Mapped[str | None] = mapped_column(String(255))


class BronzeReturnRawPayload(Base):
    """Append-only raw return/cancellation payloads from webhooks or targeted fetch."""

    __tablename__ = "return_raw_payloads"
    __table_args__ = (
        Index(
            "ix_bronze_return_raw_payloads_shop_received",
            "shop_id",
            "received_at",
        ),
        {"schema": "bronze"},
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    shop_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("shops.id"), nullable=False)
    received_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
    )
    ingest_source: Mapped[str] = mapped_column(String(32), nullable=False)
    payload: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False)
    tiktok_return_id: Mapped[str | None] = mapped_column(String(100))
    tiktok_order_id: Mapped[str | None] = mapped_column(String(100))
    source_event_id: Mapped[str | None] = mapped_column(String(255))


class BronzeCtorPerformanceRawPayload(Base):
    """Append-only raw A-34 product performance rows (ctor domain, #880)."""

    __tablename__ = "ctor_performance_raw_payloads"
    __table_args__ = (
        Index(
            "ix_bronze_ctor_performance_raw_payloads_shop_received",
            "shop_id",
            "received_at",
        ),
        {"schema": "bronze"},
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    shop_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("shops.id"), nullable=False)
    received_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
    )
    ingest_source: Mapped[str] = mapped_column(String(32), nullable=False)
    payload: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False)
    tiktok_product_id: Mapped[str | None] = mapped_column(String(100))
    source_event_id: Mapped[str | None] = mapped_column(String(255))


class BronzeLiveHoursRawPayload(Base):
    """Append-only raw A-28 LIVE performance rows (live_hours domain, #880)."""

    __tablename__ = "live_hours_raw_payloads"
    __table_args__ = (
        Index(
            "ix_bronze_live_hours_raw_payloads_shop_received",
            "shop_id",
            "received_at",
        ),
        {"schema": "bronze"},
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    shop_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("shops.id"), nullable=False)
    received_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
    )
    ingest_source: Mapped[str] = mapped_column(String(32), nullable=False)
    payload: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False)
    tiktok_live_id: Mapped[str | None] = mapped_column(String(100))
    source_event_id: Mapped[str | None] = mapped_column(String(255))
