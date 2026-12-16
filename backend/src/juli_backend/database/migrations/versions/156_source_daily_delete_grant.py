"""juli_app may DELETE its own shop's rows of six tables (batch 1216, D480 option a + D481)

Revision ID: 156_source_daily_delete_grant
Revises: 154_r0_sku_keyword_daily
Create Date: 2026-12-16

Three ``juli_app`` code paths DELETE from tables on which the role held SELECT / INSERT / UPDATE
only (126 / 134, policies for those verbs only), so each failed with
``permission denied for table ...`` and rolled back:

- W3.1 (``materialize._upsert_sources``): a TikTok day without A-34 blocks stores only its
  residual row, so a rebuild deletes the source rows an earlier build stored
  (``source_metrics_daily``);
- D481 (``materialize._clear_days``): a failed rule-change rebuild removes the shop's stale days
  (``shop_metrics_daily``, ``product_metrics_daily``, ``source_metrics_daily``);
- D481 (``tiktok_order_ref_rekey._rekey_table``): a raw-keyed twin of a hashed row is dropped
  (``order_lines``, ``order_settlements``, ``affiliate_lines``).

Per table: ``GRANT DELETE`` to ``juli_app`` (when the role exists, as 126 does) and
``<table>_delete_public FOR DELETE USING (shop_id = app_current_shop_id())``: the clause and the
role scoping (none, i.e. ``public``) of the table's own SELECT / UPDATE policies, so a shop
deletes only its own rows. None of the six held DELETE or a DELETE / ALL policy before.

No row is moved. 155 is claimed by a parked branch; whichever lands second re-parents.
REVERSIBLE: downgrade drops each DELETE policy and revokes DELETE only (the other verbs stay).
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
    op.execute(
        "CREATE POLICY shop_metrics_daily_delete_public ON public.shop_metrics_daily "
        "FOR DELETE USING (shop_id = app_current_shop_id())"
    )
    op.execute(
        "CREATE POLICY product_metrics_daily_delete_public ON public.product_metrics_daily "
        "FOR DELETE USING (shop_id = app_current_shop_id())"
    )
    op.execute(
        "CREATE POLICY order_lines_delete_public ON public.order_lines "
        "FOR DELETE USING (shop_id = app_current_shop_id())"
    )
    op.execute(
        "CREATE POLICY order_settlements_delete_public ON public.order_settlements "
        "FOR DELETE USING (shop_id = app_current_shop_id())"
    )
    op.execute(
        "CREATE POLICY affiliate_lines_delete_public ON public.affiliate_lines "
        "FOR DELETE USING (shop_id = app_current_shop_id())"
    )
    op.execute("""
    DO $$
    BEGIN
        IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'juli_app') THEN
            EXECUTE 'GRANT DELETE ON public.source_metrics_daily TO juli_app';
            EXECUTE 'GRANT DELETE ON public.shop_metrics_daily TO juli_app';
            EXECUTE 'GRANT DELETE ON public.product_metrics_daily TO juli_app';
            EXECUTE 'GRANT DELETE ON public.order_lines TO juli_app';
            EXECUTE 'GRANT DELETE ON public.order_settlements TO juli_app';
            EXECUTE 'GRANT DELETE ON public.affiliate_lines TO juli_app';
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
            EXECUTE 'REVOKE DELETE ON public.shop_metrics_daily FROM juli_app';
            EXECUTE 'REVOKE DELETE ON public.product_metrics_daily FROM juli_app';
            EXECUTE 'REVOKE DELETE ON public.order_lines FROM juli_app';
            EXECUTE 'REVOKE DELETE ON public.order_settlements FROM juli_app';
            EXECUTE 'REVOKE DELETE ON public.affiliate_lines FROM juli_app';
        END IF;
    END
    $$;
    """)
    op.execute(
        "DROP POLICY IF EXISTS source_metrics_daily_delete_public ON public.source_metrics_daily"
    )
    op.execute(
        "DROP POLICY IF EXISTS shop_metrics_daily_delete_public ON public.shop_metrics_daily"
    )
    op.execute(
        "DROP POLICY IF EXISTS product_metrics_daily_delete_public ON public.product_metrics_daily"
    )
    op.execute("DROP POLICY IF EXISTS order_lines_delete_public ON public.order_lines")
    op.execute("DROP POLICY IF EXISTS order_settlements_delete_public ON public.order_settlements")
    op.execute("DROP POLICY IF EXISTS affiliate_lines_delete_public ON public.affiliate_lines")
