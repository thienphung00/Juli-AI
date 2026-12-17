"""TikTok ads in silver: campaign_metrics_daily gains platform and business_id (R0, D467, D471)

Revision ID: 158_b12_tiktok_ads_daily
Revises: 157_r1_sale_calendar
Create Date: 2026-12-15 (parked as 155; renumbered 158 by ETL-B12, 2026-12-17)

The daily TikTok ads job (``services/ingest/tiktok_ads.py``, Celery ``tiktok-ads-daily``) writes
one row per TikTok campaign per day into ``campaign_metrics_daily`` with ``source = 'api'``.
D467: every silver row carries its shop, business and platform, so the table gains:

- ``platform`` (``shopee`` | ``tiktok``), CHECKed; NULL only on a row stored before 158;
- ``business_id`` (``businesses.id``), the shop's business at write time;
- a CHECK that an API row (``source`` set) always names its platform.

``roas_target``, ``currency`` and ``source IN ('api')`` already exist (migration 153).
RLS is unchanged (tenant-direct, ``shop_id = app_current_shop_id()``, migration 140) and so are
``juli_app``'s grants on ``campaign_metrics_daily`` (SELECT, INSERT, UPDATE, DELETE): the new
columns inherit both.

Owner Q153 (2026-12-15): when TikTok rejects an advertiser token the daily job marks the grant
``needs_reauth`` (``TikTokBusinessGrantRepo.mark_needs_reauth``), so the seller sees "Kết nối
lại". ``juli_app`` gains ``UPDATE (status, last_error)`` on ``tiktok_business_grants``, a column
grant only (the 103 / 152 precedent): it can never rewrite a token. The UPDATE policy keyed to
the shop scope already exists (migration 153).

EXPAND-ONLY AND REVERSIBLE: nullable columns and CHECKs that hold for every existing row; no row
is moved (rows written before 158 keep NULL; nothing reads them by platform yet); the column
grant is revoked on downgrade.
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "158_b12_tiktok_ads_daily"
down_revision: str | None = "157_r1_sale_calendar"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("campaign_metrics_daily", sa.Column("platform", sa.String(length=16)))
    op.add_column(
        "campaign_metrics_daily",
        sa.Column("business_id", sa.Uuid(), sa.ForeignKey("businesses.id"), nullable=True),
    )
    op.create_check_constraint(
        "ck_campaign_metrics_daily_platform",
        "campaign_metrics_daily",
        "platform IS NULL OR platform IN ('shopee', 'tiktok')",
    )
    op.create_check_constraint(
        "ck_campaign_metrics_daily_source_platform",
        "campaign_metrics_daily",
        "source IS NULL OR platform IS NOT NULL",
    )
    op.execute(
        "COMMENT ON COLUMN public.campaign_metrics_daily.platform IS 'shopee or tiktok; set on "
        "every Business API row (R0); NULL only on a row stored before migration 158'"
    )
    op.execute("""
    DO $$
    BEGIN
        IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'juli_app') THEN
            GRANT UPDATE (status, last_error) ON public.tiktok_business_grants TO juli_app;
        END IF;
    END
    $$;
    """)


def downgrade() -> None:
    op.execute("""
    DO $$
    BEGIN
        IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'juli_app') THEN
            REVOKE UPDATE (status, last_error) ON public.tiktok_business_grants FROM juli_app;
        END IF;
    END
    $$;
    """)
    op.drop_constraint("ck_campaign_metrics_daily_source_platform", "campaign_metrics_daily")
    op.drop_constraint("ck_campaign_metrics_daily_platform", "campaign_metrics_daily")
    op.drop_column("campaign_metrics_daily", "business_id")
    op.drop_column("campaign_metrics_daily", "platform")
