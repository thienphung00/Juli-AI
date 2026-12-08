"""TikTok shop id listing for the order-ref re-key + api_read_count (batch 7, track D)

Revision ID: 148_b7_tiktok_rekey_readcount
Revises: 147_b7_ads_types
Create Date: 2026-12-08

Two additive changes (owner D373):

- ``public.enumerate_tiktok_shop_ids()``: ids of every active TikTok shop, whatever its credential
  state (also ``needs_reauth`` / disconnected), so the bulk order-ref re-key (b6-gap-rekey-
  unpollable) reaches shops the poller skips. Read-only, ids only, ``SECURITY DEFINER`` with a
  pinned ``search_path``, EXECUTE revoked from PUBLIC and granted to ``juli_app`` (migration 074's
  pattern). Each shop is then re-read under its own shop scope.
- ``ingest_dataset_status.api_read_count`` (integer, nullable): finished TikTok API reads per
  dataset. It is the DENOMINATOR of the soft-drift rate Ops shows (``soft_drift_count`` /
  ``api_read_count``). NULL = not counted yet (unknown, never a made-up 0).

RE-POINT NOTE: ``down_revision`` is the placeholder id of track 7-B's migration 147 (ads types),
which did not exist yet when this was cut; the coordinator re-points it if 147's id differs.

EXPAND-ONLY AND REVERSIBLE: one nullable column and one function; no data rewritten, no new table
grant (juli_app already has SELECT / INSERT / UPDATE on the table, 088). ``downgrade`` drops both.
"""

from __future__ import annotations

from collections.abc import Sequence

from alembic import op

revision: str = "148_b7_tiktok_rekey_readcount"
down_revision: str | None = "147_b7_ads_types"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.execute("ALTER TABLE public.ingest_dataset_status ADD COLUMN api_read_count integer")
    op.execute("""
    CREATE OR REPLACE FUNCTION public.enumerate_tiktok_shop_ids()
    RETURNS TABLE (out_shop_id uuid)
      LANGUAGE sql
      STABLE
      SECURITY DEFINER
      SET search_path = pg_catalog, public
      AS $fn$
        SELECT s.id
          FROM public.shops AS s
         WHERE s.platform = 'tiktok'
           AND s.is_active IS DISTINCT FROM false
         ORDER BY s.id
      $fn$;
    """)
    op.execute("REVOKE ALL ON FUNCTION public.enumerate_tiktok_shop_ids() FROM PUBLIC")
    op.execute("""
    DO $$
    BEGIN
        IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'juli_app') THEN
            EXECUTE 'GRANT EXECUTE ON FUNCTION public.enumerate_tiktok_shop_ids() TO juli_app';
        END IF;
    END
    $$;
    """)


def downgrade() -> None:
    op.execute("DROP FUNCTION IF EXISTS public.enumerate_tiktok_shop_ids()")
    op.execute("ALTER TABLE public.ingest_dataset_status DROP COLUMN api_read_count")
