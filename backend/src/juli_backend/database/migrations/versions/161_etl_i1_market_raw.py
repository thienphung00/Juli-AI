"""Raw market intake (ETL-I1) and the competitor schema of ETL-I2 (D493, D596, Q222, Q223)

Revision ID: 161_etl_i1_market_raw
Revises: 164_sapi_cmd_platform_not_null
Create Date: 2026-12-23

Spec G-1217-etl-two-platform v7 §11.1 ETL-I1 / ETL-I2, §6 L0 row "market CSV raw (ETL-I1)".

- ``market_upload_raw`` -- PUBLIC LANE (ADR-116 §1), no ``shop_id``, raw (L0): one row per
  uploaded market file as received and parsed: the ShopeeAnalytics market-tool CSV or the
  keyword collection file; later also the Connector's ShopeeAnalytics reads (D601, t4).
  ``source`` is open short text (no CHECK: a new reader brings its own source) and ``origin``
  says ``upload`` or ``connector``. Source, collected day, keyword, uploader (a plain staff uuid, as
  111's ``created_by``), file name, file hash, row count and the parsed rows; a cell the file
  lacks is ``null`` in ``rows``, never 0 (ADR-119). Unique on (source, file hash): the same file
  again is the same row. Ops-only like 108's and 111's market tables: RLS on, the only policy
  ``TO juli_ops``, ``juli_ops`` SELECT and INSERT (raw is append-only), nothing for
  ``juli_app``, ``anon`` or ``authenticated``.
- ``market_listing_snapshots`` gains ``shop_type`` and ``brand`` (ETL-I2, Q223): nullable, no
  default, no backfill. Existing rows keep NULL.
- ``shop_competitor_pins`` -- CLIENT LANE, tenant-direct (Q223, D599): a shop's pins and
  removals on its competitor list. INTERIM: set through Ops in W4; seller pins come later
  (D494). The privacy purge (094) removes them with every other uuid ``shop_id`` table, as it
  does ``shop_keyword_seeds``. ``platform_item_id`` NULL names the whole competitor shop; the unique
  key treats that NULL as one value (an expression index on ``coalesce``). RLS on
  ``shop_id = app_current_shop_id()``; ``juli_app`` SELECT and INSERT only: nothing writes it
  yet (t2 builds the writer), and an UPDATE grant without a registered call site fails
  ``test_no_public_table_holds_update_beyond_its_call_site`` (ask Q232).

EXPAND-ONLY AND REVERSIBLE: two new tables and two nullable columns; no existing row is
touched. ``downgrade`` drops exactly those. Literal SQL only (no f-strings, bandit B608).
The deferred write-mode backfill is re-parented onto this revision so it stays the tail.
"""

from __future__ import annotations

from collections.abc import Sequence

from alembic import op

revision: str = "161_etl_i1_market_raw"
down_revision: str | None = "164_sapi_cmd_platform_not_null"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

#: Written out rather than imported from the models: a migration must not change when the
#: model does. ``tests/unit/test_market_raw_intake.py`` pins them equal.
RAW_ORIGINS = ("upload", "connector")


def upgrade() -> None:
    op.execute("""
    CREATE TABLE public.market_upload_raw (
        id uuid NOT NULL,
        platform varchar(16) NOT NULL,
        source varchar(32) NOT NULL,
        origin varchar(16),
        collected_on date NOT NULL,
        keyword varchar(200),
        uploaded_by uuid,
        file_name varchar(255),
        file_sha256 varchar(64) NOT NULL,
        row_count integer NOT NULL,
        rows jsonb NOT NULL,
        created_at timestamp without time zone NOT NULL DEFAULT now(),
        CONSTRAINT pk_market_upload_raw PRIMARY KEY (id),
        CONSTRAINT uq_market_upload_raw_file UNIQUE (source, file_sha256),
        CONSTRAINT ck_market_upload_raw_platform CHECK (platform IN ('tiktok', 'shopee')),
        CONSTRAINT ck_market_upload_raw_origin
            CHECK (origin IS NULL OR origin IN ('upload', 'connector')),
        CONSTRAINT ck_market_upload_raw_row_count CHECK (row_count >= 0)
    )
    """)
    op.execute("""
    CREATE INDEX ix_market_upload_raw_keyword
        ON public.market_upload_raw (keyword, collected_on)
    """)
    op.execute("ALTER TABLE public.market_upload_raw ENABLE ROW LEVEL SECURITY")
    op.execute("""
    CREATE POLICY market_upload_raw_ops_only ON public.market_upload_raw
        FOR ALL TO juli_ops USING (true) WITH CHECK (true)
    """)
    op.execute("REVOKE ALL ON public.market_upload_raw FROM PUBLIC")
    op.execute("""
    DO $$
    BEGIN
        IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'juli_app') THEN
            REVOKE ALL ON public.market_upload_raw FROM juli_app;
        END IF;
        IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'anon') THEN
            REVOKE ALL ON public.market_upload_raw FROM anon;
        END IF;
        IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'authenticated') THEN
            REVOKE ALL ON public.market_upload_raw FROM authenticated;
        END IF;
        IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'juli_ops') THEN
            GRANT SELECT, INSERT ON public.market_upload_raw TO juli_ops;
        END IF;
    END
    $$;
    """)
    op.execute(
        "COMMENT ON TABLE public.market_upload_raw IS 'grain: one uploaded market file "
        "(source x file hash); raw L0, public lane, Ops-only; blank cells are null, never 0'"
    )

    op.execute("""
    ALTER TABLE public.market_listing_snapshots
        ADD COLUMN shop_type varchar(32),
        ADD COLUMN brand text
    """)

    op.execute("""
    CREATE TABLE public.shop_competitor_pins (
        id uuid NOT NULL,
        shop_id uuid NOT NULL,
        platform varchar(16) NOT NULL,
        platform_shop_id varchar(32) NOT NULL,
        platform_item_id varchar(32),
        action varchar(8) NOT NULL,
        set_by uuid,
        created_at timestamp without time zone NOT NULL DEFAULT now(),
        updated_at timestamp without time zone NOT NULL DEFAULT now(),
        CONSTRAINT pk_shop_competitor_pins PRIMARY KEY (id),
        CONSTRAINT fk_shop_competitor_pins_shop FOREIGN KEY (shop_id) REFERENCES public.shops (id),
        CONSTRAINT ck_shop_competitor_pins_platform CHECK (platform IN ('tiktok', 'shopee')),
        CONSTRAINT ck_shop_competitor_pins_action CHECK (action IN ('pin', 'remove'))
    )
    """)
    op.execute("""
    CREATE UNIQUE INDEX uq_shop_competitor_pins_key ON public.shop_competitor_pins
        (shop_id, platform, platform_shop_id, coalesce(platform_item_id, ''))
    """)
    op.execute("ALTER TABLE public.shop_competitor_pins ENABLE ROW LEVEL SECURITY")
    op.execute("""
    CREATE POLICY shop_competitor_pins_select_public ON public.shop_competitor_pins
        FOR SELECT USING (shop_id = app_current_shop_id())
    """)
    op.execute("""
    CREATE POLICY shop_competitor_pins_insert_public ON public.shop_competitor_pins
        FOR INSERT WITH CHECK (shop_id = app_current_shop_id())
    """)
    op.execute("""
    DO $$
    BEGIN
        IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'juli_app') THEN
            GRANT SELECT, INSERT ON public.shop_competitor_pins TO juli_app;
        END IF;
    END
    $$;
    """)
    op.execute(
        "COMMENT ON TABLE public.shop_competitor_pins IS 'grain: one shop x platform x "
        "competitor shop x item (NULL = whole shop); action pin or remove'"
    )


def downgrade() -> None:
    op.execute("""
    DO $$
    BEGIN
        IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'juli_app') THEN
            REVOKE ALL ON public.shop_competitor_pins FROM juli_app;
        END IF;
        IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'juli_ops') THEN
            REVOKE ALL ON public.market_upload_raw FROM juli_ops;
        END IF;
    END
    $$;
    """)
    op.execute("DROP TABLE IF EXISTS public.shop_competitor_pins")
    op.execute("""
    ALTER TABLE public.market_listing_snapshots
        DROP COLUMN IF EXISTS shop_type,
        DROP COLUMN IF EXISTS brand
    """)
    op.execute("DROP TABLE IF EXISTS public.market_upload_raw")
