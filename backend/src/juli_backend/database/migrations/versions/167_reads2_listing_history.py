"""product_snapshots: TikTok attribute values and per-SKU stock (D665, batch-1222-w4-reads-2 t2)

Revision ID: 167_reads2_listing_history
Revises: 163_etl_i2_pins_update
Create Date: 2026-12-25

``product_snapshots`` stored a product's attributes only as ``attributes_hash`` and no stock.
Two nullable JSONB columns keep what the TikTok product read already holds in memory (no new
TikTok call):

- ``attribute_values``: ``{attribute name: [value names]}`` as read. ``attributes_hash`` already
  hashes them, so they change nothing in the "changed?" decision.
- ``sku_stock``: ``{sku_id: total quantity over warehouses}``, as read with the snapshot. Not part
  of ``state_hash``: a stock move alone writes no snapshot.

The Shopee half of the track (title / variation-name history) uses the existing
``platform_item_snapshots.title`` column: no schema change there.

ADDITIVE AND REVERSIBLE: two nullable columns, no default, no backfill, no row touched (rows
before 167 keep NULL). The table's grants (``juli_app`` SELECT, INSERT: append-only) and RLS
cover the new columns unchanged. Downgrade drops both columns. Literal SQL only.
"""

from __future__ import annotations

from collections.abc import Sequence

from alembic import op

revision: str = "167_reads2_listing_history"
down_revision: str | None = "163_etl_i2_pins_update"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.execute(
        "ALTER TABLE public.product_snapshots "
        'ADD COLUMN IF NOT EXISTS "attribute_values" JSONB, '
        'ADD COLUMN IF NOT EXISTS "sku_stock" JSONB'
    )
    op.execute(
        "COMMENT ON COLUMN public.product_snapshots.attribute_values IS 'attribute values as "
        "read, {attribute name: [value names]}; NULL before migration 167 or when the read had "
        "none; part of attributes_hash, never of state_hash'"
    )
    op.execute(
        "COMMENT ON COLUMN public.product_snapshots.sku_stock IS 'per-SKU total stock over "
        "warehouses, {sku_id: quantity}, as read with the snapshot; NULL before migration 167; "
        "not part of state_hash'"
    )


def downgrade() -> None:
    op.execute(
        "ALTER TABLE public.product_snapshots "
        "DROP COLUMN IF EXISTS sku_stock, "
        "DROP COLUMN IF EXISTS attribute_values"
    )
