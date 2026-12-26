"""ETL-B3 engine inputs: affiliate GMV and orders on metric_windows (D688)

Revision ID: 168_b3_signal_inputs
Revises: 167_reads2_listing_history
Create Date: 2026-12-26

The bottleneck engine's affiliate rows (Shop · Affiliate: commission ratio over its ceiling while
affiliate orders don't grow; Product · Affiliate: commission rate at or above the margin before
commission) need the affiliate channel's GMV and đơn per window. They come from the channel tables
(``product_channel_metrics_daily`` / ``shop_channel_metrics_daily``, channel ``affiliate``), never
from order lines; the windows step (``jobs/metric_windows``) sums them like every window field.

- ``affiliate_gmv`` numeric(18, 2), ``affiliate_orders`` bigint, both NULL = unknown (a day of
  the window with order data has no channel row), never 0.
- Same table, same one writer (DELETE + INSERT): no grant or policy change, no UPDATE.
- Rows written before this migration read NULL (unknown) until the windows are rebuilt
  (``scripts/rebuild_metric_windows.py``).

Literal SQL only. 168 was claimed for this track; it chains on the head of its base (162) and the
coordinator re-parents it if another revision lands first. The deferred 101 tail follows it.
EXPAND-ONLY AND REVERSIBLE: two nullable columns, no row moves; downgrade drops them.
"""

from __future__ import annotations

from collections.abc import Sequence

from alembic import op

revision: str = "168_b3_signal_inputs"
down_revision: str | None = "167_reads2_listing_history"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.execute(
        "ALTER TABLE public.metric_windows ADD COLUMN IF NOT EXISTS affiliate_gmv numeric(18, 2)"
    )
    op.execute("ALTER TABLE public.metric_windows ADD COLUMN IF NOT EXISTS affiliate_orders bigint")


def downgrade() -> None:
    op.execute("ALTER TABLE public.metric_windows DROP COLUMN IF EXISTS affiliate_orders")
    op.execute("ALTER TABLE public.metric_windows DROP COLUMN IF EXISTS affiliate_gmv")
