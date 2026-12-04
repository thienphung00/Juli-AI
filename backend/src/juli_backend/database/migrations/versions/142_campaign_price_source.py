"""Campaign facts on item snapshots, price source on order lines (batch-1204 T1, owner #317)

Revision ID: 142_campaign_price_source
Revises: 136_drop_t5_compat_views
Create Date: 2026-12-04

RE-POINT NOTE: cut on the tree's head, ``136_drop_t5_compat_views`` (its file number is old, it
chains after 140). Migration 141 (another session) lands first; the coordinator changes
``down_revision`` below to ``141``'s revision id in the integration step. Nothing else in this
file depends on it.

Discount cost (Ưu đãi) without the order file. A Connector order line has no list price, so the
backend joins the line to the catalogue price history as of the order time. The accept rule needs
the campaign the Seller Centre product list reports (``promotion_detail.ongoing_campaigns[]``):

- ``platform_item_snapshots.promo_campaign_type`` (smallint): Shopee's ``campaign_type`` (3, 4, 8,
  11 seen; the meanings are unmapped, so it only proves "a known campaign type").
- ``platform_item_snapshots.promo_campaign_price`` (numeric 18,2): the campaign's
  ``promotion_price``; the lowest one when a model is in 2 or more campaigns.
- ``platform_item_snapshots.promo_campaign_count`` (smallint): how many ongoing campaigns the
  model had. The window itself reuses ``promo_start`` / ``promo_end``.
- ``platform_item_snapshots.last_confirmed_at`` (timestamp, naive UTC like ``captured_at``): the
  latest read that saw the state UNCHANGED. Snapshots are insert-on-change, so without it a price
  or campaign that stays put for more than the 3-day stale limit would make every later order
  unknown. An unchanged read now updates this column instead of inserting (owner, 04/12). The
  table was append-only for ``juli_app``; this migration grants it UPDATE on this ONE column (and
  the matching RLS policy), nothing else becomes updatable.
- ``order_lines.price_source`` (varchar 16): ``as_of_snapshot`` on a line whose list price Juli
  derived from the snapshots (auditable); NULL on every line the source stated itself.

EXPAND-ONLY AND REVERSIBLE: five nullable columns, no default, no data rewritten (the recompute
job fills them after deploy), one column-level UPDATE grant and its policy. ``downgrade`` revokes
and drops them.
"""

from __future__ import annotations

from collections.abc import Sequence

from alembic import op

revision: str = "142_campaign_price_source"
down_revision: str | None = "136_drop_t5_compat_views"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.execute("ALTER TABLE public.platform_item_snapshots ADD COLUMN promo_campaign_type smallint")
    op.execute(
        "ALTER TABLE public.platform_item_snapshots ADD COLUMN promo_campaign_price numeric(18, 2)"
    )
    op.execute(
        "ALTER TABLE public.platform_item_snapshots ADD COLUMN promo_campaign_count smallint"
    )
    op.execute("ALTER TABLE public.platform_item_snapshots ADD COLUMN last_confirmed_at timestamp")
    op.execute("ALTER TABLE public.order_lines ADD COLUMN price_source varchar(16)")
    # the table is append-only for juli_app (112); an unchanged read may now confirm a row: UPDATE
    # on this one column, same shop scope as the INSERT policy
    op.execute(
        "CREATE POLICY platform_item_snapshots_update_public ON public.platform_item_snapshots "
        "FOR UPDATE USING (shop_id = app_current_shop_id()) "
        "WITH CHECK (shop_id = app_current_shop_id())"
    )
    op.execute("""
    DO $$
    BEGIN
        IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'juli_app') THEN
            GRANT UPDATE (last_confirmed_at) ON public.platform_item_snapshots TO juli_app;
        END IF;
    END
    $$;
    """)


def downgrade() -> None:
    op.execute("""
    DO $$
    BEGIN
        IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'juli_app') THEN
            REVOKE UPDATE (last_confirmed_at) ON public.platform_item_snapshots FROM juli_app;
        END IF;
    END
    $$;
    """)
    op.execute(
        "DROP POLICY IF EXISTS platform_item_snapshots_update_public "
        "ON public.platform_item_snapshots"
    )
    op.execute("ALTER TABLE public.platform_item_snapshots DROP COLUMN last_confirmed_at")
    op.execute("ALTER TABLE public.order_lines DROP COLUMN price_source")
    op.execute("ALTER TABLE public.platform_item_snapshots DROP COLUMN promo_campaign_count")
    op.execute("ALTER TABLE public.platform_item_snapshots DROP COLUMN promo_campaign_price")
    op.execute("ALTER TABLE public.platform_item_snapshots DROP COLUMN promo_campaign_type")
