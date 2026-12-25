"""Module 11, TikTok tables.

Credentials, sync state, the TikTok commerce tables, webhooks and the creator graph.

Split out of ``models/models.py`` (split Phase 2, P2-A1); ``models.models`` re-exports
every name, so existing imports keep working.
"""

import uuid
from datetime import date, datetime
from decimal import Decimal
from typing import TYPE_CHECKING, Any

from sqlalchemy import (
    JSON,
    Boolean,
    Date,
    ForeignKey,
    Index,
    Numeric,
    String,
    Text,
    UniqueConstraint,
    func,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from juli_backend.orm_base import Base

if TYPE_CHECKING:
    from juli_backend.models.platform_kernel import Shop


#: ``last_refresh_error`` of a credential whose seller revoked the app in Seller Center (the
#: ``SELLER_DEAUTHORIZATION`` webhook). Ops reads it to say "de-authorised" rather than "expired".
#: Kept here, beside the column, so the Ops overview reads it without importing a repository.
DEAUTHORISED_ERROR = "deauthorised by seller (TikTok webhook)"


class TikTokCredential(Base):
    """TikTok OAuth credential row for a shop/merchant capability.

    ``status``/``last_refreshed_at``/``last_refresh_error``/``refresh_count``/
    ``refresh_token_expires_at`` (ADR-081 decision 7, migration 038) are
    persistence only in this slice -- the scan predicate, fail-closed
    resolver and the three refresh layers that read/write them land in
    #1231/#1232. ``status`` is a plain varchar (``active`` | ``needs_reauth``)
    checked in application code, mirroring ``workflow_runs.status`` -- no
    native DB enum. ``refresh_token_expires_at`` is populated only if a
    vendor response ever carries ``refresh_token_expire_in``; nothing may
    assume it is non-null.
    """

    __tablename__ = "tiktok_credentials"

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    shop_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("shops.id"), nullable=False)
    merchant_authorization_id: Mapped[str | None] = mapped_column(String(100))
    capability: Mapped[str | None] = mapped_column(String(50))
    shop_cipher: Mapped[str | None] = mapped_column(String(200))
    access_token: Mapped[str] = mapped_column(Text, nullable=False)
    refresh_token: Mapped[str] = mapped_column(Text, nullable=False)
    token_expires_at: Mapped[datetime] = mapped_column(nullable=False)
    scopes: Mapped[str | None] = mapped_column(Text)
    status: Mapped[str] = mapped_column(
        String(20), default="active", server_default="active", nullable=False
    )
    last_refreshed_at: Mapped[datetime | None] = mapped_column(nullable=True)
    last_refresh_error: Mapped[str | None] = mapped_column(Text, nullable=True)
    refresh_count: Mapped[int] = mapped_column(default=0, server_default="0", nullable=False)
    refresh_token_expires_at: Mapped[datetime | None] = mapped_column(nullable=True)
    #: P101 W2a (migration 132): the OAuth grant this row's tokens came from. Every credential one
    #: provision writes shares it; a refresh of any of them rotates the tokens of all (the refresh
    #: token rotates). NULL before 132: such a row has no siblings.
    grant_id: Mapped[uuid.UUID | None] = mapped_column(nullable=True)
    created_at: Mapped[datetime] = mapped_column(server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(server_default=func.now(), onupdate=func.now())

    shop: Mapped["Shop"] = relationship(back_populates="credentials")

    __table_args__ = (
        Index("ix_tiktok_credentials_shop_id", "shop_id"),
        Index(
            "ix_tiktok_credentials_merchant_capability",
            "merchant_authorization_id",
            "capability",
        ),
        Index("ix_tiktok_credentials_grant_id", "grant_id"),
    )


class TikTokSyncState(Base):
    """Per-endpoint incremental sync cursor AND last verdict for client shop A polling.

    The verdict columns are #1950's fourth criterion. Before them the only
    evidence a poll endpoint had ever worked was the presence of a cursor row,
    and "this endpoint has never once succeeded" was not a question this table
    could answer -- #1948's inventory sync failed 100% of the time for the
    lifetime of the table and looked exactly like an endpoint with nothing to do.

    ``last_success_at IS NULL`` is that question, in SQL. The rest of the
    columns are the outcome triple the log line carries, written where a Celery
    worker's log formatter cannot drop them (#1978).
    """

    __tablename__ = "tiktok_sync_state"

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    shop_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("shops.id"), nullable=False)
    endpoint: Mapped[str] = mapped_column(String(50), nullable=False)
    last_update_time: Mapped[int] = mapped_column(nullable=False, default=0)
    # Nullable on purpose, all six: every row that already exists predates this
    # column and has no verdict to report. A default would invent one.
    last_outcome: Mapped[str | None] = mapped_column(String(20))
    last_outcome_at: Mapped[datetime | None] = mapped_column()
    last_fetched: Mapped[int | None] = mapped_column()
    last_persisted: Mapped[int | None] = mapped_column()
    last_error: Mapped[str | None] = mapped_column(String(500))
    last_success_at: Mapped[datetime | None] = mapped_column()
    updated_at: Mapped[datetime] = mapped_column(server_default=func.now(), onupdate=func.now())

    __table_args__ = (
        Index(
            "ix_tiktok_sync_state_shop_endpoint",
            "shop_id",
            "endpoint",
            unique=True,
        ),
    )


class Order(Base):
    """Silver domain order — idempotent upsert SoT (#607)."""

    __tablename__ = "orders"

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    shop_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("shops.id"), nullable=False)
    tiktok_order_id: Mapped[str] = mapped_column(String(100), nullable=False)
    status: Mapped[str] = mapped_column(String(50), nullable=False)
    buyer_id: Mapped[str | None] = mapped_column(String(100))
    order_value: Mapped[Decimal | None] = mapped_column(Numeric(18, 2))
    total_amount: Mapped[Decimal] = mapped_column(Numeric(18, 2), nullable=False)
    currency: Mapped[str] = mapped_column(String(10), nullable=False)
    payment_time: Mapped[datetime | None] = mapped_column()
    ship_time: Mapped[datetime | None] = mapped_column()
    delivery_time: Mapped[datetime | None] = mapped_column()
    tiktok_created_at: Mapped[datetime | None] = mapped_column()
    cancel_reason: Mapped[str | None] = mapped_column(String(500))
    is_seller_fault: Mapped[bool | None] = mapped_column(Boolean())
    update_time: Mapped[datetime] = mapped_column(nullable=False)
    created_at: Mapped[datetime] = mapped_column(server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(server_default=func.now(), onupdate=func.now())

    line_items: Mapped[list["OrderItem"]] = relationship(back_populates="order")
    returns: Mapped[list["Return"]] = relationship(back_populates="order")

    __table_args__ = (
        Index("ix_silver_orders_shop_created", "shop_id", "created_at"),
        UniqueConstraint(
            "shop_id",
            "tiktok_order_id",
            name="uq_silver_orders_shop_tiktok",
        ),
        {"schema": "silver"},
    )


class OrderItem(Base):
    __tablename__ = "order_items"

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    shop_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("shops.id"), nullable=False)
    order_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("silver.orders.id"),
        nullable=False,
    )
    tiktok_order_id: Mapped[str] = mapped_column(String(100), nullable=False)
    tiktok_product_id: Mapped[str | None] = mapped_column(String(100))
    tiktok_sku_id: Mapped[str] = mapped_column(String(100), nullable=False)
    quantity: Mapped[int] = mapped_column(nullable=False)
    unit_price: Mapped[Decimal] = mapped_column(Numeric(18, 2), nullable=False)
    line_total: Mapped[Decimal] = mapped_column(Numeric(18, 2), nullable=False)
    update_time: Mapped[datetime] = mapped_column(nullable=False)
    created_at: Mapped[datetime] = mapped_column(server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(server_default=func.now(), onupdate=func.now())

    order: Mapped["Order"] = relationship(back_populates="line_items")

    __table_args__ = (
        Index("ix_order_items_shop_order", "shop_id", "order_id"),
        Index(
            "ix_order_items_shop_order_sku",
            "shop_id",
            "tiktok_order_id",
            "tiktok_sku_id",
            unique=True,
        ),
    )


class Return(Base):
    """Silver domain return/cancellation — idempotent upsert SoT (#607)."""

    __tablename__ = "returns"

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    shop_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("shops.id"), nullable=False)
    order_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("silver.orders.id"))
    tiktok_return_id: Mapped[str] = mapped_column(String(100), nullable=False)
    tiktok_order_id: Mapped[str] = mapped_column(String(100), nullable=False)
    buyer_id: Mapped[str | None] = mapped_column(String(100))
    tiktok_product_id: Mapped[str | None] = mapped_column(String(100))
    tiktok_sku_id: Mapped[str | None] = mapped_column(String(100))
    return_type: Mapped[str] = mapped_column(String(30), nullable=False)
    return_condition: Mapped[str] = mapped_column(
        String(30), default="unknown", server_default="unknown", nullable=False
    )
    return_reason: Mapped[str | None] = mapped_column(String(500))
    refund_amount: Mapped[Decimal] = mapped_column(Numeric(18, 2), nullable=False)
    status: Mapped[str] = mapped_column(String(50), nullable=False)
    update_time: Mapped[datetime] = mapped_column(nullable=False)
    created_at: Mapped[datetime] = mapped_column(server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(server_default=func.now(), onupdate=func.now())

    order: Mapped["Order | None"] = relationship(back_populates="returns")

    __table_args__ = (
        Index("ix_silver_returns_shop_created", "shop_id", "created_at"),
        UniqueConstraint(
            "shop_id",
            "tiktok_return_id",
            name="uq_silver_returns_shop_tiktok",
        ),
        {"schema": "silver"},
    )


class Product(Base):
    __tablename__ = "products"

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    shop_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("shops.id"), nullable=False)
    tiktok_product_id: Mapped[str] = mapped_column(String(100), nullable=False)
    title: Mapped[str | None] = mapped_column(String(500))
    category: Mapped[str | None] = mapped_column(String(200))
    category_id: Mapped[str | None] = mapped_column(String(100))
    price: Mapped[Decimal | None] = mapped_column(Numeric(18, 2))
    price_currency: Mapped[str | None] = mapped_column(String(10))
    inventory: Mapped[int | None] = mapped_column()
    audit_status: Mapped[str | None] = mapped_column(String(30))
    tiktok_created_at: Mapped[datetime | None] = mapped_column()
    name: Mapped[str] = mapped_column(String(500), nullable=False)
    status: Mapped[str] = mapped_column(String(50), nullable=False)
    revenue: Mapped[Decimal] = mapped_column(
        Numeric(18, 2), default=Decimal("0"), server_default="0", nullable=False
    )
    units_sold: Mapped[int] = mapped_column(default=0, server_default="0", nullable=False)
    update_time: Mapped[datetime] = mapped_column(nullable=False)
    created_at: Mapped[datetime] = mapped_column(server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(server_default=func.now(), onupdate=func.now())

    __table_args__ = (
        Index("ix_products_shop_created", "shop_id", "created_at"),
        Index("ix_products_shop_tiktok", "shop_id", "tiktok_product_id", unique=True),
    )


class InventoryItem(Base):
    __tablename__ = "inventory_items"

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    shop_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("shops.id"), nullable=False)
    tiktok_product_id: Mapped[str] = mapped_column(String(100), nullable=False)
    tiktok_sku_id: Mapped[str] = mapped_column(String(100), nullable=False)
    quantity: Mapped[int] = mapped_column(nullable=False)
    warehouse_id: Mapped[str | None] = mapped_column(String(100))
    #: The seller's own SKU code (TikTok ``seller_sku``), shown on the
    #: recommendation card (fast track P10-A, migration 079). NULL until an
    #: inventory sync that carries it.
    seller_sku: Mapped[str | None] = mapped_column(String(100))
    velocity: Mapped[str] = mapped_column(
        String(20), default="low", server_default="low", nullable=False
    )
    update_time: Mapped[datetime] = mapped_column(nullable=False)
    created_at: Mapped[datetime] = mapped_column(server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(server_default=func.now(), onupdate=func.now())

    __table_args__ = (
        Index("ix_inventory_shop_created", "shop_id", "created_at"),
        Index(
            "ix_inventory_shop_sku",
            "shop_id",
            "tiktok_sku_id",
            unique=True,
        ),
    )


class Settlement(Base):
    """Settlement values stay pending 7-14 days before confirming.
    ``update_time`` is the reconciliation key (not insertion order).
    """

    __tablename__ = "settlements"

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    shop_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("shops.id"), nullable=False)
    tiktok_settlement_id: Mapped[str] = mapped_column(String(100), nullable=False)
    amount: Mapped[Decimal] = mapped_column(Numeric(18, 2), nullable=False)
    currency: Mapped[str] = mapped_column(String(10), nullable=False)
    status: Mapped[str] = mapped_column(
        String(20), default="pending", server_default="pending", nullable=False
    )
    platform_commission: Mapped[Decimal] = mapped_column(
        Numeric(18, 2), default=Decimal("0"), server_default="0", nullable=False
    )
    affiliate_commission: Mapped[Decimal] = mapped_column(
        Numeric(18, 2), default=Decimal("0"), server_default="0", nullable=False
    )
    shipping_fee: Mapped[Decimal] = mapped_column(
        Numeric(18, 2), default=Decimal("0"), server_default="0", nullable=False
    )
    settlement_time: Mapped[datetime | None] = mapped_column()
    confirmed_at: Mapped[datetime | None] = mapped_column()
    update_time: Mapped[datetime] = mapped_column(nullable=False)
    created_at: Mapped[datetime] = mapped_column(server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(server_default=func.now(), onupdate=func.now())

    __table_args__ = (
        Index("ix_settlements_shop_created", "shop_id", "created_at"),
        Index(
            "ix_settlements_shop_tiktok",
            "shop_id",
            "tiktok_settlement_id",
            unique=True,
        ),
    )


class Creator(Base):
    __tablename__ = "creators"

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    shop_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("shops.id"), nullable=False)
    tiktok_creator_id: Mapped[str] = mapped_column(String(100), nullable=False)
    name: Mapped[str] = mapped_column(String(200), nullable=False)
    follower_count: Mapped[int | None] = mapped_column()
    total_gmv: Mapped[Decimal] = mapped_column(
        Numeric(18, 2), default=Decimal("0"), server_default="0", nullable=False
    )
    commission_rate: Mapped[Decimal] = mapped_column(
        Numeric(10, 4), default=Decimal("0"), server_default="0", nullable=False
    )
    update_time: Mapped[datetime | None] = mapped_column()
    created_at: Mapped[datetime] = mapped_column(server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(server_default=func.now(), onupdate=func.now())

    livestreams: Mapped[list["Livestream"]] = relationship(back_populates="creator")

    __table_args__ = (
        Index(
            "ix_creators_shop_tiktok",
            "shop_id",
            "tiktok_creator_id",
            unique=True,
        ),
    )


class Livestream(Base):
    __tablename__ = "livestreams"

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    shop_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("shops.id"), nullable=False)
    tiktok_livestream_id: Mapped[str] = mapped_column(String(100), nullable=False)
    creator_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("creators.id"))
    title: Mapped[str | None] = mapped_column(String(500))
    start_time: Mapped[datetime | None] = mapped_column()
    end_time: Mapped[datetime | None] = mapped_column()
    viewer_count: Mapped[int | None] = mapped_column()
    peak_concurrent_viewers: Mapped[int | None] = mapped_column()
    click_count: Mapped[int | None] = mapped_column()
    order_count: Mapped[int | None] = mapped_column()
    revenue: Mapped[Decimal | None] = mapped_column(Numeric(18, 2))
    update_time: Mapped[datetime | None] = mapped_column()
    created_at: Mapped[datetime] = mapped_column(server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(server_default=func.now(), onupdate=func.now())

    creator: Mapped["Creator | None"] = relationship(back_populates="livestreams")

    __table_args__ = (
        Index(
            "ix_livestreams_shop_tiktok",
            "shop_id",
            "tiktok_livestream_id",
            unique=True,
        ),
    )


class AnalyticsPerformanceInterval(Base):
    """Daily/hourly analytics performance snapshot from Partner API polls (#425)."""

    __tablename__ = "analytics_performance_intervals"

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    shop_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("shops.id"), nullable=False)
    snapshot_key: Mapped[str] = mapped_column(String(300), nullable=False)
    grain: Mapped[str] = mapped_column(String(20), nullable=False)
    start_date: Mapped[date] = mapped_column(Date, nullable=False)
    end_date: Mapped[date | None] = mapped_column(Date)
    hour_index: Mapped[int | None] = mapped_column()
    tiktok_product_id: Mapped[str | None] = mapped_column(String(100))
    tiktok_sku_id: Mapped[str | None] = mapped_column(String(100))
    tiktok_live_id: Mapped[str | None] = mapped_column(String(100))
    gmv: Mapped[Decimal | None] = mapped_column(Numeric(18, 2))
    gmv_currency: Mapped[str | None] = mapped_column(String(10))
    ctr: Mapped[Decimal | None] = mapped_column(Numeric(10, 6))
    click_through_rate: Mapped[Decimal | None] = mapped_column(Numeric(10, 6))
    click_order_rate: Mapped[Decimal | None] = mapped_column(Numeric(10, 6))
    click_to_order_rate: Mapped[Decimal | None] = mapped_column(Numeric(10, 6))
    sku_orders: Mapped[int | None] = mapped_column()
    items_sold: Mapped[int | None] = mapped_column()
    orders_count: Mapped[int | None] = mapped_column()
    customers: Mapped[int | None] = mapped_column()
    visitors: Mapped[int | None] = mapped_column()
    impressions: Mapped[int | None] = mapped_column()
    clicks: Mapped[int | None] = mapped_column()
    traffic_breakdown: Mapped[dict[str, Any] | None] = mapped_column(JSON)
    sales_breakdown: Mapped[dict[str, Any] | None] = mapped_column(JSON)
    conversion_rate: Mapped[Decimal | None] = mapped_column(Numeric(10, 6))
    live_hours: Mapped[Decimal | None] = mapped_column(Numeric(12, 4))
    live_sessions: Mapped[int | None] = mapped_column()
    active_products: Mapped[int | None] = mapped_column()
    new_products: Mapped[int | None] = mapped_column()
    update_time: Mapped[datetime] = mapped_column(nullable=False)
    created_at: Mapped[datetime] = mapped_column(server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(server_default=func.now(), onupdate=func.now())

    __table_args__ = (
        Index(
            "ix_analytics_perf_shop_snapshot",
            "shop_id",
            "snapshot_key",
            unique=True,
        ),
        Index(
            "ix_analytics_perf_shop_grain_date",
            "shop_id",
            "grain",
            "start_date",
        ),
    )


class WorkflowWebhookSignal(Base):
    """Durable workflow-intent record emitted by Phase 2 catalog webhooks (#354)."""

    __tablename__ = "workflow_webhook_signals"

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    shop_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("shops.id"), nullable=False)
    tiktok_shop_id: Mapped[str] = mapped_column(String(100), nullable=False)
    catalog_id: Mapped[int] = mapped_column(nullable=False)
    event_type: Mapped[str] = mapped_column(String(100), nullable=False)
    workflow_keys: Mapped[str] = mapped_column(Text, nullable=False, default="[]")
    intent: Mapped[str] = mapped_column(String(50), nullable=False)
    event_id: Mapped[str] = mapped_column(String(255), nullable=False, unique=True)
    payload: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(server_default=func.now())

    __table_args__ = (
        Index("ix_workflow_webhook_signals_shop", "shop_id"),
        Index("ix_workflow_webhook_signals_catalog", "catalog_id"),
    )


class WebhookRawEvent(Base):
    """Redacted TikTok webhook delivery archive for audit/replay (#392).

    ``tiktok_shop_id`` is intentionally not an FK — unknown/unresolvable shops
    must still insert (that is the point of this table).
    """

    __tablename__ = "webhook_raw_events"

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    received_at: Mapped[datetime] = mapped_column(server_default=func.now())
    tiktok_shop_id: Mapped[str | None] = mapped_column(String(100))
    event_type: Mapped[str | None] = mapped_column(String(100))
    event_id: Mapped[str | None] = mapped_column(String(255))
    signature_header: Mapped[str | None] = mapped_column(Text)
    headers: Mapped[str | None] = mapped_column(Text)
    raw_body: Mapped[str | None] = mapped_column(Text)
    http_status: Mapped[int] = mapped_column(nullable=False)
    processing_status: Mapped[str] = mapped_column(String(50), nullable=False)
    parse_version: Mapped[int] = mapped_column(nullable=False, default=1)

    __table_args__ = (
        Index("ix_webhook_raw_events_received_at", "received_at"),
        Index("ix_webhook_raw_events_tiktok_shop_id", "tiktok_shop_id"),
        Index("ix_webhook_raw_events_event_type", "event_type"),
    )


class Campaign(Base):
    """Campaign node: creator + shop collaboration with predicted/realized outcomes."""

    __tablename__ = "campaigns"

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    shop_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("shops.id"), nullable=False)
    creator_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("creators.id"), nullable=False)
    status: Mapped[str] = mapped_column(String(30), nullable=False)
    product_ids_json: Mapped[str] = mapped_column(Text, nullable=False, default="[]")
    predicted_gmv: Mapped[Decimal | None] = mapped_column(Numeric(18, 2))
    realized_gmv: Mapped[Decimal | None] = mapped_column(Numeric(18, 2))
    predicted_conversion: Mapped[Decimal | None] = mapped_column(Numeric(10, 4))
    realized_conversion: Mapped[Decimal | None] = mapped_column(Numeric(10, 4))
    idempotency_key: Mapped[str | None] = mapped_column(String(255))
    started_at: Mapped[datetime | None] = mapped_column()
    completed_at: Mapped[datetime | None] = mapped_column()
    created_at: Mapped[datetime] = mapped_column(server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(server_default=func.now(), onupdate=func.now())

    __table_args__ = (
        Index("ix_campaigns_shop_created", "shop_id", "created_at"),
        Index("ix_campaigns_shop_creator", "shop_id", "creator_id"),
        Index(
            "ix_campaigns_shop_idempotency",
            "shop_id",
            "idempotency_key",
            unique=True,
        ),
    )


class GraphEdge(Base):
    """Relationship edge between commerce graph nodes (creator, shop, product, campaign)."""

    __tablename__ = "graph_edges"

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    shop_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("shops.id"), nullable=False)
    edge_type: Mapped[str] = mapped_column(String(50), nullable=False)
    source_node_type: Mapped[str] = mapped_column(String(30), nullable=False)
    source_node_id: Mapped[uuid.UUID] = mapped_column(nullable=False)
    target_node_type: Mapped[str] = mapped_column(String(30), nullable=False)
    target_node_id: Mapped[uuid.UUID] = mapped_column(nullable=False)
    weight: Mapped[Decimal | None] = mapped_column(Numeric(10, 6))
    metadata_json: Mapped[str | None] = mapped_column(Text)
    computed_at: Mapped[datetime | None] = mapped_column()
    created_at: Mapped[datetime] = mapped_column(server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(server_default=func.now(), onupdate=func.now())

    __table_args__ = (
        Index("ix_graph_edges_shop_type", "shop_id", "edge_type"),
        Index(
            "ix_graph_edges_natural_key",
            "shop_id",
            "edge_type",
            "source_node_type",
            "source_node_id",
            "target_node_type",
            "target_node_id",
            unique=True,
        ),
    )
