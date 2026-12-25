"""Market gold (ETL-I3): product groups, keyword demand and category price bands (D495, D597, D602)

Revision ID: 166_etl_i3_market_job
Revises: 163_etl_i2_pins_update
Create Date: 2026-12-25

Spec G-1217-etl-two-platform v7 §11.1 F (ETL-I3), §6.3 (the chain's ``market`` step), §6.4 L3.

Three shared tables, PUBLIC LANE like the listings they are built from (ADR-116 §1, D568): no
``shop_id``, Ops-only like 108's and 161's market tables. RLS on, the only policy ``TO
juli_ops``, ``juli_ops`` SELECT, INSERT, UPDATE and DELETE (the one writer upserts a day and
drops the day's stale keys), nothing for ``juli_app``, ``anon`` or ``authenticated``:

- ``market_product_groups`` -- one product group (brand + normalised model + pack count + net
  size, D597) per day, with every seller and its shop type (D495);
- ``market_keyword_demand`` -- one keyword per day: listings, groups, sellers, rank by group;
- ``market_category_bands`` -- one category leaf (``extra.category_path``'s last id, Q3) per day:
  min / p25 / median / p75 / max over GROUP prices, the group count and the left-out count.

Each row carries ``input_created_max`` (the newest listing ``created_at`` it was built from: the
step's new-input marker) and ``built_at``. Written by ``features/market/services/market_gold.py``
only. Each table's ``grain:`` comment is the model's ``__table_args__`` comment, word for word.

EXPAND-ONLY AND REVERSIBLE: three new tables, no existing row or table touched. ``downgrade``
drops exactly those. Literal SQL only (no f-strings, bandit B608). The deferred write-mode
backfill is re-parented onto this revision so it stays the tail.
"""

from __future__ import annotations

from collections.abc import Sequence

from alembic import op

revision: str = "166_etl_i3_market_job"
down_revision: str | None = "163_etl_i2_pins_update"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.execute("""
    CREATE TABLE public.market_product_groups (
        id uuid NOT NULL,
        platform varchar(16) NOT NULL,
        day date NOT NULL,
        group_key varchar(32) NOT NULL,
        brand text,
        brand_key text,
        model text NOT NULL,
        pack_count smallint NOT NULL,
        net_size varchar(32),
        category_leaf varchar(32),
        listing_count integer NOT NULL,
        seller_count integer NOT NULL,
        sellers jsonb NOT NULL,
        price numeric(20, 4),
        sold_monthly numeric(20, 4),
        keywords jsonb NOT NULL,
        input_created_max timestamp without time zone NOT NULL,
        built_at timestamp without time zone NOT NULL,
        CONSTRAINT pk_market_product_groups PRIMARY KEY (id),
        CONSTRAINT uq_market_product_groups_key UNIQUE (platform, group_key, day),
        CONSTRAINT ck_market_product_groups_platform CHECK (platform IN ('tiktok', 'shopee'))
    )
    """)
    op.execute("""
    CREATE TABLE public.market_keyword_demand (
        id uuid NOT NULL,
        platform varchar(16) NOT NULL,
        keyword varchar(200) NOT NULL,
        day date NOT NULL,
        listing_count integer NOT NULL,
        group_count integer NOT NULL,
        seller_count integer NOT NULL,
        sold_monthly_total numeric(20, 4),
        group_ranks jsonb NOT NULL,
        input_created_max timestamp without time zone NOT NULL,
        built_at timestamp without time zone NOT NULL,
        CONSTRAINT pk_market_keyword_demand PRIMARY KEY (id),
        CONSTRAINT uq_market_keyword_demand_key UNIQUE (platform, keyword, day),
        CONSTRAINT ck_market_keyword_demand_platform CHECK (platform IN ('tiktok', 'shopee'))
    )
    """)
    op.execute("""
    CREATE TABLE public.market_category_bands (
        id uuid NOT NULL,
        platform varchar(16) NOT NULL,
        category_leaf varchar(32) NOT NULL,
        day date NOT NULL,
        group_count integer NOT NULL,
        left_out_count integer NOT NULL,
        price_min numeric(20, 4),
        price_p25 numeric(20, 4),
        price_median numeric(20, 4),
        price_p75 numeric(20, 4),
        price_max numeric(20, 4),
        input_created_max timestamp without time zone NOT NULL,
        built_at timestamp without time zone NOT NULL,
        CONSTRAINT pk_market_category_bands PRIMARY KEY (id),
        CONSTRAINT uq_market_category_bands_key UNIQUE (platform, category_leaf, day),
        CONSTRAINT ck_market_category_bands_platform CHECK (platform IN ('tiktok', 'shopee'))
    )
    """)

    op.execute("ALTER TABLE public.market_product_groups ENABLE ROW LEVEL SECURITY")
    op.execute("""
    CREATE POLICY market_product_groups_ops_only ON public.market_product_groups
        FOR ALL TO juli_ops USING (true) WITH CHECK (true)
    """)
    op.execute("REVOKE ALL ON public.market_product_groups FROM PUBLIC")
    op.execute("ALTER TABLE public.market_keyword_demand ENABLE ROW LEVEL SECURITY")
    op.execute("""
    CREATE POLICY market_keyword_demand_ops_only ON public.market_keyword_demand
        FOR ALL TO juli_ops USING (true) WITH CHECK (true)
    """)
    op.execute("REVOKE ALL ON public.market_keyword_demand FROM PUBLIC")
    op.execute("ALTER TABLE public.market_category_bands ENABLE ROW LEVEL SECURITY")
    op.execute("""
    CREATE POLICY market_category_bands_ops_only ON public.market_category_bands
        FOR ALL TO juli_ops USING (true) WITH CHECK (true)
    """)
    op.execute("REVOKE ALL ON public.market_category_bands FROM PUBLIC")
    op.execute("""
    DO $$
    BEGIN
        IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'juli_app') THEN
            REVOKE ALL ON public.market_product_groups FROM juli_app;
            REVOKE ALL ON public.market_keyword_demand FROM juli_app;
            REVOKE ALL ON public.market_category_bands FROM juli_app;
        END IF;
        IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'anon') THEN
            REVOKE ALL ON public.market_product_groups FROM anon;
            REVOKE ALL ON public.market_keyword_demand FROM anon;
            REVOKE ALL ON public.market_category_bands FROM anon;
        END IF;
        IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'authenticated') THEN
            REVOKE ALL ON public.market_product_groups FROM authenticated;
            REVOKE ALL ON public.market_keyword_demand FROM authenticated;
            REVOKE ALL ON public.market_category_bands FROM authenticated;
        END IF;
        IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'juli_ops') THEN
            GRANT SELECT, INSERT, UPDATE, DELETE ON public.market_product_groups TO juli_ops;
            GRANT SELECT, INSERT, UPDATE, DELETE ON public.market_keyword_demand TO juli_ops;
            GRANT SELECT, INSERT, UPDATE, DELETE ON public.market_category_bands TO juli_ops;
        END IF;
    END
    $$;
    """)
    op.execute(
        "COMMENT ON TABLE public.market_product_groups IS 'grain: one product group (brand x "
        "model x pack count x net size) x day; gold L3, public lane, Ops-only; sellers keep "
        "their shop type'"
    )
    op.execute(
        "COMMENT ON TABLE public.market_keyword_demand IS 'grain: one keyword x day; groups, "
        "sellers and rank by product group; gold L3, public lane, Ops-only'"
    )
    op.execute(
        "COMMENT ON TABLE public.market_category_bands IS 'grain: one category leaf x day; "
        "price band over product group prices; gold L3, public lane, Ops-only'"
    )


def downgrade() -> None:
    op.execute("""
    DO $$
    BEGIN
        IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'juli_ops') THEN
            REVOKE ALL ON public.market_product_groups FROM juli_ops;
            REVOKE ALL ON public.market_keyword_demand FROM juli_ops;
            REVOKE ALL ON public.market_category_bands FROM juli_ops;
        END IF;
    END
    $$;
    """)
    op.execute("DROP TABLE IF EXISTS public.market_category_bands")
    op.execute("DROP TABLE IF EXISTS public.market_keyword_demand")
    op.execute("DROP TABLE IF EXISTS public.market_product_groups")
