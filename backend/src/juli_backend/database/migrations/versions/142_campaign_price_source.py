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
- ``order_lines.price_source`` (varchar 16): ``as_of_snapshot`` on a line whose list price Juli
  derived from the snapshots (auditable); NULL on every line the source stated itself.

EXPAND-ONLY AND REVERSIBLE: four nullable columns, no default, no data rewritten (the recompute
job fills them after deploy). ``downgrade`` drops the four. The additive gate tolerates both.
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
    op.execute("ALTER TABLE public.order_lines ADD COLUMN price_source varchar(16)")


def downgrade() -> None:
    op.execute("ALTER TABLE public.order_lines DROP COLUMN price_source")
    op.execute("ALTER TABLE public.platform_item_snapshots DROP COLUMN promo_campaign_count")
    op.execute("ALTER TABLE public.platform_item_snapshots DROP COLUMN promo_campaign_price")
    op.execute("ALTER TABLE public.platform_item_snapshots DROP COLUMN promo_campaign_type")
