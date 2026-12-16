"""juli_app may DELETE its own shop's rows of source_metrics_daily (batch 1216, D480 option a)

Revision ID: 156_source_daily_delete_grant
Revises: 154_r0_sku_keyword_daily
Create Date: 2026-12-16

W3.1 (``materialize._upsert_sources``): a TikTok day without A-34 blocks stores only its
residual row (``chenh_lech_nguon``), so a rebuild DELETEs the source rows an earlier build stored
for that day. ``juli_app`` held SELECT / INSERT / UPDATE on ``source_metrics_daily`` (126, renamed
by 134) with policies for those verbs only, so every such rebuild failed with
``permission denied for table source_metrics_daily`` and rolled back.

- ``GRANT DELETE`` to ``juli_app`` (when the role exists, as 126 does);
- ``source_metrics_daily_delete_public``: ``FOR DELETE USING (shop_id = app_current_shop_id())``,
  the clause of the table's SELECT / UPDATE policies (126 ``_CLAUSES``), so a shop deletes only
  its own rows.

No row is moved. 155 is claimed by a parked branch; whichever lands second re-parents.
REVERSIBLE: downgrade drops the policy and revokes DELETE only (the other verbs stay).
"""

from __future__ import annotations

from collections.abc import Sequence

from alembic import op

revision: str = "156_source_daily_delete_grant"
down_revision: str | None = "154_r0_sku_keyword_daily"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.execute(
        "CREATE POLICY source_metrics_daily_delete_public ON public.source_metrics_daily "
        "FOR DELETE USING (shop_id = app_current_shop_id())"
    )
    op.execute("""
    DO $$
    BEGIN
        IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'juli_app') THEN
            EXECUTE 'GRANT DELETE ON public.source_metrics_daily TO juli_app';
        END IF;
    END
    $$;
    """)


def downgrade() -> None:
    op.execute("""
    DO $$
    BEGIN
        IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'juli_app') THEN
            EXECUTE 'REVOKE DELETE ON public.source_metrics_daily FROM juli_app';
        END IF;
    END
    $$;
    """)
    op.execute(
        "DROP POLICY IF EXISTS source_metrics_daily_delete_public ON public.source_metrics_daily"
    )
