"""``juli_app`` may no longer change what a shop IS, nor whose a Connector token is (owner D339 1a)

Revision ID: 152_b10_shop_identity_lock
Revises: 151_b9_connector_read_lease
Create Date: 2026-12-11

Batch 10 (TD-02): the identity lock written on the b1207 sample-reload branch as migration 145,
with its ``sandbox_write`` credential check, never shipped; it lands here renumbered.

THE GAP. Migration 058 granted ``juli_app`` table-wide UPDATE on ``shops`` for one write
(``is_active``). With it the runtime role could also rewrite ``kind``, ``shopee_shop_id``,
``platform``, ``shop_name`` ...: a real shop retagged ``kind = 'sample'`` with a reserved id is
the spoofing vector the sample reload (150) has to guard against. Migration 088 did the same on
``ingest_tokens``: ``shop_id`` was UPDATE-able, so a token could be moved to another shop.

WHAT IT DOES.

- ``shops``: table-level ``REVOKE UPDATE`` (a column REVOKE alone does nothing while a table
  grant stands; a table REVOKE also drops every column grant), then ``GRANT UPDATE (is_active,
  updated_at)`` -- the only columns the app writes (``is_active`` on pause / reconnect / Ops
  disconnect; ``updated_at`` from the ORM's ``onupdate``).
- ``ingest_tokens``: the same, re-granting only the columns ``services/ingest/pairing.py``
  writes: ``revoked_at``, ``revoked_reason`` (revoke), ``superseded_at`` (rotation),
  ``install_id`` (multi-computer backfill, 135), ``last_used_at`` (the last-use stamp).
  ``shop_id``, ``id``, ``token_hash``, ``platform``, ``created_at`` ... are not UPDATE-able.
- ``public.mark_shop_sandbox(uuid)``: the one other app write of ``kind`` -- the TikTok connect
  marks a shop connected under a ``sandbox_write`` credential ``'sandbox'``
  (``core/security/tiktok_oauth.py``). SECURITY DEFINER (owner bypasses RLS, so the user check is
  explicit): it changes ``kind`` ``'real'`` -> ``'sandbox'`` only, never to or from anything
  else, only for a shop that holds a ``sandbox_write`` credential (130's backfill condition;
  the connect writes that row earlier in the same transaction), and only for a shop the CURRENT
  app user (``app_current_user_id()``, the GUC ``with_user_scope`` sets) may act on -- the same
  predicate as the ``shops_update_public`` policy (130: business member, shop member, or owner
  with no row). Membership alone never flips a real shop. Returns whether a row changed.
  ``search_path = pg_catalog, pg_temp``, every relation qualified; EXECUTE revoked from PUBLIC,
  granted to ``juli_app`` only (061 / 102 shape).

- ``ingest_raw_payloads`` (owner Q118, batch 10): 088 made it append-only (SELECT, INSERT), but
  the batch 8 settled re-read (``services/ingest/gateway.py`` ``_advance_settled_read``) moves
  ``captured_at`` forward on a duplicate post of a settling dataset, which ``juli_app`` could not
  do. ``GRANT UPDATE (captured_at)`` only, and an UPDATE policy keyed to the shop scope
  (``shop_id = app_current_shop_id()``, 088's clause): a post moves its own shop's stamp, never
  another shop's, and no other column of a raw payload is UPDATE-able.

Other ``shops`` writers are SECURITY DEFINER functions owned by the migration role and keep
working: ``record_tiktok_numeric_shop_id`` (102), ``ops_transfer_shop`` (083),
``businesses_backfill_batch`` (130). The sample loader now writes ``kind = 'sample'`` in its
INSERT and refuses to retag an existing shop.

REVERSIBLE (ADR-027): ``downgrade`` drops the function and restores 058's / 088's table-level
UPDATE grants, then drops the raw-payload UPDATE policy and its column grant. No row is moved.
"""

from __future__ import annotations

from collections.abc import Sequence

from alembic import op

revision: str = "152_b10_shop_identity_lock"
down_revision: str | None = "151_b9_connector_read_lease"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    if op.get_bind().dialect.name != "postgresql":
        return
    op.execute("""
    DO $$
    BEGIN
        IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'juli_app') THEN
            REVOKE UPDATE ON public.shops FROM juli_app;
            GRANT UPDATE (is_active, updated_at) ON public.shops TO juli_app;
            REVOKE UPDATE ON public.ingest_tokens FROM juli_app;
            GRANT UPDATE (revoked_at, revoked_reason, superseded_at, install_id, last_used_at)
                ON public.ingest_tokens TO juli_app;
        END IF;
    END
    $$;
    """)
    op.execute("""
    CREATE OR REPLACE FUNCTION public.mark_shop_sandbox(p_shop uuid)
    RETURNS boolean
      LANGUAGE sql
      VOLATILE
      SECURITY DEFINER
      SET search_path = pg_catalog, pg_temp
      AS $fn$
        WITH changed AS (
            UPDATE public.shops AS s
               SET kind = 'sandbox',
                   updated_at = pg_catalog.now()
             WHERE s.id = p_shop
               AND s.kind = 'real'
               AND EXISTS (SELECT 1 FROM public.tiktok_credentials AS c
                            WHERE c.shop_id = s.id AND c.capability = 'sandbox_write')
               AND public.app_current_user_id() IS NOT NULL
               AND (
                    EXISTS (SELECT 1 FROM public.business_members AS bm
                             WHERE bm.business_id = s.business_id
                               AND bm.user_id = public.app_current_user_id()
                               AND bm.removed_at IS NULL)
                 OR EXISTS (SELECT 1 FROM public.shop_members AS m
                             WHERE m.shop_id = s.id
                               AND m.user_id = public.app_current_user_id()
                               AND m.removed_at IS NULL)
                 OR (s.user_id = public.app_current_user_id()
                     AND NOT EXISTS (SELECT 1 FROM public.shop_members AS m
                                      WHERE m.shop_id = s.id
                                        AND m.user_id = public.app_current_user_id())
                     AND NOT EXISTS (SELECT 1 FROM public.business_members AS bm
                                      WHERE bm.business_id = s.business_id
                                        AND bm.user_id = public.app_current_user_id()))
               )
            RETURNING s.id
        )
        SELECT EXISTS (SELECT 1 FROM changed)
      $fn$;
    """)
    op.execute(
        "DROP POLICY IF EXISTS ingest_raw_payloads_update_public ON public.ingest_raw_payloads"
    )
    op.execute(
        "CREATE POLICY ingest_raw_payloads_update_public ON public.ingest_raw_payloads "
        "FOR UPDATE USING (shop_id = public.app_current_shop_id()) "
        "WITH CHECK (shop_id = public.app_current_shop_id())"
    )
    op.execute("REVOKE ALL ON FUNCTION public.mark_shop_sandbox(uuid) FROM PUBLIC")
    op.execute("""
    DO $$
    BEGIN
        IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'juli_app') THEN
            GRANT EXECUTE ON FUNCTION public.mark_shop_sandbox(uuid) TO juli_app;
            GRANT UPDATE (captured_at) ON public.ingest_raw_payloads TO juli_app;
        END IF;
    END
    $$;
    """)


def downgrade() -> None:
    if op.get_bind().dialect.name != "postgresql":
        return
    op.execute("DROP FUNCTION IF EXISTS public.mark_shop_sandbox(uuid)")
    op.execute(
        "DROP POLICY IF EXISTS ingest_raw_payloads_update_public ON public.ingest_raw_payloads"
    )
    op.execute("""
    DO $$
    BEGIN
        IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'juli_app') THEN
            REVOKE UPDATE ON public.shops FROM juli_app;
            GRANT UPDATE ON public.shops TO juli_app;
            REVOKE UPDATE ON public.ingest_tokens FROM juli_app;
            GRANT UPDATE ON public.ingest_tokens TO juli_app;
            REVOKE UPDATE ON public.ingest_raw_payloads FROM juli_app;
        END IF;
    END
    $$;
    """)
