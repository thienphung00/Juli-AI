"""campaign_metrics_daily.platform NOT NULL (batch 1218, SAPI-R2, D555, D559)

Revision ID: 161_sapi_cmd_platform_not_null
Revises: 160_revoke_campaigns_update
Create Date: 2026-12-21

Migration 158 added ``platform`` nullable, with two CHECKs that let a row keep NULL
(``platform IS NULL OR ...`` and ``source IS NULL OR platform IS NOT NULL``). Every writer now
names its platform, and the table holds no row: the D551 read-only count found 0 rows and
``n_tup_ins`` 0 (never inserted), ``work/batch-1218-shopee-api-w3/evidence/m160/``. So, per
D555 / D559 (owner and coordinator 2026-12-21):

- ``platform`` becomes NOT NULL;
- both CHECKs keep their names and become ``platform IN ('shopee', 'tiktok')`` (no NULL escape).

CONSTRAINT-ONLY AND REVERSIBLE: no row is read, moved or backfilled (nothing to backfill); the
downgrade restores the 158 texts and drops NOT NULL. RLS and grants are unchanged.
"""

from __future__ import annotations

from collections.abc import Sequence

from alembic import op

revision: str = "161_sapi_cmd_platform_not_null"
down_revision: str | None = "160_revoke_campaigns_update"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.execute("ALTER TABLE public.campaign_metrics_daily ALTER COLUMN platform SET NOT NULL")
    op.execute(
        "ALTER TABLE public.campaign_metrics_daily "
        "DROP CONSTRAINT ck_campaign_metrics_daily_platform, "
        "ADD CONSTRAINT ck_campaign_metrics_daily_platform "
        "CHECK (platform IN ('shopee', 'tiktok'))"
    )
    op.execute(
        "ALTER TABLE public.campaign_metrics_daily "
        "DROP CONSTRAINT ck_campaign_metrics_daily_source_platform, "
        "ADD CONSTRAINT ck_campaign_metrics_daily_source_platform "
        "CHECK (platform IN ('shopee', 'tiktok'))"
    )
    op.execute(
        "COMMENT ON COLUMN public.campaign_metrics_daily.platform IS 'shopee or tiktok; "
        "set on every row (NOT NULL since migration 161)'"
    )


def downgrade() -> None:
    op.execute(
        "COMMENT ON COLUMN public.campaign_metrics_daily.platform IS 'shopee or tiktok; set on "
        "every Business API row (R0); NULL only on a row stored before migration 158'"
    )
    op.execute(
        "ALTER TABLE public.campaign_metrics_daily "
        "DROP CONSTRAINT ck_campaign_metrics_daily_source_platform, "
        "ADD CONSTRAINT ck_campaign_metrics_daily_source_platform "
        "CHECK (source IS NULL OR platform IS NOT NULL)"
    )
    op.execute(
        "ALTER TABLE public.campaign_metrics_daily "
        "DROP CONSTRAINT ck_campaign_metrics_daily_platform, "
        "ADD CONSTRAINT ck_campaign_metrics_daily_platform "
        "CHECK (platform IS NULL OR platform IN ('shopee', 'tiktok'))"
    )
    op.execute("ALTER TABLE public.campaign_metrics_daily ALTER COLUMN platform DROP NOT NULL")
