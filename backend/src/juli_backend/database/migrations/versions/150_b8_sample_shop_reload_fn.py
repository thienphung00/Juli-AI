"""The sample shop's nightly reload deletes through one owner function (b5, owner #335 option a)

Revision ID: 150_b8_sample_shop_reload_fn
Revises: 149_b7_invite_business_wide
Create Date: 2026-12-09

Built as 144 on an unmerged branch (never deployed); renumbered 150 for batch 8.

The reviewer sample shop (``shops.kind = 'sample'``) reloads itself every night
(``juli_backend.sample_shop_reload``, ``services/sample_shop/reload.py``) as ``juli_app``. Its
inserts go through the app's own ingest path (grants already there); the DELETE of the old window
does not: ``juli_app`` holds no DELETE on most of the generated tables (043 / 054 / 058 ...). So
the delete runs in ``public.sample_shop_replace_generated(p_delete boolean, p_expected uuid)``,
SECURITY DEFINER,
owned by the migration role, EXECUTE for ``juli_app`` only (revoked from PUBLIC).

It takes NO shop id. It finds the one shop with ``kind = 'sample'``, platform ``shopee`` and a
``shopee_shop_id`` inside the reserved synthetic range (990000000000..990000000999,
``services/sample_shop/catalog.py``), and refuses (raises, nothing written) when there is not
exactly one, or when that shop holds a credential (TikTok credential, ingest token,
production-write row) or Connector data (an ``ingest_raw_payloads`` row with ``token_id`` set: the
loader always posts NULL; ``juli_app`` may UPDATE ``shops.kind`` / ``shopee_shop_id``, so a real
shop could be retagged). It first takes
``pg_advisory_xact_lock`` (one reload at a time). Its ``search_path`` is ``pg_catalog, pg_temp``
(``public`` is not on it: every public relation is written ``public.<name>``, every catalogue
relation ``pg_catalog.<name>``): a caller's temp table cannot shadow what the function reads or
builds SQL from. ``p_delete = false`` only returns the shop id. ``p_delete = true`` refuses unless
``p_expected`` (the id the caller's ``p_delete = false`` call returned) equals the shop it finds
again -- a check only, never a shop id to write -- then, in one transaction, for that shop only:

- clears the nullable pointers that a kept row of the shop holds into a generated table
  (``platform_items.raw_payload_id``, as ``reset.plan_reload_detaches``); a non-nullable one is
  refused;
- deletes the shop's rows from exactly the loader's ``GENERATED_TABLES``
  (``services/sample_shop/reset.py``; a unit test keeps the two lists equal), each referencing
  table before the table it references (read from ``pg_constraint``).

Cards, approvals, plans, consent, the shop row and every other kept table are untouched.
REVERSIBLE: ``downgrade`` drops the function. No row is moved by the migration itself.
"""

from __future__ import annotations

from collections.abc import Sequence

from alembic import op

revision: str = "150_b8_sample_shop_reload_fn"
down_revision: str | None = "149_b7_invite_business_wide"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    if op.get_bind().dialect.name != "postgresql":
        return
    op.execute("""
    CREATE OR REPLACE FUNCTION public.sample_shop_replace_generated(
        p_delete boolean,
        p_expected uuid
    )
    RETURNS TABLE (out_shop_id uuid, out_deleted bigint)
    LANGUAGE plpgsql VOLATILE SECURITY DEFINER SET search_path = pg_catalog, pg_temp
    AS $fn$
    DECLARE
        v_tables text[] := ARRAY[
            'bronze.order_raw_payloads',
            'bronze.return_raw_payloads',
            'bronze.ctor_performance_raw_payloads',
            'bronze.live_hours_raw_payloads',
            'silver.orders',
            'silver.returns',
            'public.ingest_raw_payloads',
            'public.ingest_dataset_status',
            'public.platform_daily_metrics',
            'public.platform_period_metrics',
            'public.order_items',
            'public.order_lines',
            'public.order_price_details',
            'public.order_settlements',
            'public.order_finance_transactions',
            'public.order_cost_fetches',
            'public.settlements',
            'public.affiliate_lines',
            'public.ads_change_log',
            'public.shop_health_daily',
            'public.shop_metrics_daily',
            'public.product_metrics_daily',
            'public.source_metrics_daily',
            'public.product_channel_metrics_daily',
            'public.shop_channel_metrics_daily',
            'public.shop_facts_status',
            'public.campaign_metrics_daily',
            'public.shopee_opportunities',
            'public.platform_promotions',
            'public.platform_product_flags',
            'public.platform_item_snapshots',
            'public.shop_daily_products',
            'public.shop_daily_streams',
            'public.shop_metric_rankings',
            'public.product_snapshots',
            'public.stock_history',
            'public.shop_ingestion_state'
        ];
        v_shop uuid;
        v_shops uuid[];
        v_found integer;
        v_remaining text[];
        v_ready text[];
        v_table text;
        v_fk record;
        v_rows bigint;
        v_total bigint := 0;
    BEGIN
        -- one reload at a time: a second caller waits here until the first one's transaction
        -- ends (key 0x6A6C2D736D70666E = "jl-smpfn", used by nothing else; the worker's run-wide
        -- lock in services/sample_shop/reload.py is a different key, "jl-smprn")
        PERFORM pg_catalog.pg_advisory_xact_lock(7668554239285683822);
        -- assignments, not SELECT ... INTO: the additive deploy gate reads a statement that
        -- starts with SELECT and holds INTO as a data-moving SELECT INTO
        v_shops := (
            SELECT array_agg(s.id ORDER BY s.id)
              FROM public.shops AS s
             WHERE s.kind = 'sample'
               AND s.platform = 'shopee'
               AND (CASE WHEN s.shopee_shop_id ~ '^[0-9]{1,18}$'
                         THEN s.shopee_shop_id::bigint END)
                   BETWEEN 990000000000 AND 990000000999
        );
        v_found := coalesce(cardinality(v_shops), 0);
        v_shop := v_shops[1];
        IF v_found = 0 THEN
            RAISE EXCEPTION 'sample shop reload refused: no sample shop in the reserved range'
                USING ERRCODE = 'P0001';
        END IF;
        IF v_found > 1 THEN
            RAISE EXCEPTION 'sample shop reload refused: % sample shops in the reserved range',
                v_found USING ERRCODE = 'P0001';
        END IF;
        IF EXISTS (SELECT 1 FROM public.tiktok_credentials WHERE shop_id = v_shop)
           OR EXISTS (SELECT 1 FROM public.ingest_tokens WHERE shop_id = v_shop)
           OR EXISTS (SELECT 1 FROM public.production_write_shops WHERE shop_id = v_shop) THEN
            RAISE EXCEPTION 'sample shop reload refused: the shop holds a credential'
                USING ERRCODE = 'P0001';
        END IF;
        -- a real shop retagged as the sample shop (juli_app may UPDATE shops) still
        -- holds the payloads its Connector posted (token_id set; the loader posts NULL)
        IF EXISTS (SELECT 1 FROM public.ingest_raw_payloads AS p
                    WHERE p.shop_id = v_shop AND p.token_id IS NOT NULL) THEN
            RAISE EXCEPTION 'sample shop reload refused: the shop holds Connector data'
                USING ERRCODE = 'P0001';
        END IF;

        IF NOT p_delete THEN
            RETURN QUERY SELECT v_shop, 0::bigint;
            RETURN;
        END IF;
        -- the caller names the shop it found (p_delete = false); any other one: write nothing.
        -- Only a check: the function never takes the shop to write from its caller.
        IF p_expected IS NULL OR p_expected <> v_shop THEN
            RAISE EXCEPTION 'sample shop reload refused: the sample shop is not the one expected'
                USING ERRCODE = 'P0001';
        END IF;

        -- a kept row of this shop pointing at a generated row loses only the pointer
        FOR v_fk IN
            SELECT cn.nspname AS child_schema,
                   cc.relname AS child_table,
                   pn.nspname || '.' || pc.relname AS parent,
                   (SELECT bool_and(NOT a.attnotnull)
                      FROM unnest(con.conkey) AS k(n)
                      JOIN pg_catalog.pg_attribute AS a
                        ON a.attrelid = con.conrelid AND a.attnum = k.n
                   ) AS nullable,
                   (SELECT string_agg(format('%I = NULL', a.attname), ', ')
                      FROM unnest(con.conkey) AS k(n)
                      JOIN pg_catalog.pg_attribute AS a
                        ON a.attrelid = con.conrelid AND a.attnum = k.n
                   ) AS set_list,
                   (SELECT string_agg(format('%I IS NOT NULL', a.attname), ' AND ')
                      FROM unnest(con.conkey) AS k(n)
                      JOIN pg_catalog.pg_attribute AS a
                        ON a.attrelid = con.conrelid AND a.attnum = k.n
                   ) AS set_filter
              FROM pg_catalog.pg_constraint AS con
              JOIN pg_catalog.pg_class AS cc ON cc.oid = con.conrelid
              JOIN pg_catalog.pg_namespace AS cn ON cn.oid = cc.relnamespace
              JOIN pg_catalog.pg_class AS pc ON pc.oid = con.confrelid
              JOIN pg_catalog.pg_namespace AS pn ON pn.oid = pc.relnamespace
             WHERE con.contype = 'f'
               AND NOT cc.relispartition
               AND cc.relpersistence = 'p'
               AND pn.nspname || '.' || pc.relname = ANY (v_tables)
               AND cn.nspname || '.' || cc.relname <> ALL (v_tables)
               AND EXISTS (
                   SELECT 1 FROM pg_catalog.pg_attribute AS sa
                    WHERE sa.attrelid = con.conrelid AND sa.attname = 'shop_id'
                      AND sa.attnum > 0 AND NOT sa.attisdropped
               )
        LOOP
            IF NOT v_fk.nullable THEN
                RAISE EXCEPTION 'sample shop reload refused: %.% references %: classify it',
                    v_fk.child_schema, v_fk.child_table, v_fk.parent USING ERRCODE = 'P0001';
            END IF;
            EXECUTE format(
                'UPDATE %I.%I SET %s WHERE shop_id = $1 AND %s',
                v_fk.child_schema, v_fk.child_table, v_fk.set_list, v_fk.set_filter
            ) USING v_shop;
        END LOOP;

        -- the generated tables, each referencing table before the table it references
        v_remaining := (
            SELECT array_agg(t) FROM unnest(v_tables) AS t WHERE to_regclass(t) IS NOT NULL
        );
        WHILE coalesce(cardinality(v_remaining), 0) > 0 LOOP
            v_ready := (
                SELECT array_agg(t)
                  FROM unnest(v_remaining) AS t
                 WHERE NOT EXISTS (
                       SELECT 1
                         FROM pg_catalog.pg_constraint AS con
                         JOIN pg_catalog.pg_class AS cc ON cc.oid = con.conrelid
                         JOIN pg_catalog.pg_namespace AS cn ON cn.oid = cc.relnamespace
                        WHERE con.contype = 'f'
                          AND NOT cc.relispartition
                          AND con.confrelid = to_regclass(t)
                          AND con.conrelid <> con.confrelid
                          AND cn.nspname || '.' || cc.relname = ANY (v_remaining)
                 )
            );
            IF v_ready IS NULL THEN
                RAISE EXCEPTION 'sample shop reload refused: foreign-key cycle among %',
                    v_remaining USING ERRCODE = 'P0001';
            END IF;
            FOREACH v_table IN ARRAY v_ready LOOP
                EXECUTE format(
                    'DELETE FROM %I.%I WHERE shop_id = $1',
                    split_part(v_table, '.', 1), split_part(v_table, '.', 2)
                ) USING v_shop;
                GET DIAGNOSTICS v_rows = ROW_COUNT;
                v_total := v_total + v_rows;
            END LOOP;
            v_remaining := (
                SELECT array_agg(t) FROM unnest(v_remaining) AS t WHERE t <> ALL (v_ready)
            );
        END LOOP;

        RETURN QUERY SELECT v_shop, v_total;
    END
    $fn$;
    """)
    op.execute(
        "REVOKE ALL ON FUNCTION public.sample_shop_replace_generated(boolean, uuid) FROM PUBLIC"
    )
    op.execute("""
    DO $$
    BEGIN
        IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'juli_app') THEN
            GRANT EXECUTE ON FUNCTION public.sample_shop_replace_generated(boolean, uuid) TO juli_app;
        END IF;
    END
    $$;
    """)


def downgrade() -> None:
    if op.get_bind().dialect.name != "postgresql":
        return
    op.execute("DROP FUNCTION IF EXISTS public.sample_shop_replace_generated(boolean, uuid)")
