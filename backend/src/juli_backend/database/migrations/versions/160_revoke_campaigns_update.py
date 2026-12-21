"""juli_app no longer UPDATEs campaigns: revoke the grant 058 gave it (ETL-D1, D561)

Revision ID: 160_revoke_campaigns_update
Revises: 159_sapi_shopee_credentials
Create Date: 2026-12-21

058 granted ``UPDATE ON public.campaigns`` to ``juli_app`` for one call site,
``services/feedback/outcome_ingest.py`` (``campaign.status = "completed"``). ETL-D1 (D554) removed
that service with the caller-less routes that reached it, so nothing in the runtime UPDATEs
``campaigns`` any more and the grant is unused privilege: least privilege takes it back
(``tests/integration/test_migrations.py::test_no_public_table_holds_update_beyond_its_call_site``).

Only UPDATE goes; 043's SELECT / INSERT stay. Guarded on the role and the table, as 058 is, so a
database without either is left alone. No row is touched.
REVERSIBLE: downgrade grants UPDATE back, exactly as 058 did.
"""

from __future__ import annotations

from collections.abc import Sequence

from alembic import op

revision: str = "160_revoke_campaigns_update"
down_revision: str | None = "159_sapi_shopee_credentials"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.execute("""
    DO $$
    BEGIN
        IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'juli_app')
           AND EXISTS (
             SELECT 1 FROM pg_tables WHERE schemaname = 'public' AND tablename = 'campaigns'
           ) THEN
            EXECUTE 'REVOKE UPDATE ON public.campaigns FROM juli_app';
        END IF;
    END
    $$;
    """)


def downgrade() -> None:
    op.execute("""
    DO $$
    BEGIN
        IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'juli_app')
           AND EXISTS (
             SELECT 1 FROM pg_tables WHERE schemaname = 'public' AND tablename = 'campaigns'
           ) THEN
            EXECUTE 'GRANT UPDATE ON public.campaigns TO juli_app';
        END IF;
    END
    $$;
    """)
