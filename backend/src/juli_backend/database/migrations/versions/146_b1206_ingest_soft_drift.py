"""Soft-drift count per (shop, platform, dataset) on ingest_dataset_status (batch 6, T6-G)

Revision ID: 146_b1206_ingest_soft_drift
Revises: 143_order_status_nullable
Create Date: 2026-12-07

A soft drift is one part of a platform answer with an unknown shape: its fields are left out and
the rest posts (Shopee: the Connector; TikTok: the API sync). Until now only a log line. Two
nullable columns count it on the row the hard drift already uses:

- ``ingest_dataset_status.soft_drift_count`` (integer): soft drifts counted for the dataset. NULL
  until a reporter counts (unknown, never a made-up 0).
- ``ingest_dataset_status.soft_drift_at`` (timestamp, naive UTC like ``drift_at``): the last
  report that saw one.

RE-POINT NOTE: cut on 143. Migrations 144 / 145 are claimed by another session; if either merges
first, the coordinator changes ``down_revision`` below to the newest one. Nothing else here
depends on it.

EXPAND-ONLY AND REVERSIBLE: two nullable columns, no default, no data rewritten; ``juli_app``
already has SELECT / INSERT / UPDATE on the table (088), and the RLS policy is per row, so no
grant changes. ``downgrade`` drops both columns (the counts are lost by design).
"""

from __future__ import annotations

from collections.abc import Sequence

from alembic import op

revision: str = "146_b1206_ingest_soft_drift"
down_revision: str | None = "143_order_status_nullable"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.execute("ALTER TABLE public.ingest_dataset_status ADD COLUMN soft_drift_count integer")
    op.execute("ALTER TABLE public.ingest_dataset_status ADD COLUMN soft_drift_at timestamp")


def downgrade() -> None:
    op.execute("ALTER TABLE public.ingest_dataset_status DROP COLUMN soft_drift_at")
    op.execute("ALTER TABLE public.ingest_dataset_status DROP COLUMN soft_drift_count")
