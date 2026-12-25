"""Seller Centre advisor tables (SCA-B1, spec G-1221-sc-advisor v1 §6.4; D565, D568, D652)

Revision ID: 165_sca_b1_ingest
Revises: 163_etl_i2_pins_update
Create Date: 2026-12-25

The Connector (0.3.53+, D654, D661) reads Quân Sư Bán Hàng's Top Từ Khóa and Sản Phẩm Cạnh Tranh and posts
``sc_top_keywords`` / ``sc_competing_products``; the one writer of all five tables is
``repositories/sc_advisor.py``. Names are the spec's (restate (b)).

CLIENT LANE, tenant-direct (RLS ``shop_id = app_current_shop_id()``), ``juli_app`` only:

- ``sc_keyword_snapshots``: one keyword per shop, L1 category and read week (``read_week`` =
  the Monday of ``read_on``'s ISO week, VN; restate (c)). SELECT, INSERT, UPDATE, DELETE (a
  same-week re-read replaces the week's keywords of each category it carries, so a week never
  holds more than 30 a category).
- ``sc_competitor_matches``: competitor listings Shopee matched to an own product in a read
  week. SELECT, INSERT, DELETE (a same-week re-read replaces the product's set, so a week never
  holds more than 5).
- ``sc_read_log``: one row per read (ok / empty / drift / not_logged_in / refused, the code as
  read). Append-only: SELECT, INSERT.

PUBLIC LANE (ADR-116 §1), no ``shop_id``, Ops-only like 108's / 161's market tables (RLS on,
the only policy ``TO juli_ops``; nothing for ``juli_app``, ``anon`` or ``authenticated``):

- ``sc_competitor_products``: one competitor listing, written once, rewritten only on a
  ``detail_hash`` change (D565). ``juli_ops`` SELECT, INSERT, UPDATE.
- ``sc_competitor_facts``: price (micro-units as read) and units sold per listing and read day;
  the day's first read is kept (``ON CONFLICT DO NOTHING``). ``juli_ops`` SELECT, INSERT.

A value Shopee does not give is NULL, never 0 (ADR-119). No FK to ``ingest_raw_payloads``: the
sample shop's reload deletes its raw payloads while these rows stay (``SEED_TABLES``).

EXPAND-ONLY AND REVERSIBLE: five new tables, no existing row touched; ``downgrade`` drops
exactly them. Literal SQL only (no f-strings, bandit B608). The deferred write-mode backfill is
re-parented onto this revision so it stays the tail.
"""

from __future__ import annotations

from collections.abc import Sequence

from alembic import op

revision: str = "165_sca_b1_ingest"
down_revision: str | None = "163_etl_i2_pins_update"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

#: Written out rather than imported from the models: a migration must not change when the
#: model does. ``tests/unit/test_sca_b1_ingest.py`` pins them equal.
SC_DATASETS = ("sc_top_keywords", "sc_competing_products")
SC_OUTCOMES = ("ok", "empty", "drift", "not_logged_in", "refused")
TENANT_TABLES = ("sc_keyword_snapshots", "sc_competitor_matches", "sc_read_log")
OPS_TABLES = ("sc_competitor_products", "sc_competitor_facts")


def upgrade() -> None:
    op.execute("""
    CREATE TABLE public.sc_keyword_snapshots (
        id uuid NOT NULL,
        shop_id uuid NOT NULL,
        l1_cat_id varchar(32) NOT NULL,
        l1_cat_name varchar(200),
        rank smallint,
        keyword varchar(200) NOT NULL,
        search_cnt bigint,
        score numeric(7, 4),
        read_on date NOT NULL,
        read_week date NOT NULL,
        collected_at timestamp without time zone NOT NULL,
        raw_extra jsonb NOT NULL DEFAULT '{}'::jsonb,
        source_version varchar(64),
        created_at timestamp without time zone NOT NULL DEFAULT now(),
        updated_at timestamp without time zone NOT NULL DEFAULT now(),
        CONSTRAINT pk_sc_keyword_snapshots PRIMARY KEY (id),
        CONSTRAINT fk_sc_keyword_snapshots_shop FOREIGN KEY (shop_id) REFERENCES public.shops (id),
        CONSTRAINT uq_sc_keyword_snapshots_week UNIQUE (shop_id, l1_cat_id, keyword, read_week),
        CONSTRAINT ck_sc_keyword_snapshots_score CHECK (score IS NULL OR score BETWEEN 0 AND 100),
        CONSTRAINT ck_sc_keyword_snapshots_search_cnt CHECK (search_cnt IS NULL OR search_cnt >= 0)
    )
    """)
    op.execute("""
    CREATE INDEX ix_sc_keyword_snapshots_read ON public.sc_keyword_snapshots (shop_id, read_on)
    """)
    op.execute("""
    CREATE TABLE public.sc_competitor_matches (
        id uuid NOT NULL,
        shop_id uuid NOT NULL,
        own_item_id varchar(32) NOT NULL,
        competitor_shop_id varchar(32) NOT NULL,
        competitor_item_id varchar(32) NOT NULL,
        rank smallint NOT NULL,
        collected_on date NOT NULL,
        read_week date NOT NULL,
        created_at timestamp without time zone NOT NULL DEFAULT now(),
        CONSTRAINT pk_sc_competitor_matches PRIMARY KEY (id),
        CONSTRAINT fk_sc_competitor_matches_shop FOREIGN KEY (shop_id) REFERENCES public.shops (id),
        CONSTRAINT uq_sc_competitor_matches_week
            UNIQUE (shop_id, own_item_id, read_week, competitor_shop_id, competitor_item_id),
        CONSTRAINT ck_sc_competitor_matches_rank CHECK (rank BETWEEN 1 AND 5)
    )
    """)
    op.execute("""
    CREATE INDEX ix_sc_competitor_matches_own
        ON public.sc_competitor_matches (shop_id, own_item_id, collected_on)
    """)
    op.execute("""
    CREATE TABLE public.sc_read_log (
        id uuid NOT NULL,
        shop_id uuid NOT NULL,
        dataset varchar(32) NOT NULL,
        own_item_id varchar(32),
        read_at timestamp without time zone NOT NULL,
        outcome varchar(16) NOT NULL,
        code integer,
        n_rows integer NOT NULL DEFAULT 0,
        source_version varchar(64),
        created_at timestamp without time zone NOT NULL DEFAULT now(),
        CONSTRAINT pk_sc_read_log PRIMARY KEY (id),
        CONSTRAINT fk_sc_read_log_shop FOREIGN KEY (shop_id) REFERENCES public.shops (id),
        CONSTRAINT ck_sc_read_log_dataset
            CHECK (dataset IN ('sc_top_keywords', 'sc_competing_products')),
        CONSTRAINT ck_sc_read_log_outcome
            CHECK (outcome IN ('ok', 'empty', 'drift', 'not_logged_in', 'refused')),
        CONSTRAINT ck_sc_read_log_n_rows CHECK (n_rows >= 0)
    )
    """)
    op.execute("""
    CREATE INDEX ix_sc_read_log_due ON public.sc_read_log (shop_id, dataset, own_item_id, read_at)
    """)

    op.execute("ALTER TABLE public.sc_keyword_snapshots ENABLE ROW LEVEL SECURITY")
    op.execute("""
    CREATE POLICY sc_keyword_snapshots_select_public ON public.sc_keyword_snapshots
        FOR SELECT USING (shop_id = app_current_shop_id())
    """)
    op.execute("""
    CREATE POLICY sc_keyword_snapshots_insert_public ON public.sc_keyword_snapshots
        FOR INSERT WITH CHECK (shop_id = app_current_shop_id())
    """)
    op.execute("""
    CREATE POLICY sc_keyword_snapshots_update_public ON public.sc_keyword_snapshots
        FOR UPDATE USING (shop_id = app_current_shop_id())
        WITH CHECK (shop_id = app_current_shop_id())
    """)
    op.execute("""
    CREATE POLICY sc_keyword_snapshots_delete_public ON public.sc_keyword_snapshots
        FOR DELETE USING (shop_id = app_current_shop_id())
    """)
    op.execute("ALTER TABLE public.sc_competitor_matches ENABLE ROW LEVEL SECURITY")
    op.execute("""
    CREATE POLICY sc_competitor_matches_select_public ON public.sc_competitor_matches
        FOR SELECT USING (shop_id = app_current_shop_id())
    """)
    op.execute("""
    CREATE POLICY sc_competitor_matches_insert_public ON public.sc_competitor_matches
        FOR INSERT WITH CHECK (shop_id = app_current_shop_id())
    """)
    op.execute("""
    CREATE POLICY sc_competitor_matches_delete_public ON public.sc_competitor_matches
        FOR DELETE USING (shop_id = app_current_shop_id())
    """)
    op.execute("ALTER TABLE public.sc_read_log ENABLE ROW LEVEL SECURITY")
    op.execute("""
    CREATE POLICY sc_read_log_select_public ON public.sc_read_log
        FOR SELECT USING (shop_id = app_current_shop_id())
    """)
    op.execute("""
    CREATE POLICY sc_read_log_insert_public ON public.sc_read_log
        FOR INSERT WITH CHECK (shop_id = app_current_shop_id())
    """)
    op.execute("""
    DO $$
    BEGIN
        IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'juli_app') THEN
            GRANT SELECT, INSERT, UPDATE, DELETE ON public.sc_keyword_snapshots TO juli_app;
            GRANT SELECT, INSERT, DELETE ON public.sc_competitor_matches TO juli_app;
            GRANT SELECT, INSERT ON public.sc_read_log TO juli_app;
        END IF;
    END
    $$;
    """)

    op.execute("""
    CREATE TABLE public.sc_competitor_products (
        id uuid NOT NULL,
        competitor_shop_id varchar(32) NOT NULL,
        competitor_item_id varchar(32) NOT NULL,
        title varchar(500),
        image_hash varchar(100),
        first_seen_on date NOT NULL,
        last_changed_on date NOT NULL,
        detail_hash varchar(64) NOT NULL,
        created_at timestamp without time zone NOT NULL DEFAULT now(),
        updated_at timestamp without time zone NOT NULL DEFAULT now(),
        CONSTRAINT pk_sc_competitor_products PRIMARY KEY (id),
        CONSTRAINT uq_sc_competitor_products_item UNIQUE (competitor_shop_id, competitor_item_id)
    )
    """)
    op.execute("""
    CREATE TABLE public.sc_competitor_facts (
        id uuid NOT NULL,
        competitor_shop_id varchar(32) NOT NULL,
        competitor_item_id varchar(32) NOT NULL,
        collected_on date NOT NULL,
        price bigint,
        price_min bigint,
        price_max bigint,
        units_sold bigint,
        created_at timestamp without time zone NOT NULL DEFAULT now(),
        CONSTRAINT pk_sc_competitor_facts PRIMARY KEY (id),
        CONSTRAINT uq_sc_competitor_facts_day
            UNIQUE (competitor_shop_id, competitor_item_id, collected_on),
        CONSTRAINT ck_sc_competitor_facts_values CHECK (
            (price IS NULL OR price >= 0) AND (price_min IS NULL OR price_min >= 0)
            AND (price_max IS NULL OR price_max >= 0) AND (units_sold IS NULL OR units_sold >= 0)
        )
    )
    """)
    op.execute("ALTER TABLE public.sc_competitor_products ENABLE ROW LEVEL SECURITY")
    op.execute("""
    CREATE POLICY sc_competitor_products_ops_only ON public.sc_competitor_products
        FOR ALL TO juli_ops USING (true) WITH CHECK (true)
    """)
    op.execute("ALTER TABLE public.sc_competitor_facts ENABLE ROW LEVEL SECURITY")
    op.execute("""
    CREATE POLICY sc_competitor_facts_ops_only ON public.sc_competitor_facts
        FOR ALL TO juli_ops USING (true) WITH CHECK (true)
    """)
    op.execute("REVOKE ALL ON public.sc_competitor_products FROM PUBLIC")
    op.execute("REVOKE ALL ON public.sc_competitor_facts FROM PUBLIC")
    op.execute("""
    DO $$
    BEGIN
        IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'juli_app') THEN
            REVOKE ALL ON public.sc_competitor_products FROM juli_app;
            REVOKE ALL ON public.sc_competitor_facts FROM juli_app;
        END IF;
        IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'anon') THEN
            REVOKE ALL ON public.sc_competitor_products FROM anon;
            REVOKE ALL ON public.sc_competitor_facts FROM anon;
        END IF;
        IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'authenticated') THEN
            REVOKE ALL ON public.sc_competitor_products FROM authenticated;
            REVOKE ALL ON public.sc_competitor_facts FROM authenticated;
        END IF;
        IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'juli_ops') THEN
            GRANT SELECT, INSERT, UPDATE ON public.sc_competitor_products TO juli_ops;
            GRANT SELECT, INSERT ON public.sc_competitor_facts TO juli_ops;
        END IF;
    END
    $$;
    """)
    op.execute(
        "COMMENT ON TABLE public.sc_keyword_snapshots IS 'grain: one shop x L1 category x "
        "keyword x read week (VN ISO week); search_cnt and score as read, null if absent'"
    )
    op.execute(
        "COMMENT ON TABLE public.sc_competitor_products IS 'grain: one competitor listing; "
        "public lane, Ops-only; rewritten only on a detail_hash change'"
    )
    op.execute(
        "COMMENT ON TABLE public.sc_competitor_matches IS 'grain: one shop x own item x read "
        "week x competitor listing; at most 5 per own item and week'"
    )
    op.execute(
        "COMMENT ON TABLE public.sc_competitor_facts IS 'grain: one competitor listing x read "
        "day; micro-unit prices and units sold as read; public lane, Ops-only'"
    )
    op.execute(
        "COMMENT ON TABLE public.sc_read_log IS 'grain: one advisor read; outcome and Shopee "
        "code as read; append-only'"
    )


def downgrade() -> None:
    op.execute("""
    DO $$
    BEGIN
        IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'juli_app') THEN
            REVOKE ALL ON public.sc_keyword_snapshots FROM juli_app;
            REVOKE ALL ON public.sc_competitor_matches FROM juli_app;
            REVOKE ALL ON public.sc_read_log FROM juli_app;
        END IF;
        IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'juli_ops') THEN
            REVOKE ALL ON public.sc_competitor_products FROM juli_ops;
            REVOKE ALL ON public.sc_competitor_facts FROM juli_ops;
        END IF;
    END
    $$;
    """)
    op.execute("DROP TABLE IF EXISTS public.sc_competitor_facts")
    op.execute("DROP TABLE IF EXISTS public.sc_competitor_products")
    op.execute("DROP TABLE IF EXISTS public.sc_read_log")
    op.execute("DROP TABLE IF EXISTS public.sc_competitor_matches")
    op.execute("DROP TABLE IF EXISTS public.sc_keyword_snapshots")
