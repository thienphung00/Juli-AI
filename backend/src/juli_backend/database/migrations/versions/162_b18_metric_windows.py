"""L3 gold windows and baselines: metric_windows and metric_baselines (ETL-B18, D500, D662)

Revision ID: 162_b18_metric_windows
Revises: 163_etl_i2_pins_update
Create Date: 2026-12-25

Design note §11c (G-1217-bottleneck-engine v3): the per-shop chain's windows step writes the
7 / 30 / 90-day windows of each shop and product, as additive sums of the gold day rows, and
their baselines (the engine's ``floors.floor_of``). Readers look one (shop, window, end day) key
up through one index.

- ``metric_windows``: (shop, item_id NULL = the shop, window_days, end_day) + the window sums
  (NULL = unknown, never 0) + ``days_with_data`` + ``partial`` (the window starts before the
  item's, or the shop's, first gold day with order data); ratios are never stored.
- ``metric_baselines``: (shop, item_id, window_days, end_day, metric) + kind (floor | ceiling),
  baseline, sigma, bound, windows_used, partial_windows (baseline windows left out as partial),
  current_partial (the current window is partial; so is every baseline window before it).
- Keys: ``uq_*_key`` UNIQUE (shop_id, window_days, end_day, item_id[, metric]) is the lookup
  index; ``uq_*_shop`` is a partial UNIQUE index WHERE item_id IS NULL (one shop row), as
  ``source_metrics_daily`` (126).
- Gold basis ``confirmed`` only: no order_type column.
- RLS and grants as the gold day tables (123 / 126 + 156): tenant-direct policies for SELECT,
  INSERT, UPDATE and DELETE on ``shop_id = app_current_shop_id()``; ``juli_app`` gets SELECT,
  INSERT, UPDATE, DELETE when the role exists.

Literal SQL only. 162 was claimed for this batch; 163 landed first, so 162 chains on it (the
coordinator re-parents on merge if 165 / 166 land first). The deferred 101 tail follows it.
EXPAND-ONLY AND REVERSIBLE: two new tables, no existing row moves; downgrade drops both.
"""

from __future__ import annotations

from collections.abc import Sequence

from alembic import op

revision: str = "162_b18_metric_windows"
down_revision: str | None = "163_etl_i2_pins_update"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.execute("""
    CREATE TABLE public.metric_windows (
        id uuid NOT NULL,
        shop_id uuid NOT NULL REFERENCES public.shops (id),
        item_id varchar(64),
        window_days smallint NOT NULL,
        end_day date NOT NULL,
        days_with_data integer NOT NULL DEFAULT 0,
        partial boolean NOT NULL DEFAULT false,
        views bigint,
        clicks bigint,
        orders bigint,
        gmv numeric(18, 2),
        ads_spend numeric(18, 2),
        ads_gmv numeric(18, 2),
        ads_gmv_direct numeric(18, 2),
        net_revenue numeric(18, 2),
        net_revenue_known numeric(18, 2),
        buyer_paid_known numeric(18, 2),
        cogs numeric(18, 2),
        packaging numeric(18, 2),
        fees numeric(18, 2),
        shipping_net numeric(18, 2),
        affiliate_commission numeric(18, 2),
        offer_promo numeric(18, 2),
        offer_voucher numeric(18, 2),
        offer_combo numeric(18, 2),
        other_marketing numeric(18, 2),
        profit numeric(18, 2),
        known_cost_gmv numeric(18, 2),
        derivation_version varchar(32),
        built_at timestamptz NOT NULL DEFAULT now(),
        CONSTRAINT pk_metric_windows PRIMARY KEY (id),
        CONSTRAINT ck_metric_windows_window_days CHECK (window_days IN (7, 30, 90))
    )
    """)
    op.execute(
        "CREATE UNIQUE INDEX uq_metric_windows_key ON public.metric_windows "
        "(shop_id, window_days, end_day, item_id)"
    )
    op.execute(
        "CREATE UNIQUE INDEX uq_metric_windows_shop ON public.metric_windows "
        "(shop_id, window_days, end_day) WHERE item_id IS NULL"
    )
    op.execute("""
    CREATE TABLE public.metric_baselines (
        id uuid NOT NULL,
        shop_id uuid NOT NULL REFERENCES public.shops (id),
        item_id varchar(64),
        window_days smallint NOT NULL,
        end_day date NOT NULL,
        metric varchar(24) NOT NULL,
        kind varchar(8) NOT NULL,
        baseline double precision,
        sigma double precision,
        bound double precision,
        windows_used integer NOT NULL DEFAULT 0,
        partial_windows integer NOT NULL DEFAULT 0,
        current_partial boolean NOT NULL DEFAULT false,
        built_at timestamptz NOT NULL DEFAULT now(),
        CONSTRAINT pk_metric_baselines PRIMARY KEY (id),
        CONSTRAINT ck_metric_baselines_window_days CHECK (window_days IN (7, 30, 90)),
        CONSTRAINT ck_metric_baselines_kind CHECK (kind IN ('floor', 'ceiling'))
    )
    """)
    op.execute(
        "CREATE UNIQUE INDEX uq_metric_baselines_key ON public.metric_baselines "
        "(shop_id, window_days, end_day, item_id, metric)"
    )
    op.execute(
        "CREATE UNIQUE INDEX uq_metric_baselines_shop ON public.metric_baselines "
        "(shop_id, window_days, end_day, metric) WHERE item_id IS NULL"
    )
    op.execute("ALTER TABLE public.metric_windows ENABLE ROW LEVEL SECURITY")
    op.execute(
        "CREATE POLICY metric_windows_select_public ON public.metric_windows "
        "FOR SELECT USING (shop_id = app_current_shop_id())"
    )
    op.execute(
        "CREATE POLICY metric_windows_insert_public ON public.metric_windows "
        "FOR INSERT WITH CHECK (shop_id = app_current_shop_id())"
    )
    op.execute(
        "CREATE POLICY metric_windows_update_public ON public.metric_windows "
        "FOR UPDATE USING (shop_id = app_current_shop_id()) "
        "WITH CHECK (shop_id = app_current_shop_id())"
    )
    op.execute(
        "CREATE POLICY metric_windows_delete_public ON public.metric_windows "
        "FOR DELETE USING (shop_id = app_current_shop_id())"
    )
    op.execute("ALTER TABLE public.metric_baselines ENABLE ROW LEVEL SECURITY")
    op.execute(
        "CREATE POLICY metric_baselines_select_public ON public.metric_baselines "
        "FOR SELECT USING (shop_id = app_current_shop_id())"
    )
    op.execute(
        "CREATE POLICY metric_baselines_insert_public ON public.metric_baselines "
        "FOR INSERT WITH CHECK (shop_id = app_current_shop_id())"
    )
    op.execute(
        "CREATE POLICY metric_baselines_update_public ON public.metric_baselines "
        "FOR UPDATE USING (shop_id = app_current_shop_id()) "
        "WITH CHECK (shop_id = app_current_shop_id())"
    )
    op.execute(
        "CREATE POLICY metric_baselines_delete_public ON public.metric_baselines "
        "FOR DELETE USING (shop_id = app_current_shop_id())"
    )
    op.execute("""
    DO $$
    BEGIN
        IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'juli_app') THEN
            EXECUTE 'GRANT SELECT, INSERT, UPDATE, DELETE ON public.metric_windows TO juli_app';
            EXECUTE 'GRANT SELECT, INSERT, UPDATE, DELETE ON public.metric_baselines TO juli_app';
        END IF;
    END
    $$;
    """)


def downgrade() -> None:
    op.execute("DROP TABLE IF EXISTS public.metric_baselines")
    op.execute("DROP TABLE IF EXISTS public.metric_windows")
