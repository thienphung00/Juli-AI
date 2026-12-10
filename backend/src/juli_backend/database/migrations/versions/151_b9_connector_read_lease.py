"""One reader computer per shop per VN day: the Connector read lease (batch 9 t2, R2-4, D417)

Revision ID: 151_b9_connector_read_lease
Revises: 150_b8_sample_shop_reload_fn
Create Date: 2026-12-10

The Connector's daily request budget (800, D417) lives in each computer's browser storage, so
three paired computers of one shop could each spend it on one day. The read-days call now hands
ONE computer (ingest token) the day's reads: ``services/ingest/read_lease.py``.

- ``shopee_connector_state.read_lease_token_id`` -- nullable: the token that holds the reads of
  ``read_lease_day``.
- ``shopee_connector_state.read_lease_day`` -- nullable: the GMT+7 day of the lease.
- ``shopee_connector_state.read_lease_seen_at`` -- nullable, UTC naive: when the holder last asked.

The table is tenant-direct with RLS and ``juli_app`` SELECT / INSERT / UPDATE since 128; nothing
new to grant.

EXPAND-ONLY AND REVERSIBLE: three nullable columns, no row is moved.
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "151_b9_connector_read_lease"
down_revision: str | None = "150_b8_sample_shop_reload_fn"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

TABLE = "shopee_connector_state"


def upgrade() -> None:
    op.add_column(TABLE, sa.Column("read_lease_token_id", sa.Uuid(), nullable=True))
    op.add_column(TABLE, sa.Column("read_lease_day", sa.Date(), nullable=True))
    op.add_column(TABLE, sa.Column("read_lease_seen_at", sa.DateTime(), nullable=True))


def downgrade() -> None:
    op.drop_column(TABLE, "read_lease_seen_at")
    op.drop_column(TABLE, "read_lease_day")
    op.drop_column(TABLE, "read_lease_token_id")
