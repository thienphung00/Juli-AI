"""ETL-B15: shop-level production-write rows and the per-shop off row (ADR-085, D626)

Revision ID: 171_b15_tiktok_write_targets
Revises: 173_i2_category_capture
Create Date: 2026-12-27

ADR-085 amendment 2026-12-24 §3: a coupon or a shipping discount covers the whole shop, so its
``production_write_authorizations`` row names no product. It is keyed by shop, mutation kind and
target (the coupon / activity id, or ``new`` for a create), still single-use and expiring.

On both ``production_write_authorizations`` (044) and ``production_write_audit`` (047):

- ``tiktok_product_id`` DROP NOT NULL;
- ``target_id varchar(100)`` added, nullable (NULL = no target: the listing edit, price, variations);
- a CHECK that an empty product is allowed only for the six shop-level kinds
  (``promotion.create_coupon``, ``promotion.update_coupon``, ``promotion.deactivate_coupon``,
  ``promotion.create_shipping_discount``, ``promotion.update_shipping_discount``,
  ``promotion.deactivate_shipping_discount``; ``models.plans_execution.SHOP_LEVEL_MUTATION_KINDS``).
  Every existing row names a product, so the CHECK holds for them.

On ``production_write_shops`` (097), for D626 (per-shop enable ON by default for the B15 kinds):
``enabled boolean NOT NULL DEFAULT true``. Every existing row stays on; ``false`` is the explicit
off row. (This third table is beyond the brief's two; it is the only way to express "an explicit
off row disables" once "no row" means "on".)

No data moves, no grant or policy changes (column grants follow the tables' existing grants).
Prod shape read 2026-12-27: both 044/047 tables empty, product NOT NULL, no target column.

171 was claimed for this track; it chains on 168 (the tip's head) because 169 and 170 belong to
other batches and are not on the tip. The coordinator re-parents it at rebase. The deferred 101
tail follows it.

DOWNGRADE reverses exactly: drop the checks, drop the columns, SET NOT NULL on the product. It
fails while a shop-level row (empty product) exists -- which is correct: such a row has no
pre-171 representation, and dropping it silently would erase an audit record.
"""

from __future__ import annotations

from collections.abc import Sequence

from alembic import op

revision: str = "171_b15_tiktok_write_targets"
down_revision: str | None = "173_i2_category_capture"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.execute(
        "ALTER TABLE public.production_write_authorizations "
        "ALTER COLUMN tiktok_product_id DROP NOT NULL"
    )
    op.execute(
        "ALTER TABLE public.production_write_authorizations "
        "ADD COLUMN IF NOT EXISTS target_id varchar(100)"
    )
    op.execute(
        "ALTER TABLE public.production_write_authorizations "
        "ADD CONSTRAINT ck_production_write_authorizations_product_or_shop_level "
        "CHECK (tiktok_product_id IS NOT NULL OR mutation_kind IN ("
        "'promotion.create_coupon', 'promotion.update_coupon', "
        "'promotion.deactivate_coupon', 'promotion.create_shipping_discount', "
        "'promotion.update_shipping_discount', 'promotion.deactivate_shipping_discount'))"
    )
    op.execute(
        "ALTER TABLE public.production_write_audit ALTER COLUMN tiktok_product_id DROP NOT NULL"
    )
    op.execute(
        "ALTER TABLE public.production_write_audit ADD COLUMN IF NOT EXISTS target_id varchar(100)"
    )
    op.execute(
        "ALTER TABLE public.production_write_audit "
        "ADD CONSTRAINT ck_production_write_audit_product_or_shop_level "
        "CHECK (tiktok_product_id IS NOT NULL OR mutation_kind IN ("
        "'promotion.create_coupon', 'promotion.update_coupon', "
        "'promotion.deactivate_coupon', 'promotion.create_shipping_discount', "
        "'promotion.update_shipping_discount', 'promotion.deactivate_shipping_discount'))"
    )
    op.execute(
        "ALTER TABLE public.production_write_shops "
        "ADD COLUMN IF NOT EXISTS enabled boolean NOT NULL DEFAULT true"
    )


def downgrade() -> None:
    op.execute("ALTER TABLE public.production_write_shops DROP COLUMN IF EXISTS enabled")
    op.execute(
        "ALTER TABLE public.production_write_audit "
        "DROP CONSTRAINT IF EXISTS ck_production_write_audit_product_or_shop_level"
    )
    op.execute("ALTER TABLE public.production_write_audit DROP COLUMN IF EXISTS target_id")
    op.execute(
        "ALTER TABLE public.production_write_audit ALTER COLUMN tiktok_product_id SET NOT NULL"
    )
    op.execute(
        "ALTER TABLE public.production_write_authorizations "
        "DROP CONSTRAINT IF EXISTS ck_production_write_authorizations_product_or_shop_level"
    )
    op.execute("ALTER TABLE public.production_write_authorizations DROP COLUMN IF EXISTS target_id")
    op.execute(
        "ALTER TABLE public.production_write_authorizations "
        "ALTER COLUMN tiktok_product_id SET NOT NULL"
    )
