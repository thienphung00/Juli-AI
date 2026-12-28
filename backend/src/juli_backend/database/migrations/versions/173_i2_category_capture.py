"""ETL-I2 category half: capture_kind + category_id on the market snapshot tables (S1 Q2)

Revision ID: 173_i2_category_capture
Revises: 169_r5_decision_cards
Create Date: 2026-12-28

A Shopee category page 1 (Connector 0.3.57+) has no keyword. Both public market tables
(``market_listing_snapshots``, one row per card; ``market_keyword_snapshots``, one row per page
x sort x day) gain:

- ``capture_kind`` varchar(16) NOT NULL DEFAULT 'keyword', CHECK in ('keyword', 'category');
  every existing row reads 'keyword' (the constant default) before any new index is built;
- ``category_id`` varchar(32) NULL, Shopee's leaf ``catid`` of a category page;
- ``keyword`` becomes nullable under ``ck_<table>_capture_subject``: a keyword row has a keyword
  and no ``category_id``, a category row has a ``category_id`` and no keyword.

ADDITIVE (S1, round 2). The keyword-keyed unique constraints
(``uq_market_listing_snapshots_card``, ``uq_market_keyword_snapshots_key``) stay exactly as they
are, so during a blue/green switch the still-serving old instance's ``ON CONFLICT`` (platform,
keyword, ...) keeps its target. A category row has ``keyword`` NULL, and a plain unique
constraint treats NULLs as distinct, so category rows never collide under those constraints;
they are keyed by one partial unique index per table instead (no ``NULLS NOT DISTINCT``: every
Postgres version). The ingest names it by its columns and its ``WHERE``
(``services/ingest/market.py``); keyword upserts keep today's conflict target.

Locks per step (tables are tiny: hundreds of listing rows, a handful of summary rows), all held to
the end of this migration's one transaction (env.py ``context.begin_transaction()``):
1. ``ADD COLUMN ... DEFAULT 'keyword'`` / ``ADD COLUMN category_id``: ACCESS EXCLUSIVE,
   metadata-only (constant default, PG 11+), no rewrite; every existing row reads 'keyword';
2. ``ALTER COLUMN keyword DROP NOT NULL``: ACCESS EXCLUSIVE, metadata-only;
3. ``ADD CONSTRAINT ... CHECK``: ACCESS EXCLUSIVE while it validates the existing rows (one scan
   of a tiny table);
4. ``CREATE UNIQUE INDEX`` (not CONCURRENTLY: it sits in the transaction): SHARE, blocks writes
   for the build, well under a second here.

DOWNGRADE deletes every category row from both tables (``DELETE ... WHERE capture_kind =
'category'``) first: a row without a keyword cannot live under ``keyword NOT NULL``. Those rows
are public search cards, re-read by the next run. It then drops the two category indexes and the
CHECKs, sets ``keyword`` NOT NULL again and drops the two columns. The original constraints are
never touched.

Literal SQL only. 173 was claimed for this track; it chains on the head of its base (169) and the
coordinator re-chains it onto 172 when 169-172 land. The deferred 101 tail follows it.
"""

from __future__ import annotations

from collections.abc import Sequence

from alembic import op

revision: str = "173_i2_category_capture"
down_revision: str | None = "169_r5_decision_cards"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    # -- market_listing_snapshots ---------------------------------------------------------------
    op.execute(
        "ALTER TABLE public.market_listing_snapshots ADD COLUMN capture_kind varchar(16) "
        "NOT NULL DEFAULT 'keyword'"
    )
    op.execute("ALTER TABLE public.market_listing_snapshots ADD COLUMN category_id varchar(32)")
    op.execute("ALTER TABLE public.market_listing_snapshots ALTER COLUMN keyword DROP NOT NULL")
    op.execute(
        "ALTER TABLE public.market_listing_snapshots ADD CONSTRAINT "
        "ck_market_listing_snapshots_capture_kind CHECK "
        "(capture_kind IN ('keyword', 'category'))"
    )
    op.execute(
        "ALTER TABLE public.market_listing_snapshots ADD CONSTRAINT "
        "ck_market_listing_snapshots_capture_subject CHECK "
        "((capture_kind = 'keyword' AND keyword IS NOT NULL AND category_id IS NULL) OR "
        "(capture_kind = 'category' AND category_id IS NOT NULL AND keyword IS NULL))"
    )
    op.execute(
        "CREATE UNIQUE INDEX uq_market_listing_snapshots_category_card "
        "ON public.market_listing_snapshots (platform, category_id, sort, page, pos, "
        "collected_at) WHERE capture_kind = 'category'"
    )

    # -- market_keyword_snapshots ---------------------------------------------------------------
    op.execute(
        "ALTER TABLE public.market_keyword_snapshots ADD COLUMN capture_kind varchar(16) "
        "NOT NULL DEFAULT 'keyword'"
    )
    op.execute("ALTER TABLE public.market_keyword_snapshots ADD COLUMN category_id varchar(32)")
    op.execute("ALTER TABLE public.market_keyword_snapshots ALTER COLUMN keyword DROP NOT NULL")
    op.execute(
        "ALTER TABLE public.market_keyword_snapshots ADD CONSTRAINT "
        "ck_market_keyword_snapshots_capture_kind CHECK "
        "(capture_kind IN ('keyword', 'category'))"
    )
    op.execute(
        "ALTER TABLE public.market_keyword_snapshots ADD CONSTRAINT "
        "ck_market_keyword_snapshots_capture_subject CHECK "
        "((capture_kind = 'keyword' AND keyword IS NOT NULL AND category_id IS NULL) OR "
        "(capture_kind = 'category' AND category_id IS NOT NULL AND keyword IS NULL))"
    )
    op.execute(
        "CREATE UNIQUE INDEX uq_market_keyword_snapshots_category_key "
        "ON public.market_keyword_snapshots (platform, category_id, sort, collected_on) "
        "WHERE capture_kind = 'category'"
    )


def downgrade() -> None:
    # category rows cannot live under keyword NOT NULL: deleted first
    op.execute("DELETE FROM public.market_listing_snapshots WHERE capture_kind = 'category'")
    op.execute("DELETE FROM public.market_keyword_snapshots WHERE capture_kind = 'category'")

    op.execute("DROP INDEX IF EXISTS public.uq_market_listing_snapshots_category_card")
    op.execute(
        "ALTER TABLE public.market_listing_snapshots "
        "DROP CONSTRAINT IF EXISTS ck_market_listing_snapshots_capture_subject"
    )
    op.execute(
        "ALTER TABLE public.market_listing_snapshots "
        "DROP CONSTRAINT IF EXISTS ck_market_listing_snapshots_capture_kind"
    )
    op.execute("ALTER TABLE public.market_listing_snapshots ALTER COLUMN keyword SET NOT NULL")

    op.execute("DROP INDEX IF EXISTS public.uq_market_keyword_snapshots_category_key")
    op.execute(
        "ALTER TABLE public.market_keyword_snapshots "
        "DROP CONSTRAINT IF EXISTS ck_market_keyword_snapshots_capture_subject"
    )
    op.execute(
        "ALTER TABLE public.market_keyword_snapshots "
        "DROP CONSTRAINT IF EXISTS ck_market_keyword_snapshots_capture_kind"
    )
    op.execute("ALTER TABLE public.market_keyword_snapshots ALTER COLUMN keyword SET NOT NULL")

    op.execute("ALTER TABLE public.market_keyword_snapshots DROP COLUMN IF EXISTS category_id")
    op.execute("ALTER TABLE public.market_keyword_snapshots DROP COLUMN IF EXISTS capture_kind")
    op.execute("ALTER TABLE public.market_listing_snapshots DROP COLUMN IF EXISTS category_id")
    op.execute("ALTER TABLE public.market_listing_snapshots DROP COLUMN IF EXISTS capture_kind")
