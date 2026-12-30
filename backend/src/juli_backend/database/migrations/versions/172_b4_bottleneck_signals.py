"""The stored bottleneck engine result: bottleneck_signals (ETL-B4, spec G-1217 v3 §6)

Revision ID: 172_b4_bottleneck_signals
Revises: 171_b15_tiktok_write_targets
Create Date: 2026-12-28

The per-shop chain's ``bottleneck`` step stores what ``bottleneck_engine.run_engine`` returns for
each (shop, window 7 / 30 / 90, end day): one row per signal or skipped key, nothing recomputed
by a reader (G-ONE-CALC). Readers (ETL-B5 card sync, ETL-B20 Chat) look one (shop, window, end
day) up through one index.

- Key: (shop_id, window_days, end_day, level, item_id, metric), UNIQUE; ``item_id`` is ''
  for the shop level (NOT NULL: one plain unique index, no partial twin).
- ``status`` signal | skipped (+ ``skip_reason``) | judged; ``rank`` = the engine's order
  (signals only). ``judged`` is the one marker row of a written (shop, window, end day): key
  (``shop``, '', ``__judged__``), every figure NULL. A day with only the marker was judged clear;
  a day with no row was not judged (the step did not run). CHECKs tie a skip reason to exactly the
  skipped rows and the ``judged`` status to exactly the marker key.
- Figures: VND (``delta_gmv``, ``delta_profit``) numeric(18, 2), as money is elsewhere
  (``metric_windows``); the metric's own figures (``current``, ``reference``, ``bound``,
  ``sigma``: a count, a ratio or VND, by metric) numeric with no scale, exact for every kind;
  shares and percentages double precision. NULL = unknown.
- ``stale`` boolean with NO default: NULL = not checked (TikTok today), true / false = the
  chain's data check at write time.
- ``engine_version`` stamps the rows (the deploy backfill rewrites another version's end day).
- RLS and grants as ``metric_windows`` (162): tenant-direct SELECT, INSERT, DELETE policies on
  ``shop_id = app_current_shop_id()``; ``juli_app`` SELECT, INSERT, DELETE when the role
  exists. No UPDATE: the one writer replaces rows (DELETE + INSERT).
- No ``business_id``: ``metric_windows`` carries none (DEBT-metric-windows-business-id).

Literal SQL only. 172 was claimed for ETL-B4 to follow 171; 169-171 are not on this branch yet,
so it chains on this branch's head (168) and is re-chained onto 171 at rebase. The deferred 101
tail follows it. EXPAND-ONLY AND REVERSIBLE: one new table, no existing row moves; downgrade
drops it.
"""

from __future__ import annotations

from collections.abc import Sequence

from alembic import op

revision: str = "172_b4_bottleneck_signals"
down_revision: str | None = "171_b15_tiktok_write_targets"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.execute("""
    CREATE TABLE public.bottleneck_signals (
        id uuid NOT NULL,
        shop_id uuid NOT NULL REFERENCES public.shops (id),
        platform varchar(16) NOT NULL,
        window_days smallint NOT NULL,
        end_day date NOT NULL,
        level varchar(8) NOT NULL,
        item_id varchar(64) NOT NULL DEFAULT '',
        metric varchar(32) NOT NULL,
        status varchar(8) NOT NULL,
        skip_reason varchar(32),
        rank integer,
        kind varchar(8),
        path varchar(24),
        current numeric,
        reference numeric,
        bound numeric,
        sigma numeric,
        drop_pct double precision,
        delta_gmv numeric(18, 2),
        delta_profit numeric(18, 2),
        share_of_period_gmv double precision,
        explained_share double precision,
        strategies jsonb,
        hidden_strategies jsonb,
        notes jsonb,
        engine_version varchar(32) NOT NULL,
        stale boolean,
        computed_at timestamptz NOT NULL DEFAULT now(),
        CONSTRAINT pk_bottleneck_signals PRIMARY KEY (id),
        CONSTRAINT ck_bottleneck_signals_window_days CHECK (window_days IN (7, 30, 90)),
        CONSTRAINT ck_bottleneck_signals_level CHECK (level IN ('shop', 'product')),
        CONSTRAINT ck_bottleneck_signals_status CHECK (status IN ('signal', 'skipped', 'judged')),
        CONSTRAINT ck_bottleneck_signals_skip_reason CHECK ((status = 'skipped') = (skip_reason IS NOT NULL)),
        CONSTRAINT ck_bottleneck_signals_judged CHECK ((status = 'judged') = (level = 'shop' AND item_id = '' AND metric = '__judged__'))
    )
    """)
    op.execute(
        "CREATE UNIQUE INDEX uq_bottleneck_signals_key ON public.bottleneck_signals "
        "(shop_id, window_days, end_day, level, item_id, metric)"
    )
    op.execute(
        "CREATE INDEX ix_bottleneck_signals_lookup ON public.bottleneck_signals "
        "(shop_id, window_days, end_day)"
    )
    op.execute("ALTER TABLE public.bottleneck_signals ENABLE ROW LEVEL SECURITY")
    op.execute(
        "CREATE POLICY bottleneck_signals_select_public ON public.bottleneck_signals "
        "FOR SELECT USING (shop_id = app_current_shop_id())"
    )
    op.execute(
        "CREATE POLICY bottleneck_signals_insert_public ON public.bottleneck_signals "
        "FOR INSERT WITH CHECK (shop_id = app_current_shop_id())"
    )
    op.execute(
        "CREATE POLICY bottleneck_signals_delete_public ON public.bottleneck_signals "
        "FOR DELETE USING (shop_id = app_current_shop_id())"
    )
    # no UPDATE: the one writer replaces rows (DELETE + INSERT), never updates them
    op.execute("""
    DO $$
    BEGIN
        IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'juli_app') THEN
            EXECUTE 'GRANT SELECT, INSERT, DELETE ON public.bottleneck_signals TO juli_app';
        END IF;
    END
    $$;
    """)


def downgrade() -> None:
    op.execute("DROP TABLE IF EXISTS public.bottleneck_signals")
