"""The platform sale calendar as data (batch 1215 R1-S1, D470, D484 Q2/Q9, D487)

Revision ID: 157_r1_sale_calendar
Revises: 156_source_daily_delete_grant
Create Date: 2026-12-17

``sale_calendar``: one row per platform campaign span (platform, name, kind, start_day, end_day,
peak_day, source). ``start``/``end`` are ``start_day``/``end_day`` (``end`` is an SQL keyword).
Every day of a span is a sale day; ``peak_day`` is informational. Read by ``facts/calendar.py``
only (table first, base rules for a year with no row).

Platform reference data, no shop data: classified ``non_tenant`` with 112's reference shape
(``platform_fee_formulas``): RLS on, ``juli_ops`` writes (one ALL policy), ``juli_app`` reads
(one SELECT policy), nothing for PUBLIC / anon / authenticated.

No row is written here: the additive deploy gate refuses an INSERT in a migration. The base rows
for a (platform, year) with no row are added by the daily sale-calendar check as ``juli_ops``
(``facts.calendar.ensure_base_rows``); until then the reader answers from the same base rules.

EXPAND-ONLY AND REVERSIBLE: one new table; downgrade drops it.
"""

from __future__ import annotations

from collections.abc import Sequence

from alembic import op

revision: str = "157_r1_sale_calendar"
down_revision: str | None = "156_source_daily_delete_grant"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.execute("""
    CREATE TABLE public.sale_calendar (
        id uuid NOT NULL DEFAULT gen_random_uuid(),
        platform varchar(16) NOT NULL,
        name varchar(128) NOT NULL,
        kind varchar(16) NOT NULL,
        start_day date NOT NULL,
        end_day date NOT NULL,
        peak_day date NULL,
        source varchar(255) NOT NULL,
        created_at timestamptz NOT NULL DEFAULT now(),
        updated_at timestamptz NOT NULL DEFAULT now(),
        CONSTRAINT pk_sale_calendar PRIMARY KEY (id),
        CONSTRAINT uq_sale_calendar_key UNIQUE (platform, kind, start_day),
        CONSTRAINT ck_sale_calendar_platform CHECK (platform IN ('shopee', 'tiktok')),
        CONSTRAINT ck_sale_calendar_kind
            CHECK (kind IN ('mega', 'mid-month', 'payday', 'tet', 'other')),
        CONSTRAINT ck_sale_calendar_span CHECK (end_day >= start_day),
        CONSTRAINT ck_sale_calendar_peak
            CHECK (peak_day IS NULL OR (peak_day >= start_day AND peak_day <= end_day))
    )
    """)
    op.execute("ALTER TABLE public.sale_calendar ENABLE ROW LEVEL SECURITY")
    op.execute(
        "CREATE POLICY sale_calendar_ops_all ON public.sale_calendar FOR ALL TO juli_ops "
        "USING (true) WITH CHECK (true)"
    )
    op.execute(
        "CREATE POLICY sale_calendar_app_select ON public.sale_calendar FOR SELECT TO juli_app "
        "USING (true)"
    )
    op.execute("REVOKE ALL ON public.sale_calendar FROM PUBLIC")
    op.execute("""
    DO $$
    BEGIN
        IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'anon') THEN
            EXECUTE 'REVOKE ALL ON public.sale_calendar FROM anon';
        END IF;
        IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'authenticated') THEN
            EXECUTE 'REVOKE ALL ON public.sale_calendar FROM authenticated';
        END IF;
        IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'juli_app') THEN
            EXECUTE 'GRANT SELECT ON public.sale_calendar TO juli_app';
        END IF;
        IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'juli_ops') THEN
            EXECUTE 'GRANT SELECT, INSERT, UPDATE ON public.sale_calendar TO juli_ops';
        END IF;
    END
    $$;
    """)


def downgrade() -> None:
    op.execute("DROP TABLE IF EXISTS public.sale_calendar")
