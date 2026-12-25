"""juli_app may change a competitor pin in place: GRANT UPDATE + its RLS policy (ETL-I2, Q232)

Revision ID: 163_etl_i2_pins_update
Revises: 161_etl_i1_market_raw
Create Date: 2026-12-23

161 created ``shop_competitor_pins`` with ``juli_app`` SELECT and INSERT only and RLS policies
for SELECT and INSERT (ask Q232: no UPDATE without a registered call site). ETL-I2's writer,
``features/market/repositories/competitor_pins.py``, pins or removes one competitor with
``INSERT ... ON CONFLICT (shop_id, platform, platform_shop_id, coalesce(platform_item_id, ''))
DO UPDATE``: setting the same competitor again flips its action in place (pin <-> remove).
That needs the UPDATE privilege AND an UPDATE policy (a grant on an RLS table without a policy
for the verb touches 0 rows): the policy is the same tenant rule as 161's,
``shop_id = app_current_shop_id()``, on both the old and the new row. The call site is in
``tests/unit/test_juli_app_grants_cover_mutations.py`` ``GRANT_REQUIRED``.

The write runs as ``juli_app`` in the shop's scope, not under ``ops_role``: no ``juli_ops``
grant or policy is needed. No row is touched; no DELETE (the row keeps its history).
REVERSIBLE: downgrade drops the policy and revokes UPDATE, back to exactly 161's state.
Literal SQL only (no f-strings, bandit B608).
"""

from __future__ import annotations

from collections.abc import Sequence

from alembic import op

revision: str = "163_etl_i2_pins_update"
down_revision: str | None = "161_etl_i1_market_raw"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.execute("""
    CREATE POLICY shop_competitor_pins_update_public ON public.shop_competitor_pins
        FOR UPDATE USING (shop_id = app_current_shop_id())
        WITH CHECK (shop_id = app_current_shop_id())
    """)
    op.execute("""
    DO $$
    BEGIN
        IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'juli_app') THEN
            GRANT UPDATE ON public.shop_competitor_pins TO juli_app;
        END IF;
    END
    $$;
    """)


def downgrade() -> None:
    op.execute("""
    DO $$
    BEGIN
        IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'juli_app') THEN
            REVOKE UPDATE ON public.shop_competitor_pins FROM juli_app;
        END IF;
    END
    $$;
    """)
    op.execute(
        "DROP POLICY IF EXISTS shop_competitor_pins_update_public ON public.shop_competitor_pins"
    )
