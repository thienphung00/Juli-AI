"""TikTok ads in silver: campaign_metrics_daily gains platform and business_id (R0, D467, D471)

Revision ID: 155_r0_tiktok_ads_daily
Revises: 154_r0_sku_keyword_daily
Create Date: 2026-12-15

The daily TikTok ads job (``services/ingest/tiktok_ads.py``, Celery ``tiktok-ads-daily``) writes
one row per TikTok campaign per day into ``campaign_metrics_daily`` with ``source = 'api'``.
D467: every silver row carries its shop, business and platform, so the table gains:

- ``platform`` (``shopee`` | ``tiktok``), CHECKed; NULL only on a row stored before 155;
- ``business_id`` (``businesses.id``), the shop's business at write time;
- a CHECK that an API row (``source`` set) always names its platform.

``roas_target``, ``currency`` and ``source IN ('api')`` already exist (migration 153).
RLS is unchanged (tenant-direct, ``shop_id = app_current_shop_id()``, migration 140) and so are
``juli_app``'s grants (SELECT, INSERT, UPDATE, DELETE): new columns inherit both.

EXPAND-ONLY AND REVERSIBLE: nullable columns and CHECKs that hold for every existing row; no row
is moved (rows written before 155 keep NULL; nothing reads them by platform yet).
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "155_r0_tiktok_ads_daily"
down_revision: str | None = "154_r0_sku_keyword_daily"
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
        "every Business API row (R0); NULL only on a row stored before migration 155'"
    )


def downgrade() -> None:
    op.drop_constraint("ck_campaign_metrics_daily_source_platform", "campaign_metrics_daily")
    op.drop_constraint("ck_campaign_metrics_daily_platform", "campaign_metrics_daily")
    op.drop_column("campaign_metrics_daily", "business_id")
    op.drop_column("campaign_metrics_daily", "platform")
