"""Module 5, Plans, execution and measurement: production-write authorizations, shops and audit.

Split out of ``models/models.py`` (split Phase 2, P2-A1); ``models.models`` re-exports
every name, so existing imports keep working.
"""

import uuid
from datetime import datetime

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    String,
    Text,
    func,
    true,
)
from sqlalchemy.orm import Mapped, mapped_column

from juli_backend.orm_base import Base

#: ADR-116 §6 (migration 106): the platform of a production-write row; every row
#: written before phase 2 (Shopee) is a TikTok row.
WRITE_PLATFORM_TIKTOK = "tiktok"

#: ADR-085 amendment 2026-12-24 §3 (ETL-B15, migration 171): the mutation kinds that cover the
#: whole shop (a coupon, a shipping discount) and so name no product. Their authorization and
#: audit rows leave the product empty and name a ``target_id`` (the coupon / activity id, or
#: :data:`TARGET_NEW` for a create). Every other kind must name a product; the CHECK below and
#: migration 171's carry this exact list.
SHOP_LEVEL_MUTATION_KINDS: tuple[str, ...] = (
    "promotion.create_coupon",
    "promotion.update_coupon",
    "promotion.deactivate_coupon",
    "promotion.create_shipping_discount",
    "promotion.update_shipping_discount",
    "promotion.deactivate_shipping_discount",
)
#: The target of a create: the coupon or activity does not exist yet.
TARGET_NEW = "new"


def _shop_level_product_check(table: str) -> CheckConstraint:
    kinds = ", ".join(f"'{kind}'" for kind in SHOP_LEVEL_MUTATION_KINDS)
    return CheckConstraint(
        f"tiktok_product_id IS NOT NULL OR mutation_kind IN ({kinds})",
        name=f"ck_{table}_product_or_shop_level",
    )


class ProductionWriteAuthorization(Base):
    """Single-use owner authorization for a production mutation on a listing.

    Scoped to exactly one shop, one product, and one mutation kind. Expires
    after a configurable TTL (default 24h) and is consumed atomically by the
    write path. An operator issues authorizations after verifying the
    credential binding; a revoked authorization is preserved for audit.

    Tenant treatment: direct shop_id (ADR-068 decision, #1328).
    """

    __tablename__ = "production_write_authorizations"

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    shop_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("shops.id"), nullable=False)
    #: Empty only for a shop-level kind (:data:`SHOP_LEVEL_MUTATION_KINDS`, migration 171).
    tiktok_product_id: Mapped[str | None] = mapped_column(String(100))
    #: ADR-116 §6 (migration 106): the platform and its product id. Written beside
    #: ``tiktok_product_id``; reads prefer ``platform_product_id`` and fall back to it.
    platform: Mapped[str] = mapped_column(
        String(32), nullable=False, default=WRITE_PLATFORM_TIKTOK, server_default="tiktok"
    )
    platform_product_id: Mapped[str | None] = mapped_column(String(100))
    mutation_kind: Mapped[str] = mapped_column(String(100), nullable=False)
    #: ETL-B15 (migration 171): the coupon / activity id the mutation acts on, or ``new`` for
    #: a create. NULL for the listing edit and the product-level kinds without a target.
    target_id: Mapped[str | None] = mapped_column(String(100))
    authorized_by: Mapped[str] = mapped_column(String(255), nullable=False)
    reason: Mapped[str | None] = mapped_column(Text)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=False), nullable=False)
    consumed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=False))
    consumed_by_run_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("workflow_runs.id"))
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=False))
    revoke_reason: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(server_default=func.now())

    __table_args__ = (
        Index("ix_production_write_authorizations_shop_id", "shop_id"),
        Index(
            "ix_production_write_authorizations_lookup",
            "shop_id",
            "tiktok_product_id",
            "mutation_kind",
        ),
        Index(
            "ix_production_write_authorizations_platform_lookup",
            "shop_id",
            "platform",
            "platform_product_id",
            "mutation_kind",
        ),
        _shop_level_product_check("production_write_authorizations"),
    )


class ProductionWriteShop(Base):
    """A shop the owner has turned production writes on for (fast track P61-B, D71.2).

    One row per shop, written by the owner on an admin connection (``juli_app``
    holds SELECT only, migration 097). It is one gate among ADR-085's: the
    global ``PRODUCTION_WRITE_ENABLED`` flag, the kill switch, the RLS boot
    check, the red-team attestation and the per-mutation
    ``production_write_authorizations`` row must all still pass. Without a row,
    a shop's writes stay on the sandbox even with the global flag on. Turning a
    shop off again = deleting its row.

    ETL-B15 (D626, migration 171): for the B15 TikTok kinds the enable is ON by default --
    no row counts as enabled -- and ``enabled = false`` is the explicit off row. "On" still
    writes nothing without that mutation's authorization row. The listing edit keeps the
    opt-in row above (an off row turns it off too).

    Tenant treatment: direct shop_id.
    """

    __tablename__ = "production_write_shops"

    shop_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("shops.id"), primary_key=True)
    enabled_by: Mapped[str] = mapped_column(String(255), nullable=False)
    enabled: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=True, server_default=true()
    )
    reason: Mapped[str | None] = mapped_column(Text)
    enabled_at: Mapped[datetime] = mapped_column(server_default=func.now(), nullable=False)


class ProductionWriteAudit(Base):
    """Append-only audit trail of every production write attempt (issue #1337).

    Records every production write attempt—allowed and refused—carrying:
    - run_id: the workflow run identifier
    - shop_id: the tenant (for RLS isolation)
    - tiktok_product_id: the target product
    - mutation_kind: the operation type
    - authorization_id: set if attempt succeeded, NULL if refused
    - precondition_name: set if attempt was refused, NULL if succeeded
    - release_sha: the deployed release SHA
    - created_at: server timestamp

    Tenant treatment: direct shop_id (ADR-068 decision, #1328).
    Append-only: no UPDATE or DELETE grants to juli_app.
    """

    __tablename__ = "production_write_audit"

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    run_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("workflow_runs.id"), nullable=False)
    shop_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("shops.id"), nullable=False)
    #: Empty only for a shop-level kind (migration 171), as on the authorization.
    tiktok_product_id: Mapped[str | None] = mapped_column(String(100))
    #: ADR-116 §6 (migration 106), as on ``production_write_authorizations``.
    platform: Mapped[str] = mapped_column(
        String(32), nullable=False, default=WRITE_PLATFORM_TIKTOK, server_default="tiktok"
    )
    platform_product_id: Mapped[str | None] = mapped_column(String(100))
    mutation_kind: Mapped[str] = mapped_column(String(100), nullable=False)
    #: ETL-B15 (migration 171): the target the attempt named (see the authorization).
    target_id: Mapped[str | None] = mapped_column(String(100))
    authorization_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("production_write_authorizations.id")
    )
    precondition_name: Mapped[str | None] = mapped_column(String(100))
    release_sha: Mapped[str] = mapped_column(String(40), nullable=False)
    created_at: Mapped[datetime] = mapped_column(server_default=func.now())

    __table_args__ = (
        Index("ix_production_write_audit_shop_id", "shop_id"),
        Index("ix_production_write_audit_run_id", "run_id"),
        Index("ix_production_write_audit_created_at", "created_at"),
        _shop_level_product_check("production_write_audit"),
    )
