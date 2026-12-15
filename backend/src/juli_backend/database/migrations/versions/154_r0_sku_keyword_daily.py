"""R0 silver tables: SKU-day, daily ads keywords, keyword settings (batch 1215, D467, D468)

Revision ID: 154_r0_sku_keyword_daily
Revises: 153_tba_business_tables
Create Date: 2026-12-15

What the Connector (0.3.43+) sends below item level, stored as silver (cleaned per-shop per-day
rows, never aggregated):

- ``sku_metrics_daily``: one SKU-day (variation x GMT+7 day) from the Data Center product call's
  ``models[]``. No orders, clicks or impressions column (D465: Shopee has none below item level).
- ``ads_keyword_metrics_daily``: one DVHT Shop+ keyword x one finished day.
- ``ads_keyword_settings``: a keyword's newest settings snapshot, with its ``captured_at``.

Each carries ``shop_id``, ``business_id`` (nullable, as ``shops.business_id``) and ``platform``
(D467), is tenant-direct with RLS on ``shop_id = app_current_shop_id()``, and ``juli_app`` holds
SELECT, INSERT, UPDATE (the ingest upsert ``on_conflict_do_update``; no DELETE).

EXPAND-ONLY AND REVERSIBLE: three new tables, no existing row is touched.
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "154_r0_sku_keyword_daily"
down_revision: str | None = "153_tba_business_tables"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_PLATFORMS = "platform IN ('shopee', 'tiktok')"


def _silver() -> list[sa.Column]:
    """The tenant, business, platform and provenance columns every R0 silver row carries."""
    return [
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("shop_id", sa.Uuid(), sa.ForeignKey("shops.id"), nullable=False),
        sa.Column("business_id", sa.Uuid(), sa.ForeignKey("businesses.id"), nullable=True),
        sa.Column("platform", sa.String(length=16), nullable=False),
        sa.Column("source", sa.String(length=16), nullable=False),
        sa.Column("source_rank", sa.SmallInteger(), nullable=False),
        sa.Column("source_version", sa.String(length=64), nullable=False),
        sa.Column(
            "raw_payload_id", sa.Uuid(), sa.ForeignKey("ingest_raw_payloads.id"), nullable=True
        ),
        sa.Column("captured_at", sa.DateTime(), nullable=False),
        sa.Column("created_at", sa.DateTime(), server_default=sa.func.now(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), server_default=sa.func.now(), nullable=False),
    ]


def _money(name: str) -> sa.Column:
    return sa.Column(name, sa.Numeric(18, 2), nullable=True)


def _count(name: str) -> sa.Column:
    return sa.Column(name, sa.Numeric(18, 4), nullable=True)


def _rate(name: str) -> sa.Column:
    return sa.Column(name, sa.Numeric(10, 8), nullable=True)


def upgrade() -> None:
    op.create_table(
        "sku_metrics_daily",
        *_silver(),
        sa.Column("day", sa.Date(), nullable=False),
        sa.Column("item_id", sa.String(length=64), nullable=False),
        sa.Column("model_id", sa.String(length=64), nullable=False),
        sa.Column("model_name", sa.String(length=255), nullable=True),
        sa.Column("status", sa.String(length=32), nullable=True),
        _count("add_to_cart_units"),
        _count("add_to_cart_buyers"),
        _money("placed_sales"),
        _count("placed_units"),
        _count("placed_buyers"),
        _money("paid_sales"),
        _count("paid_units"),
        _count("paid_buyers"),
        _money("confirmed_sales"),
        _count("confirmed_units"),
        _count("confirmed_buyers"),
        _money("paid_sales_per_buyers"),
        _rate("placed_to_paid_buyers_rate"),
        _rate("placed_to_confirmed_buyers_rate"),
        sa.Column(
            "extra",
            sa.JSON().with_variant(postgresql.JSONB(), "postgresql"),
            server_default=sa.text("'{}'::jsonb"),
            nullable=False,
        ),
        sa.PrimaryKeyConstraint("id", name="pk_sku_metrics_daily"),
        sa.UniqueConstraint(
            "shop_id", "platform", "day", "item_id", "model_id", name="uq_sku_metrics_daily_key"
        ),
        sa.CheckConstraint(_PLATFORMS, name="ck_sku_metrics_daily_platform"),
    )
    op.create_index("ix_sku_metrics_daily_item", "sku_metrics_daily", ["shop_id", "item_id", "day"])

    op.create_table(
        "ads_keyword_metrics_daily",
        *_silver(),
        sa.Column("day", sa.Date(), nullable=False),
        sa.Column("campaign_id", sa.String(length=64), nullable=False),
        sa.Column("keyword", sa.String(length=255), nullable=False),
        sa.Column("match_type", sa.String(length=32), server_default="", nullable=False),
        _count("impressions"),
        _count("clicks"),
        _money("cost"),
        _money("broad_gmv"),
        _count("broad_orders"),
        _money("direct_gmv"),
        _count("direct_orders"),
        sa.PrimaryKeyConstraint("id", name="pk_ads_keyword_metrics_daily"),
        sa.UniqueConstraint(
            "shop_id",
            "platform",
            "day",
            "campaign_id",
            "keyword",
            "match_type",
            name="uq_ads_keyword_metrics_daily_key",
        ),
        sa.CheckConstraint(_PLATFORMS, name="ck_ads_keyword_metrics_daily_platform"),
    )
    op.create_index(
        "ix_ads_keyword_metrics_daily_day", "ads_keyword_metrics_daily", ["shop_id", "day"]
    )

    op.create_table(
        "ads_keyword_settings",
        *_silver(),
        sa.Column("campaign_id", sa.String(length=64), nullable=False),
        sa.Column("keyword", sa.String(length=255), nullable=False),
        sa.Column("match_type", sa.String(length=32), server_default="", nullable=False),
        _money("bid_price"),
        _money("recommended_price"),
        sa.Column("keyword_state", sa.String(length=32), nullable=True),
        sa.PrimaryKeyConstraint("id", name="pk_ads_keyword_settings"),
        sa.UniqueConstraint(
            "shop_id",
            "platform",
            "campaign_id",
            "keyword",
            "match_type",
            name="uq_ads_keyword_settings_key",
        ),
        sa.CheckConstraint(_PLATFORMS, name="ck_ads_keyword_settings_platform"),
    )

    op.execute("ALTER TABLE public.sku_metrics_daily ENABLE ROW LEVEL SECURITY")
    op.execute("""
    CREATE POLICY sku_metrics_daily_select_public ON public.sku_metrics_daily
        FOR SELECT USING (shop_id = app_current_shop_id())
    """)
    op.execute("""
    CREATE POLICY sku_metrics_daily_insert_public ON public.sku_metrics_daily
        FOR INSERT WITH CHECK (shop_id = app_current_shop_id())
    """)
    op.execute("""
    CREATE POLICY sku_metrics_daily_update_public ON public.sku_metrics_daily
        FOR UPDATE USING (shop_id = app_current_shop_id())
        WITH CHECK (shop_id = app_current_shop_id())
    """)
    op.execute("ALTER TABLE public.ads_keyword_metrics_daily ENABLE ROW LEVEL SECURITY")
    op.execute("""
    CREATE POLICY ads_keyword_metrics_daily_select_public ON public.ads_keyword_metrics_daily
        FOR SELECT USING (shop_id = app_current_shop_id())
    """)
    op.execute("""
    CREATE POLICY ads_keyword_metrics_daily_insert_public ON public.ads_keyword_metrics_daily
        FOR INSERT WITH CHECK (shop_id = app_current_shop_id())
    """)
    op.execute("""
    CREATE POLICY ads_keyword_metrics_daily_update_public ON public.ads_keyword_metrics_daily
        FOR UPDATE USING (shop_id = app_current_shop_id())
        WITH CHECK (shop_id = app_current_shop_id())
    """)
    op.execute("ALTER TABLE public.ads_keyword_settings ENABLE ROW LEVEL SECURITY")
    op.execute("""
    CREATE POLICY ads_keyword_settings_select_public ON public.ads_keyword_settings
        FOR SELECT USING (shop_id = app_current_shop_id())
    """)
    op.execute("""
    CREATE POLICY ads_keyword_settings_insert_public ON public.ads_keyword_settings
        FOR INSERT WITH CHECK (shop_id = app_current_shop_id())
    """)
    op.execute("""
    CREATE POLICY ads_keyword_settings_update_public ON public.ads_keyword_settings
        FOR UPDATE USING (shop_id = app_current_shop_id())
        WITH CHECK (shop_id = app_current_shop_id())
    """)
    op.execute("""
    DO $$
    BEGIN
        IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'juli_app') THEN
            GRANT SELECT, INSERT, UPDATE ON public.sku_metrics_daily TO juli_app;
            GRANT SELECT, INSERT, UPDATE ON public.ads_keyword_metrics_daily TO juli_app;
            GRANT SELECT, INSERT, UPDATE ON public.ads_keyword_settings TO juli_app;
        END IF;
    END
    $$;
    """)
    op.execute(
        "COMMENT ON TABLE public.sku_metrics_daily IS 'silver grain: one shop x SKU (variation) "
        "x GMT+7 day; no orders or clicks below item level (D465); NULL = not sent'"
    )
    op.execute(
        "COMMENT ON TABLE public.ads_keyword_metrics_daily IS 'silver grain: one shop x DVHT "
        "Shop+ keyword x finished day'"
    )
    op.execute(
        "COMMENT ON TABLE public.ads_keyword_settings IS 'silver grain: one shop x keyword, the "
        "newest settings snapshot'"
    )


def downgrade() -> None:
    op.execute("""
    DO $$
    BEGIN
        IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'juli_app') THEN
            REVOKE ALL ON public.ads_keyword_settings FROM juli_app;
            REVOKE ALL ON public.ads_keyword_metrics_daily FROM juli_app;
            REVOKE ALL ON public.sku_metrics_daily FROM juli_app;
        END IF;
    END
    $$;
    """)
    op.drop_table("ads_keyword_settings")
    op.drop_index("ix_ads_keyword_metrics_daily_day", table_name="ads_keyword_metrics_daily")
    op.drop_table("ads_keyword_metrics_daily")
    op.drop_index("ix_sku_metrics_daily_item", table_name="sku_metrics_daily")
    op.drop_table("sku_metrics_daily")
