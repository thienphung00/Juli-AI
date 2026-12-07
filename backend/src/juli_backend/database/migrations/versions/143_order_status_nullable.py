"""An unknown order status is stored as NULL (batch-1204 T8-5, owner #323 / #327)

Revision ID: 143_order_status_nullable
Revises: 142_campaign_price_source
Create Date: 2026-12-05

``order_lines.status`` was NOT NULL, so a status text no mapping knows had to be stored as a
guess (``in_transit`` when paid, else ``pending``). It is now stored as NULL and read as unknown
(``OrderStatus.UNKNOWN``): counted in đơn and GMV, no fee, no profit, shown "-". The CHECK
``ck_order_lines_status`` already lets NULL through (a NULL check is not false), so it stays.

EXPAND-ONLY: one constraint dropped, no data rewritten. ``downgrade`` writes the old guess back
explicitly (``in_transit`` when the line has a payment time, else ``pending``) and restores NOT
NULL; the unknown marker is lost on downgrade by design.
"""

from __future__ import annotations

from collections.abc import Sequence

from alembic import op

revision: str = "143_order_status_nullable"
down_revision: str | None = "142_campaign_price_source"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.execute("ALTER TABLE public.order_lines ALTER COLUMN status DROP NOT NULL")


def downgrade() -> None:
    op.execute(
        "UPDATE public.order_lines SET status = "
        "CASE WHEN paid_at IS NOT NULL THEN 'in_transit' ELSE 'pending' END "
        "WHERE status IS NULL"
    )
    op.execute("ALTER TABLE public.order_lines ALTER COLUMN status SET NOT NULL")
