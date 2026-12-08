"""An invite grants the client's whole business: upgrade invite-only members (D385)

Revision ID: 149_b7_invite_business_wide
Revises: 148_b7_tiktok_rekey_readcount
Create Date: 2026-12-08

Owner decision D385: accepting a shop invite makes the person an active member of the business that
owns the shop, so they see every shop of it on every platform (a TikTok shop next to the Shopee shop
they were invited to). New accepts do this in ``services/ops/invites.py``. People who joined before
this release have a ``shop_members`` row and no ``business_members`` row; this migration adds the
function that upgrades them.

The additive gate refuses a data step in a migration (a bare INSERT, see 130), so the step is
AUTOMATIC the way 130's backfill is: ``public.businesses_upgrade_invite_members()`` is created here
(SECURITY DEFINER, ``juli_ops`` only) and ``services/businesses/backfill.py`` calls it on every run of
the ``businesses_backfill`` job (beat every 10 minutes and once at worker start, so within seconds of
the deploy's worker restart). No manual step.

What it does: one ``business_members`` row (role ``member``, ``added_via = 'backfill'``: the row was
made by the system, not by the person accepting an invite, so it carries no ``invite_id``; the CHECK
allows owner|invite|backfill) for every ACTIVE ``shop_members`` row of a shop with a business whose
user has NO ``business_members`` row in that business. A removed business row also counts as "has a
row": an owner who removed someone from the business is never undone by the job (removal stays final;
a new invite re-adds them). Idempotent: a second run finds nothing. Returns the number of rows added.

EXPAND-ONLY AND REVERSIBLE: one new function, no table or column changes, nothing run here.
``downgrade`` drops it; the rows it added stay (they are ordinary member rows).
"""

from __future__ import annotations

from collections.abc import Sequence

from alembic import op

revision: str = "149_b7_invite_business_wide"
down_revision: str | None = "148_b7_tiktok_rekey_readcount"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

OPS_ROLE = "juli_ops"
UPGRADE_FN = "public.businesses_upgrade_invite_members()"


def upgrade() -> None:
    op.execute("""
    CREATE OR REPLACE FUNCTION public.businesses_upgrade_invite_members()
    RETURNS integer
    LANGUAGE sql VOLATILE SECURITY DEFINER SET search_path = pg_catalog, public
    AS $fn$
        WITH added AS (
            INSERT INTO public.business_members (id, business_id, user_id, role, email, added_via)
            SELECT DISTINCT ON (s.business_id, m.user_id)
                   gen_random_uuid(), s.business_id, m.user_id, 'member', lower(u.email), 'backfill'
              FROM public.shop_members m
              JOIN public.shops s ON s.id = m.shop_id AND s.business_id IS NOT NULL
              JOIN public.users u ON u.id = m.user_id
             WHERE m.removed_at IS NULL
               AND NOT EXISTS (SELECT 1 FROM public.business_members bm
                                WHERE bm.business_id = s.business_id AND bm.user_id = m.user_id)
             ORDER BY s.business_id, m.user_id, m.added_at
            ON CONFLICT DO NOTHING
            RETURNING 1
        )
        SELECT count(*)::integer FROM added
    $fn$;
    """)
    op.execute(f"REVOKE ALL ON FUNCTION {UPGRADE_FN} FROM PUBLIC")
    op.execute(f"GRANT EXECUTE ON FUNCTION {UPGRADE_FN} TO {OPS_ROLE}")


def downgrade() -> None:
    op.execute(f"DROP FUNCTION IF EXISTS {UPGRADE_FN}")
