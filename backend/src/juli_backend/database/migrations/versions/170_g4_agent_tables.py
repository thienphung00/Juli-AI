"""ETL-G4 agent tables: five L3 day tables built from the order lines (D693, D467, D500)

Revision ID: 170_g4_agent_tables
Revises: 171_b15_tiktok_write_targets
Create Date: 2026-12-26

Spec G-1217-etl-two-platform v7 §6.4 / §11.4 (gaps 16, 17, 19, 26): "built as L3 tables beside
the window tables, not ad-hoc views". One row set per shop and day on the product basis
(``counts_in_product_sales``, D693 Q3), so any window is a sum of day rows; ratios are never
stored (D500).

- ``basket_mix_daily``: (shop, day, basket_key, channel): orders, units, pack_units, gmv, products.
- ``order_value_bands_daily``: (shop, day, item_id NULL = shop, band_floor 50k VND): orders,
  multi_product_orders, gmv.
- ``product_pairs_daily``: (shop, day, item_a < item_b): orders, gmv.
- ``sales_by_hour_daily``: (shop, day, item_id NULL = shop, hour GMT+7, channel): orders, units,
  gmv.
- ``pack_prices_daily``: (shop, day, item_id, variation_id): orders, units, pack_count,
  pack_source, pack_units (NULL = unknown pack, D488), gmv.

Every table carries ``shop_id``, ``business_id`` (the shop's business at write time, NULL while
it has none) and ``platform`` (rule 5, D467). Keys: a UNIQUE index per grain; a partial UNIQUE
index WHERE item_id IS NULL keeps one shop row where item_id is nullable (as 162).
RLS and grants as 162: tenant-direct SELECT, INSERT and DELETE policies on
``shop_id = app_current_shop_id()``; ``juli_app`` SELECT, INSERT, DELETE when the role exists
(no UPDATE: the one writer, ``domains/agent_tables``, replaces a day's rows).

Literal SQL only. Chains on the live head; S1 sets the final parent before the PR is labelled
(one line here and one in the deferred 101 tail).
EXPAND-ONLY AND REVERSIBLE: five new tables, no existing row moves; downgrade drops them.
"""

from __future__ import annotations

from collections.abc import Sequence

from alembic import op

revision: str = "170_g4_agent_tables"
down_revision: str | None = "171_b15_tiktok_write_targets"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.execute("""
    CREATE TABLE public.basket_mix_daily (
        id uuid NOT NULL,
        shop_id uuid NOT NULL REFERENCES public.shops (id),
        business_id uuid REFERENCES public.businesses (id),
        platform varchar(16) NOT NULL,
        day date NOT NULL,
        basket_key text NOT NULL,
        channel varchar(8) NOT NULL,
        orders integer NOT NULL,
        units integer NOT NULL,
        pack_units integer,
        gmv numeric(18, 2) NOT NULL,
        products smallint NOT NULL,
        derivation_version varchar(32),
        built_at timestamptz NOT NULL DEFAULT now(),
        CONSTRAINT pk_basket_mix_daily PRIMARY KEY (id),
        CONSTRAINT ck_basket_mix_daily_platform CHECK (platform IN ('shopee', 'tiktok')),
        CONSTRAINT ck_basket_mix_daily_channel CHECK (channel IN ('ttlk', 'other', 'unknown'))
    )
    """)
    op.execute(
        "CREATE UNIQUE INDEX uq_basket_mix_daily_key ON public.basket_mix_daily "
        "(shop_id, day, basket_key, channel)"
    )
    op.execute("""
    CREATE TABLE public.order_value_bands_daily (
        id uuid NOT NULL,
        shop_id uuid NOT NULL REFERENCES public.shops (id),
        business_id uuid REFERENCES public.businesses (id),
        platform varchar(16) NOT NULL,
        day date NOT NULL,
        item_id varchar(64),
        band_floor integer NOT NULL,
        orders integer NOT NULL,
        multi_product_orders integer NOT NULL,
        gmv numeric(18, 2) NOT NULL,
        derivation_version varchar(32),
        built_at timestamptz NOT NULL DEFAULT now(),
        CONSTRAINT pk_order_value_bands_daily PRIMARY KEY (id),
        CONSTRAINT ck_order_value_bands_daily_platform CHECK (platform IN ('shopee', 'tiktok'))
    )
    """)
    op.execute(
        "CREATE UNIQUE INDEX uq_order_value_bands_daily_key ON public.order_value_bands_daily "
        "(shop_id, day, item_id, band_floor)"
    )
    op.execute(
        "CREATE UNIQUE INDEX uq_order_value_bands_daily_shop ON public.order_value_bands_daily "
        "(shop_id, day, band_floor) WHERE item_id IS NULL"
    )
    op.execute("""
    CREATE TABLE public.product_pairs_daily (
        id uuid NOT NULL,
        shop_id uuid NOT NULL REFERENCES public.shops (id),
        business_id uuid REFERENCES public.businesses (id),
        platform varchar(16) NOT NULL,
        day date NOT NULL,
        item_a varchar(64) NOT NULL,
        item_b varchar(64) NOT NULL,
        orders integer NOT NULL,
        gmv numeric(18, 2) NOT NULL,
        derivation_version varchar(32),
        built_at timestamptz NOT NULL DEFAULT now(),
        CONSTRAINT pk_product_pairs_daily PRIMARY KEY (id),
        CONSTRAINT ck_product_pairs_daily_platform CHECK (platform IN ('shopee', 'tiktok')),
        CONSTRAINT ck_product_pairs_daily_order CHECK (item_a < item_b)
    )
    """)
    op.execute(
        "CREATE UNIQUE INDEX uq_product_pairs_daily_key ON public.product_pairs_daily "
        "(shop_id, day, item_a, item_b)"
    )
    op.execute("""
    CREATE TABLE public.sales_by_hour_daily (
        id uuid NOT NULL,
        shop_id uuid NOT NULL REFERENCES public.shops (id),
        business_id uuid REFERENCES public.businesses (id),
        platform varchar(16) NOT NULL,
        day date NOT NULL,
        item_id varchar(64),
        hour smallint NOT NULL,
        channel varchar(8) NOT NULL,
        orders integer NOT NULL,
        units integer NOT NULL,
        gmv numeric(18, 2) NOT NULL,
        derivation_version varchar(32),
        built_at timestamptz NOT NULL DEFAULT now(),
        CONSTRAINT pk_sales_by_hour_daily PRIMARY KEY (id),
        CONSTRAINT ck_sales_by_hour_daily_platform CHECK (platform IN ('shopee', 'tiktok')),
        CONSTRAINT ck_sales_by_hour_daily_channel CHECK (channel IN ('ttlk', 'other', 'unknown')),
        CONSTRAINT ck_sales_by_hour_daily_hour CHECK (hour BETWEEN 0 AND 23)
    )
    """)
    op.execute(
        "CREATE UNIQUE INDEX uq_sales_by_hour_daily_key ON public.sales_by_hour_daily "
        "(shop_id, day, item_id, hour, channel)"
    )
    op.execute(
        "CREATE UNIQUE INDEX uq_sales_by_hour_daily_shop ON public.sales_by_hour_daily "
        "(shop_id, day, hour, channel) WHERE item_id IS NULL"
    )
    op.execute("""
    CREATE TABLE public.pack_prices_daily (
        id uuid NOT NULL,
        shop_id uuid NOT NULL REFERENCES public.shops (id),
        business_id uuid REFERENCES public.businesses (id),
        platform varchar(16) NOT NULL,
        day date NOT NULL,
        item_id varchar(64) NOT NULL,
        variation_id varchar(64) NOT NULL,
        orders integer NOT NULL,
        units integer NOT NULL,
        pack_count smallint,
        pack_source varchar(8) NOT NULL,
        pack_units integer,
        gmv numeric(18, 2) NOT NULL,
        derivation_version varchar(32),
        built_at timestamptz NOT NULL DEFAULT now(),
        CONSTRAINT pk_pack_prices_daily PRIMARY KEY (id),
        CONSTRAINT ck_pack_prices_daily_platform CHECK (platform IN ('shopee', 'tiktok')),
        CONSTRAINT ck_pack_prices_daily_pack_source
            CHECK (pack_source IN ('seller', 'name', 'single', 'unknown'))
    )
    """)
    op.execute(
        "CREATE UNIQUE INDEX uq_pack_prices_daily_key ON public.pack_prices_daily "
        "(shop_id, day, item_id, variation_id)"
    )
    # the same text as each model's ``comment`` (autogenerate compares table comments)
    op.execute(
        "COMMENT ON TABLE public.basket_mix_daily IS 'grain: shop_id x day x basket_key x "
        "channel; product basis (ETL-G4)'"
    )
    op.execute(
        "COMMENT ON TABLE public.order_value_bands_daily IS 'grain: shop_id x day x item_id "
        "(NULL = shop) x band_floor (50k VND); product basis (ETL-G4)'"
    )
    op.execute(
        "COMMENT ON TABLE public.product_pairs_daily IS 'grain: shop_id x day x item_a x "
        "item_b (item_a < item_b); product basis'"
    )
    op.execute(
        "COMMENT ON TABLE public.sales_by_hour_daily IS 'grain: shop_id x day x item_id "
        "(NULL = shop) x hour (GMT+7) x channel; product basis'"
    )
    op.execute(
        "COMMENT ON TABLE public.pack_prices_daily IS 'grain: shop_id x day x item_id x "
        "variation_id; product basis (ETL-G4)'"
    )
    # literal SQL, one block per table (bandit B608: no string building)
    op.execute("ALTER TABLE public.basket_mix_daily ENABLE ROW LEVEL SECURITY")
    op.execute(
        "CREATE POLICY basket_mix_daily_select_public ON public.basket_mix_daily "
        "FOR SELECT USING (shop_id = app_current_shop_id())"
    )
    op.execute(
        "CREATE POLICY basket_mix_daily_insert_public ON public.basket_mix_daily "
        "FOR INSERT WITH CHECK (shop_id = app_current_shop_id())"
    )
    op.execute(
        "CREATE POLICY basket_mix_daily_delete_public ON public.basket_mix_daily "
        "FOR DELETE USING (shop_id = app_current_shop_id())"
    )
    op.execute("ALTER TABLE public.order_value_bands_daily ENABLE ROW LEVEL SECURITY")
    op.execute(
        "CREATE POLICY order_value_bands_daily_select_public ON public.order_value_bands_daily "
        "FOR SELECT USING (shop_id = app_current_shop_id())"
    )
    op.execute(
        "CREATE POLICY order_value_bands_daily_insert_public ON public.order_value_bands_daily "
        "FOR INSERT WITH CHECK (shop_id = app_current_shop_id())"
    )
    op.execute(
        "CREATE POLICY order_value_bands_daily_delete_public ON public.order_value_bands_daily "
        "FOR DELETE USING (shop_id = app_current_shop_id())"
    )
    op.execute("ALTER TABLE public.product_pairs_daily ENABLE ROW LEVEL SECURITY")
    op.execute(
        "CREATE POLICY product_pairs_daily_select_public ON public.product_pairs_daily "
        "FOR SELECT USING (shop_id = app_current_shop_id())"
    )
    op.execute(
        "CREATE POLICY product_pairs_daily_insert_public ON public.product_pairs_daily "
        "FOR INSERT WITH CHECK (shop_id = app_current_shop_id())"
    )
    op.execute(
        "CREATE POLICY product_pairs_daily_delete_public ON public.product_pairs_daily "
        "FOR DELETE USING (shop_id = app_current_shop_id())"
    )
    op.execute("ALTER TABLE public.sales_by_hour_daily ENABLE ROW LEVEL SECURITY")
    op.execute(
        "CREATE POLICY sales_by_hour_daily_select_public ON public.sales_by_hour_daily "
        "FOR SELECT USING (shop_id = app_current_shop_id())"
    )
    op.execute(
        "CREATE POLICY sales_by_hour_daily_insert_public ON public.sales_by_hour_daily "
        "FOR INSERT WITH CHECK (shop_id = app_current_shop_id())"
    )
    op.execute(
        "CREATE POLICY sales_by_hour_daily_delete_public ON public.sales_by_hour_daily "
        "FOR DELETE USING (shop_id = app_current_shop_id())"
    )
    op.execute("ALTER TABLE public.pack_prices_daily ENABLE ROW LEVEL SECURITY")
    op.execute(
        "CREATE POLICY pack_prices_daily_select_public ON public.pack_prices_daily "
        "FOR SELECT USING (shop_id = app_current_shop_id())"
    )
    op.execute(
        "CREATE POLICY pack_prices_daily_insert_public ON public.pack_prices_daily "
        "FOR INSERT WITH CHECK (shop_id = app_current_shop_id())"
    )
    op.execute(
        "CREATE POLICY pack_prices_daily_delete_public ON public.pack_prices_daily "
        "FOR DELETE USING (shop_id = app_current_shop_id())"
    )
    # no UPDATE policy or grant: the one writer replaces a day's rows (DELETE + INSERT)
    op.execute("""
    DO $$
    BEGIN
        IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'juli_app') THEN
            EXECUTE 'GRANT SELECT, INSERT, DELETE ON public.basket_mix_daily TO juli_app';
            EXECUTE 'GRANT SELECT, INSERT, DELETE ON public.order_value_bands_daily TO juli_app';
            EXECUTE 'GRANT SELECT, INSERT, DELETE ON public.product_pairs_daily TO juli_app';
            EXECUTE 'GRANT SELECT, INSERT, DELETE ON public.sales_by_hour_daily TO juli_app';
            EXECUTE 'GRANT SELECT, INSERT, DELETE ON public.pack_prices_daily TO juli_app';
        END IF;
    END
    $$;
    """)


def downgrade() -> None:
    op.execute("DROP TABLE IF EXISTS public.pack_prices_daily")
    op.execute("DROP TABLE IF EXISTS public.sales_by_hour_daily")
    op.execute("DROP TABLE IF EXISTS public.product_pairs_daily")
    op.execute("DROP TABLE IF EXISTS public.order_value_bands_daily")
    op.execute("DROP TABLE IF EXISTS public.basket_mix_daily")
