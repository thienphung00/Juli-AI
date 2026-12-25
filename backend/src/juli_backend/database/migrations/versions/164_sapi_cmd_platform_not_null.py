"""campaign_metrics_daily.platform NOT NULL (SAPI-161, D555, D559, D577, D613)

Revision ID: 164_sapi_cmd_platform_not_null
Revises: 160_revoke_campaigns_update
Create Date: 2026-12-23

Migration 158 added ``platform`` nullable, with two CHECKs that let a row keep NULL
(``platform IS NULL OR ...`` and ``source IS NULL OR platform IS NOT NULL``). Every writer now
names its platform, and the table holds no row: the D551 read-only count found 0 rows and
``n_tup_ins`` 0 (never inserted), ``work/batch-1218-shopee-api-w3/evidence/m160/``. So, per
D555 / D559 (owner and coordinator 2026-12-21):

- ``platform`` becomes NOT NULL;
- both CHECKs keep their names and become ``platform IN ('shopee', 'tiktok')`` (no NULL escape).

MAINTENANCE WINDOW (D577, D613): the deploy's additive-only gate refuses SET NOT NULL, so the owner
runs this upgrade by hand on prod (workers and Connector sync paused) before the deploy tag, the
134/136 way; the table still held 0 rows on 2026-12-23 (read-only recheck, ``work/
batch-1222-w4-cleanup-2/evidence/sapi-164/``). Numbered 164 on parent 160 (orchestrator, D613).

CONSTRAINT-ONLY AND REVERSIBLE: no row is read, moved or backfilled (nothing to backfill); the
downgrade restores the 158 texts and drops NOT NULL. RLS and grants are unchanged.
"""

from __future__ import annotations

from collections.abc import Sequence

from alembic import op

revision: str = "164_sapi_cmd_platform_not_null"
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
        "set on every row (NOT NULL since migration 164)'"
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
