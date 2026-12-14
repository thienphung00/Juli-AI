"""TikTok Business API storage: grants, ads links, ads campaigns (batch 1211, TBA-D1, D430)

Revision ID: 153_tba_business_tables
Revises: 152_b10_shop_identity_lock
Create Date: 2026-12-11

The TikTok Business app's tokens do not fit ``tiktok_credentials``: an advertiser token never
expires and has no refresh token, but that table's ``refresh_token`` and ``token_expires_at``
are NOT NULL, and ``credential_refresh_beat`` refreshes every expiring row there through the
Shop app's endpoint. A separate table removes that trap by construction (DESIGN.md section 3).

- ``tiktok_business_grants``: one Business authorization a Juli shop uses. ``kind`` advertiser
  (long-term, refresh and expiry NULL) or account_holder (1-day access, rotating 1-year
  refresh). Tokens are stored encrypted (``database.token_crypto``), never in clear.
- ``tiktok_ads_links``: which advertiser account serves which Juli shop. ``store_id`` and
  ``store_code`` are plain nullable text with no unique index: the auto-link match is
  confirmed by the PLATFORM probe first (A, M163).
- ``tiktok_ads_campaigns``: campaign config and status read from the Business API.
- ``campaign_metrics_daily``: ``roas_target``, ``currency``, ``source`` (NULL = the Connector,
  ``api`` = the Business API report). No ``ad_type`` CHECK there: the column already carries
  the Connector's Shopee ad types.

All three new tables are tenant-direct with RLS on ``shop_id = app_current_shop_id()`` and
``juli_app`` SELECT / INSERT (no DELETE: a grant is revoked by status, a link by
``unlinked_at``). No UPDATE grant yet: no code updates these rows today, and the least-privilege
guard (test_no_public_table_holds_update_beyond_its_call_site) allows UPDATE only beside a
registered call site. The change that first updates a row adds the grant and the registry entry
(the UPDATE row policies below are already in place).

EXPAND-ONLY AND REVERSIBLE: new tables and nullable columns, no row is moved.
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "153_tba_business_tables"
down_revision: str | None = "152_b10_shop_identity_lock"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def _created_at() -> sa.Column:
    return sa.Column("created_at", sa.DateTime(), server_default=sa.func.now(), nullable=False)


def upgrade() -> None:
    op.create_table(
        "tiktok_business_grants",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("shop_id", sa.Uuid(), sa.ForeignKey("shops.id"), nullable=False),
        sa.Column("kind", sa.String(length=16), nullable=False),
        sa.Column("access_token", sa.Text(), nullable=False),
        sa.Column("refresh_token", sa.Text(), nullable=True),
        sa.Column("token_expires_at", sa.DateTime(), nullable=True),
        sa.Column("refresh_token_expires_at", sa.DateTime(), nullable=True),
        sa.Column("scopes", sa.Text(), nullable=True),
        sa.Column("status", sa.String(length=16), server_default="active", nullable=False),
        sa.Column("authorized_by_user_id", sa.Uuid(), nullable=True),
        sa.Column("open_id", sa.String(length=128), nullable=True),
        _created_at(),
        sa.Column("last_used_at", sa.DateTime(), nullable=True),
        sa.Column("last_error", sa.Text(), nullable=True),
        sa.PrimaryKeyConstraint("id", name="pk_tiktok_business_grants"),
        sa.CheckConstraint(
            "kind IN ('advertiser', 'account_holder')", name="ck_tiktok_business_grants_kind"
        ),
        sa.CheckConstraint(
            "status IN ('active', 'revoked', 'needs_reauth')",
            name="ck_tiktok_business_grants_status",
        ),
        sa.CheckConstraint(
            "kind = 'advertiser' OR open_id IS NOT NULL",
            name="ck_tiktok_business_grants_holder_open_id",
        ),
    )
    op.create_index("ix_tiktok_business_grants_shop", "tiktok_business_grants", ["shop_id"])

    op.create_table(
        "tiktok_ads_links",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("shop_id", sa.Uuid(), sa.ForeignKey("shops.id"), nullable=False),
        sa.Column(
            "grant_id",
            sa.Uuid(),
            sa.ForeignKey("tiktok_business_grants.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column("advertiser_id", sa.String(length=64), nullable=False),
        sa.Column("store_id", sa.String(length=64), nullable=True),
        sa.Column("store_code", sa.String(length=64), nullable=True),
        sa.Column("bc_id", sa.String(length=64), nullable=True),
        sa.Column("is_gmv_max_exclusive", sa.Boolean(), nullable=True),
        sa.Column("currency", sa.String(length=8), nullable=True),
        sa.Column("timezone", sa.String(length=64), nullable=True),
        sa.Column("linked_by", sa.String(length=64), nullable=False),
        sa.Column("linked_at", sa.DateTime(), server_default=sa.func.now(), nullable=False),
        sa.Column("unlinked_at", sa.DateTime(), nullable=True),
        sa.PrimaryKeyConstraint("id", name="pk_tiktok_ads_links"),
        sa.UniqueConstraint("shop_id", "advertiser_id", name="uq_tiktok_ads_links_shop_advertiser"),
    )

    op.create_table(
        "tiktok_ads_campaigns",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("shop_id", sa.Uuid(), sa.ForeignKey("shops.id"), nullable=False),
        sa.Column(
            "grant_id",
            sa.Uuid(),
            sa.ForeignKey("tiktok_business_grants.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column("advertiser_id", sa.String(length=64), nullable=False),
        sa.Column("campaign_id", sa.String(length=64), nullable=False),
        sa.Column("ad_type", sa.String(length=32), nullable=False),
        sa.Column("name", sa.Text(), nullable=True),
        sa.Column("status", sa.String(length=32), nullable=True),
        sa.Column("daily_budget", sa.Numeric(18, 2), nullable=True),
        sa.Column("roas_target", sa.Numeric(10, 4), nullable=True),
        sa.Column("currency", sa.String(length=8), nullable=True),
        _created_at(),
        sa.Column("updated_at", sa.DateTime(), server_default=sa.func.now(), nullable=False),
        sa.PrimaryKeyConstraint("id", name="pk_tiktok_ads_campaigns"),
        sa.UniqueConstraint(
            "shop_id", "advertiser_id", "campaign_id", name="uq_tiktok_ads_campaigns_key"
        ),
        sa.CheckConstraint(
            "ad_type IN ('gmv_max_product', 'gmv_max_live', 'auction')",
            name="ck_tiktok_ads_campaigns_ad_type",
        ),
    )

    op.add_column("campaign_metrics_daily", sa.Column("roas_target", sa.Numeric(10, 4)))
    op.add_column("campaign_metrics_daily", sa.Column("currency", sa.String(length=8)))
    op.add_column("campaign_metrics_daily", sa.Column("source", sa.String(length=16)))
    op.create_check_constraint(
        "ck_campaign_metrics_daily_source", "campaign_metrics_daily", "source IN ('api')"
    )

    op.execute("ALTER TABLE public.tiktok_business_grants ENABLE ROW LEVEL SECURITY")
    op.execute("""
    CREATE POLICY tiktok_business_grants_select_public ON public.tiktok_business_grants
        FOR SELECT USING (shop_id = app_current_shop_id())
    """)
    op.execute("""
    CREATE POLICY tiktok_business_grants_insert_public ON public.tiktok_business_grants
        FOR INSERT WITH CHECK (shop_id = app_current_shop_id())
    """)
    op.execute("""
    CREATE POLICY tiktok_business_grants_update_public ON public.tiktok_business_grants
        FOR UPDATE USING (shop_id = app_current_shop_id())
        WITH CHECK (shop_id = app_current_shop_id())
    """)
    op.execute("ALTER TABLE public.tiktok_ads_links ENABLE ROW LEVEL SECURITY")
    op.execute("""
    CREATE POLICY tiktok_ads_links_select_public ON public.tiktok_ads_links
        FOR SELECT USING (shop_id = app_current_shop_id())
    """)
    op.execute("""
    CREATE POLICY tiktok_ads_links_insert_public ON public.tiktok_ads_links
        FOR INSERT WITH CHECK (shop_id = app_current_shop_id())
    """)
    op.execute("""
    CREATE POLICY tiktok_ads_links_update_public ON public.tiktok_ads_links
        FOR UPDATE USING (shop_id = app_current_shop_id())
        WITH CHECK (shop_id = app_current_shop_id())
    """)
    op.execute("ALTER TABLE public.tiktok_ads_campaigns ENABLE ROW LEVEL SECURITY")
    op.execute("""
    CREATE POLICY tiktok_ads_campaigns_select_public ON public.tiktok_ads_campaigns
        FOR SELECT USING (shop_id = app_current_shop_id())
    """)
    op.execute("""
    CREATE POLICY tiktok_ads_campaigns_insert_public ON public.tiktok_ads_campaigns
        FOR INSERT WITH CHECK (shop_id = app_current_shop_id())
    """)
    op.execute("""
    CREATE POLICY tiktok_ads_campaigns_update_public ON public.tiktok_ads_campaigns
        FOR UPDATE USING (shop_id = app_current_shop_id())
        WITH CHECK (shop_id = app_current_shop_id())
    """)
    op.execute("""
    DO $$
    BEGIN
        IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'juli_app') THEN
            GRANT SELECT, INSERT ON public.tiktok_business_grants TO juli_app;
            GRANT SELECT, INSERT ON public.tiktok_ads_links TO juli_app;
            GRANT SELECT, INSERT ON public.tiktok_ads_campaigns TO juli_app;
        END IF;
    END
    $$;
    """)
    op.execute(
        "COMMENT ON TABLE public.tiktok_business_grants IS 'grain: one TikTok Business "
        "authorization a shop uses; tokens encrypted; never read by credential_refresh_beat'"
    )


def downgrade() -> None:
    op.execute("""
    DO $$
    BEGIN
        IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'juli_app') THEN
            REVOKE ALL ON public.tiktok_ads_campaigns FROM juli_app;
            REVOKE ALL ON public.tiktok_ads_links FROM juli_app;
            REVOKE ALL ON public.tiktok_business_grants FROM juli_app;
        END IF;
    END
    $$;
    """)
    op.drop_constraint("ck_campaign_metrics_daily_source", "campaign_metrics_daily")
    op.drop_column("campaign_metrics_daily", "source")
    op.drop_column("campaign_metrics_daily", "currency")
    op.drop_column("campaign_metrics_daily", "roas_target")
    op.drop_table("tiktok_ads_campaigns")
    op.drop_table("tiktok_ads_links")
    op.drop_index("ix_tiktok_business_grants_shop", table_name="tiktok_business_grants")
    op.drop_table("tiktok_business_grants")
