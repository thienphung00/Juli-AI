"""The one card table and the one plan state table: decision_cards, decision_plans (ETL-R5)

Revision ID: 169_r5_decision_cards
Revises: 167_reads2_listing_history
Create Date: 2026-12-26

Spec G-1217-etl-two-platform v10 §6.4: L4 is one card table and L5a one plan state table (D708
asks 4 and 6, D690, Q271, Q273, D684 rule 5).

- ``decision_cards``: one row per card, the same id as its ``shop_proposals`` and
  ``action_cards`` rows (the legacy mirror until R6). The D690 key is (shop_id, platform, level,
  item_id, metric); ``uq_decision_cards_open_engine_key`` keeps at most one open card per key
  among ``key_enforced`` cards (D714): only the bottleneck engine's creation path sets it, and
  only on an engine card with a metric; backfilled, queued reco-engine, manual and Chat cards
  are written false, so queued same-metric cards all migrate.
  One ``status`` column (the ten statuses of ``domains.decisions.states``); the quá hạn and
  closed lifecycle markers are typed columns; the ``action_cards`` fields fold in.
- ``decision_plans`` / ``decision_plan_cards``: the Shopee plan (``shop_reco_plans``) and its
  cards (``shop_reco_plan_cards``), Q273.
- ``decision_read_switches``: one row per shop that reads ``decision_cards`` (Q278 answer A);
  only the backfill inserts it, after matching counts. SELECT and INSERT only.
- ``business_id`` (nullable FK, as ``shops.business_id``) on all four (D684 rule 5).
- RLS tenant-direct on ``shop_id = app_current_shop_id()``: SELECT, INSERT and UPDATE policies
  (the writer moves status in place, as ``shop_proposals``); ``juli_app`` gets the same verbs
  when the role exists. No DELETE.

Literal SQL only. EXPAND-ONLY AND REVERSIBLE: four new tables, no existing row moves (the
backfill is the per-shop chain step ``decisions_backfill``); downgrade drops the four.
"""

from __future__ import annotations

from collections.abc import Sequence

from alembic import op

revision: str = "169_r5_decision_cards"
# rechain on 168 at PR time
down_revision: str | None = "167_reads2_listing_history"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.execute("""
    CREATE TABLE public.decision_cards (
        id uuid NOT NULL,
        shop_id uuid NOT NULL REFERENCES public.shops (id),
        business_id uuid REFERENCES public.businesses (id),
        platform varchar(16) NOT NULL,
        level varchar(8) NOT NULL,
        item_id varchar(64),
        metric varchar(64),
        origin varchar(16) NOT NULL,
        key_enforced boolean NOT NULL DEFAULT false,
        status varchar(24) NOT NULL,
        cycle varchar(64) NOT NULL,
        kind varchar(24) NOT NULL,
        subject_type varchar(16) NOT NULL,
        subject_label varchar(255) NOT NULL,
        change_before jsonb NOT NULL DEFAULT '{}'::jsonb,
        change_after jsonb NOT NULL,
        reason text NOT NULL,
        planned_start date,
        revision smallint NOT NULL DEFAULT 1,
        supersedes_id uuid,
        lever_plan_id uuid,
        proposed_by_staff_id uuid,
        sent_at timestamp without time zone,
        code varchar(24),
        product_queue smallint,
        workflow_key varchar(64),
        priority integer,
        title varchar(255),
        meta jsonb NOT NULL DEFAULT '{}'::jsonb,
        withdrawn_reason varchar(32),
        overdue_since date,
        closed_at timestamp without time zone,
        closed_reason varchar(32),
        created_at timestamp without time zone NOT NULL DEFAULT now(),
        updated_at timestamp without time zone NOT NULL DEFAULT now(),
        CONSTRAINT pk_decision_cards PRIMARY KEY (id),
        CONSTRAINT ck_decision_cards_platform CHECK (platform IN ('tiktok', 'shopee')),
        CONSTRAINT ck_decision_cards_level CHECK (level IN ('shop', 'product')),
        CONSTRAINT ck_decision_cards_item CHECK ((level = 'product') = (item_id IS NOT NULL)),
        CONSTRAINT ck_decision_cards_origin CHECK (origin IN ('engine', 'manual', 'chat')),
        CONSTRAINT ck_decision_cards_key_enforced CHECK (
            NOT key_enforced OR (origin = 'engine' AND metric IS NOT NULL)
        ),
        CONSTRAINT ck_decision_cards_status CHECK (status IN (
            'draft', 'sent', 'approved', 'rejected', 'changes_requested',
            'executed', 'measured', 'withdrawn', 'superseded', 'planned'
        ))
    )
    """)
    op.execute(
        "CREATE INDEX ix_decision_cards_shop_status ON public.decision_cards (shop_id, status)"
    )
    op.execute(
        "CREATE INDEX ix_decision_cards_shop_item_queue ON public.decision_cards "
        "(shop_id, item_id, product_queue)"
    )
    op.execute(
        "CREATE UNIQUE INDEX uq_decision_cards_shop_code ON public.decision_cards "
        "(shop_id, code) WHERE code IS NOT NULL"
    )
    op.execute(
        "CREATE UNIQUE INDEX uq_decision_cards_open_engine_key ON public.decision_cards "
        "(shop_id, platform, level, (COALESCE(item_id, '')), metric) "
        "WHERE key_enforced AND metric IS NOT NULL AND closed_at IS NULL "
        "AND status IN ('draft', 'sent', 'changes_requested', 'planned', 'approved', 'executed')"
    )
    op.execute("""
    CREATE TABLE public.decision_plans (
        id uuid NOT NULL,
        shop_id uuid NOT NULL REFERENCES public.shops (id),
        business_id uuid REFERENCES public.businesses (id),
        status varchar(16) NOT NULL,
        code varchar(24),
        as_of date,
        window_days smallint,
        product_windows jsonb NOT NULL DEFAULT '{}'::jsonb,
        planned_date date,
        created_by jsonb NOT NULL DEFAULT '{}'::jsonb,
        confirmed_by jsonb,
        acknowledged_breaches jsonb,
        cut_measurements jsonb,
        aggregate jsonb,
        created_at timestamp without time zone NOT NULL DEFAULT now(),
        updated_at timestamp without time zone NOT NULL DEFAULT now(),
        confirmed_at timestamp without time zone,
        executed_at timestamp without time zone,
        CONSTRAINT pk_decision_plans PRIMARY KEY (id),
        CONSTRAINT ck_decision_plans_status CHECK (
            status IN ('draft', 'confirmed', 'executed', 'cancelled')
        )
    )
    """)
    op.execute(
        "CREATE INDEX ix_decision_plans_shop_status ON public.decision_plans (shop_id, status)"
    )
    op.execute(
        "CREATE UNIQUE INDEX uq_decision_plans_shop_code ON public.decision_plans "
        "(shop_id, code) WHERE code IS NOT NULL"
    )
    op.execute("""
    CREATE TABLE public.decision_plan_cards (
        id uuid NOT NULL,
        shop_id uuid NOT NULL REFERENCES public.shops (id),
        business_id uuid REFERENCES public.businesses (id),
        plan_id uuid NOT NULL REFERENCES public.decision_plans (id),
        card_id uuid NOT NULL REFERENCES public.decision_cards (id),
        chosen_version smallint NOT NULL DEFAULT 1,
        inputs jsonb NOT NULL DEFAULT '{}'::jsonb,
        prior_status varchar(24) NOT NULL,
        position smallint NOT NULL DEFAULT 0,
        added_by jsonb NOT NULL DEFAULT '{}'::jsonb,
        acknowledged_breaches jsonb,
        added_at timestamp without time zone NOT NULL DEFAULT now(),
        removed_at timestamp without time zone,
        CONSTRAINT pk_decision_plan_cards PRIMARY KEY (id)
    )
    """)
    op.execute(
        "CREATE UNIQUE INDEX uq_decision_plan_cards_open ON public.decision_plan_cards "
        "(plan_id, card_id) WHERE removed_at IS NULL"
    )
    op.execute(
        "CREATE INDEX ix_decision_plan_cards_shop_card ON public.decision_plan_cards "
        "(shop_id, card_id)"
    )
    op.execute("""
    CREATE TABLE public.decision_read_switches (
        shop_id uuid NOT NULL REFERENCES public.shops (id),
        business_id uuid REFERENCES public.businesses (id),
        switched_at timestamp without time zone NOT NULL,
        cards integer NOT NULL,
        by_status jsonb NOT NULL DEFAULT '{}'::jsonb,
        CONSTRAINT pk_decision_read_switches PRIMARY KEY (shop_id)
    )
    """)
    op.execute("ALTER TABLE public.decision_cards ENABLE ROW LEVEL SECURITY")
    op.execute(
        "CREATE POLICY decision_cards_select_public ON public.decision_cards "
        "FOR SELECT USING (shop_id = app_current_shop_id())"
    )
    op.execute(
        "CREATE POLICY decision_cards_insert_public ON public.decision_cards "
        "FOR INSERT WITH CHECK (shop_id = app_current_shop_id())"
    )
    op.execute(
        "CREATE POLICY decision_cards_update_public ON public.decision_cards "
        "FOR UPDATE USING (shop_id = app_current_shop_id()) "
        "WITH CHECK (shop_id = app_current_shop_id())"
    )
    op.execute("ALTER TABLE public.decision_plans ENABLE ROW LEVEL SECURITY")
    op.execute(
        "CREATE POLICY decision_plans_select_public ON public.decision_plans "
        "FOR SELECT USING (shop_id = app_current_shop_id())"
    )
    op.execute(
        "CREATE POLICY decision_plans_insert_public ON public.decision_plans "
        "FOR INSERT WITH CHECK (shop_id = app_current_shop_id())"
    )
    op.execute(
        "CREATE POLICY decision_plans_update_public ON public.decision_plans "
        "FOR UPDATE USING (shop_id = app_current_shop_id()) "
        "WITH CHECK (shop_id = app_current_shop_id())"
    )
    op.execute("ALTER TABLE public.decision_plan_cards ENABLE ROW LEVEL SECURITY")
    op.execute(
        "CREATE POLICY decision_plan_cards_select_public ON public.decision_plan_cards "
        "FOR SELECT USING (shop_id = app_current_shop_id())"
    )
    op.execute(
        "CREATE POLICY decision_plan_cards_insert_public ON public.decision_plan_cards "
        "FOR INSERT WITH CHECK (shop_id = app_current_shop_id())"
    )
    op.execute(
        "CREATE POLICY decision_plan_cards_update_public ON public.decision_plan_cards "
        "FOR UPDATE USING (shop_id = app_current_shop_id()) "
        "WITH CHECK (shop_id = app_current_shop_id())"
    )
    op.execute("ALTER TABLE public.decision_read_switches ENABLE ROW LEVEL SECURITY")
    op.execute(
        "CREATE POLICY decision_read_switches_select_public ON public.decision_read_switches "
        "FOR SELECT USING (shop_id = app_current_shop_id())"
    )
    op.execute(
        "CREATE POLICY decision_read_switches_insert_public ON public.decision_read_switches "
        "FOR INSERT WITH CHECK (shop_id = app_current_shop_id())"
    )
    op.execute("""
    DO $$
    BEGIN
        IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'juli_app') THEN
            EXECUTE 'GRANT SELECT, INSERT, UPDATE ON public.decision_cards TO juli_app';
            EXECUTE 'GRANT SELECT, INSERT, UPDATE ON public.decision_plans TO juli_app';
            EXECUTE 'GRANT SELECT, INSERT, UPDATE ON public.decision_plan_cards TO juli_app';
            EXECUTE 'GRANT SELECT, INSERT ON public.decision_read_switches TO juli_app';
        END IF;
    END
    $$;
    """)


def downgrade() -> None:
    op.execute("DROP TABLE IF EXISTS public.decision_read_switches")
    op.execute("DROP TABLE IF EXISTS public.decision_plan_cards")
    op.execute("DROP TABLE IF EXISTS public.decision_plans")
    op.execute("DROP TABLE IF EXISTS public.decision_cards")
