"""Shopee Open Platform grants: shopee_credentials (batch 1218, SAPI-C1, D523 Q7, D529)

Revision ID: 159_sapi_shopee_credentials
Revises: 158_b12_tiktok_ads_daily
Create Date: 2026-12-19

One row per shop, Juli Shopee app (``erp`` / ``ads`` / ``ams``) and environment (``sandbox`` /
``live``), spec G-1218-shopee-api v3 §6.4 row 1. Its own table, not ``tiktok_credentials``:
the TikTok refresh beat and its enumerators never see a Shopee grant (D523 Q7).

- tokens encrypted (``database.token_crypto``, the TikTok mechanism); no other secret in the row;
- ``status`` active / needs_reauth / revoked; rows are never deleted (no DELETE grant);
- ``terms_pending`` only on an ``ams`` row (CHECK);
- ``grant_expires_at`` NULL while unknown.

RLS: tenant-direct, ``shop_id = app_current_shop_id()`` for SELECT / INSERT / UPDATE (like
``tiktok_credentials`` and migration 153). ``juli_app`` gets SELECT, INSERT and UPDATE: connect
inserts, refresh / reconnect / revoke / terms update in place. ``juli_ops`` gets nothing (as 153).

``enumerate_shopee_grants()``: the refresh beat, the AMS terms probe and the expiry notice run
across shops, so, like ``enumerate_expiring_credentials`` (051), a SECURITY DEFINER function with
a pinned search_path lists the ACTIVE grants: identifiers, app, environment, the two expiries and
``terms_pending``. No token column. Each caller then reads its row under that shop's scope.

EXPAND-ONLY AND REVERSIBLE: a new table and a new function; no existing row is touched.
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "159_sapi_shopee_credentials"
down_revision: str | None = "158_b12_tiktok_ads_daily"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "shopee_credentials",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("shop_id", sa.Uuid(), sa.ForeignKey("shops.id"), nullable=False),
        sa.Column("business_id", sa.Uuid(), sa.ForeignKey("businesses.id"), nullable=True),
        sa.Column("app", sa.String(length=8), nullable=False),
        sa.Column("terms_pending", sa.Boolean(), server_default="false", nullable=False),
        sa.Column("shopee_shop_id", sa.BigInteger(), nullable=False),
        sa.Column("main_account_id", sa.BigInteger(), nullable=True),
        sa.Column("merchant_id", sa.BigInteger(), nullable=True),
        sa.Column("access_token", sa.Text(), nullable=False),
        sa.Column("refresh_token", sa.Text(), nullable=False),
        sa.Column("access_expires_at", sa.DateTime(), nullable=False),
        sa.Column("grant_expires_at", sa.DateTime(), nullable=True),
        sa.Column("status", sa.String(length=16), server_default="active", nullable=False),
        sa.Column("environment", sa.String(length=8), nullable=False),
        sa.Column("last_refreshed_at", sa.DateTime(), nullable=True),
        sa.Column("last_error", sa.Text(), nullable=True),
        sa.Column("created_at", sa.DateTime(), server_default=sa.func.now(), nullable=False),
        sa.PrimaryKeyConstraint("id", name="pk_shopee_credentials"),
        sa.UniqueConstraint("shop_id", "app", "environment", name="uq_shopee_credentials_grant"),
        sa.CheckConstraint("app IN ('erp', 'ads', 'ams')", name="ck_shopee_credentials_app"),
        sa.CheckConstraint(
            "status IN ('active', 'needs_reauth', 'revoked')",
            name="ck_shopee_credentials_status",
        ),
        sa.CheckConstraint(
            "environment IN ('sandbox', 'live')", name="ck_shopee_credentials_environment"
        ),
        sa.CheckConstraint(
            "app = 'ams' OR NOT terms_pending", name="ck_shopee_credentials_terms_ams_only"
        ),
    )
    op.create_index("ix_shopee_credentials_shop_id", "shopee_credentials", ["shop_id"])

    op.execute("ALTER TABLE public.shopee_credentials ENABLE ROW LEVEL SECURITY")
    op.execute("""
    CREATE POLICY shopee_credentials_select_public ON public.shopee_credentials
        FOR SELECT USING (shop_id = app_current_shop_id())
    """)
    op.execute("""
    CREATE POLICY shopee_credentials_insert_public ON public.shopee_credentials
        FOR INSERT WITH CHECK (shop_id = app_current_shop_id())
    """)
    op.execute("""
    CREATE POLICY shopee_credentials_update_public ON public.shopee_credentials
        FOR UPDATE USING (shop_id = app_current_shop_id())
        WITH CHECK (shop_id = app_current_shop_id())
    """)

    op.execute("""
    CREATE OR REPLACE FUNCTION public.enumerate_shopee_grants()
    RETURNS TABLE (
        out_grant_id uuid,
        out_shop_id uuid,
        out_app varchar,
        out_environment varchar,
        out_access_expires_at timestamp without time zone,
        out_grant_expires_at timestamp without time zone,
        out_terms_pending boolean
    )
      LANGUAGE sql
      STABLE
      SECURITY DEFINER
      SET search_path = pg_catalog, public
      AS $fn$
        SELECT c.id, c.shop_id, c.app, c.environment, c.access_expires_at,
               c.grant_expires_at, c.terms_pending
          FROM public.shopee_credentials AS c
         WHERE c.status = 'active'
         ORDER BY c.access_expires_at ASC
      $fn$;
    """)
    op.execute("REVOKE ALL ON FUNCTION public.enumerate_shopee_grants() FROM PUBLIC")
    op.execute("""
    DO $$
    BEGIN
        IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'juli_app') THEN
            GRANT SELECT, INSERT, UPDATE ON public.shopee_credentials TO juli_app;
            GRANT EXECUTE ON FUNCTION public.enumerate_shopee_grants() TO juli_app;
        END IF;
    END
    $$;
    """)
    op.execute(
        "COMMENT ON TABLE public.shopee_credentials IS 'grain: one shop x Juli Shopee app "
        "(erp/ads/ams) x environment; tokens encrypted; never read by credential_refresh_beat'"
    )


def downgrade() -> None:
    op.execute("""
    DO $$
    BEGIN
        IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'juli_app') THEN
            REVOKE ALL ON public.shopee_credentials FROM juli_app;
        END IF;
    END
    $$;
    """)
    op.execute("DROP FUNCTION IF EXISTS public.enumerate_shopee_grants()")
    op.drop_index("ix_shopee_credentials_shop_id", table_name="shopee_credentials")
    op.drop_table("shopee_credentials")
