"""Single-use authorizations for production mutations (#1335).

An authorization is issued for one ``(shop, product, mutation_kind)``, expires,
and is consumed exactly once. Revocation keeps the row for audit. The service
layer decides *whether* to issue; this repository only records and enforces
the single-use claim.

ADR-116 §6 (migration 106): a row also names its ``platform`` (default
``tiktok``) and ``platform_product_id``. Writes fill both the old and the new
product column; reads match ``COALESCE(platform_product_id, tiktok_product_id)``
so a row written before 106 (``platform_product_id`` NULL until the operator
backfill runs) still matches.

ETL-B15 (ADR-085 amendment 2026-12-24 §3, migration 171): a shop-level kind (coupon,
shipping discount; ``SHOP_LEVEL_MUTATION_KINDS``) is issued with NO product and a
``target_id`` (the coupon / activity id, or ``new``); a product-level kind without a
product is refused here and by the table's CHECK. A lookup that names a target matches
only a row for that target, so one row still opens one mutation of one target.
"""

from __future__ import annotations

import uuid
from datetime import datetime

from sqlalchemy import func, select

from juli_backend.database.exceptions import NotFound
from juli_backend.models.models import WRITE_PLATFORM_TIKTOK, ProductionWriteAuthorization
from juli_backend.models.plans_execution import SHOP_LEVEL_MUTATION_KINDS, TARGET_NEW
from juli_backend.repositories._base import ShopScopedRepo, utc_now_naive


def _is_target_id(value: str) -> bool:
    """A TikTok id (ASCII digits only: no newline, no other script's digits) or ``new``."""
    return value == TARGET_NEW or (value.isascii() and value.isdigit())


class ProductionWriteAuthorizationsRepo(ShopScopedRepo[ProductionWriteAuthorization]):
    _model = ProductionWriteAuthorization

    async def issue(
        self,
        shop_id: uuid.UUID,
        tiktok_product_id: str | None,
        mutation_kind: str,
        authorized_by: str,
        expires_at: datetime,
        reason: str | None = None,
        platform: str = WRITE_PLATFORM_TIKTOK,
        *,
        target_id: str | None = None,
    ) -> ProductionWriteAuthorization:
        """Persist an authorization the service layer has already verified."""
        if not tiktok_product_id and mutation_kind not in SHOP_LEVEL_MUTATION_KINDS:
            raise ValueError(f"{mutation_kind} is product-level: it needs a product")
        if mutation_kind in SHOP_LEVEL_MUTATION_KINDS and not target_id:
            raise ValueError(f"{mutation_kind} is shop-level: it needs a target")
        if target_id is not None and not _is_target_id(target_id):
            raise ValueError("a target must be ASCII digits (a TikTok id) or 'new'")
        return await self._add(
            ProductionWriteAuthorization(
                shop_id=shop_id,
                tiktok_product_id=tiktok_product_id or None,
                platform=platform,
                platform_product_id=tiktok_product_id or None,
                target_id=target_id,
                mutation_kind=mutation_kind,
                authorized_by=authorized_by,
                reason=reason,
                expires_at=expires_at,
            )
        )

    async def lookup(
        self,
        shop_id: uuid.UUID,
        tiktok_product_id: str | None,
        mutation_kind: str,
        platform: str = WRITE_PLATFORM_TIKTOK,
        *,
        target_id: str | None = None,
    ) -> ProductionWriteAuthorization | None:
        """The live authorization for this mutation, or ``None``.

        Live means: matches all the scoping fields (platform and product id with
        the pre-106 fallback; no product for a shop-level row; the target when one
        is named), not yet expired, not yet consumed, not revoked.
        """
        product = func.coalesce(
            ProductionWriteAuthorization.platform_product_id,
            ProductionWriteAuthorization.tiktok_product_id,
        )
        conditions = [
            product.is_(None) if tiktok_product_id is None else product == tiktok_product_id
        ]
        # A call with no target matches only rows with no target (B15 re-verify F6): a row
        # naming a target is never spent by, nor audited against, a call that names none.
        conditions.append(
            ProductionWriteAuthorization.target_id.is_(None)
            if target_id is None
            else ProductionWriteAuthorization.target_id == target_id
        )
        stmt = self._scoped(
            shop_id,
            ProductionWriteAuthorization.platform == platform,
            *conditions,
            ProductionWriteAuthorization.mutation_kind == mutation_kind,
            ProductionWriteAuthorization.expires_at > utc_now_naive(),
            ProductionWriteAuthorization.consumed_at.is_(None),
            ProductionWriteAuthorization.revoked_at.is_(None),
        ).limit(1)
        result = await self._session.execute(stmt)
        return result.scalars().first()

    async def consume(
        self, authorization_id: uuid.UUID, run_id: uuid.UUID
    ) -> ProductionWriteAuthorization:
        """Claim the authorization for ``run_id``; exactly one caller can win.

        ``SELECT ... FOR UPDATE`` serialises concurrent claimants. The loser
        wakes up to a row that is already consumed and gets :class:`NotFound`,
        the same signal as a missing row: from its point of view there is no
        authorization left to use.
        """
        stmt = (
            select(ProductionWriteAuthorization)
            .where(ProductionWriteAuthorization.id == authorization_id)
            .with_for_update()
        )
        authorization = await self._one_or_none(stmt)
        if authorization is None:
            raise NotFound(f"Authorization {authorization_id} not found")
        if authorization.consumed_at is not None:
            raise NotFound(
                f"Authorization {authorization_id} already consumed "
                f"by run {authorization.consumed_by_run_id}"
            )
        authorization.consumed_at = utc_now_naive()
        authorization.consumed_by_run_id = run_id
        await self._session.flush()
        return authorization

    async def revoke(
        self, authorization_id: uuid.UUID, reason: str | None = None
    ) -> ProductionWriteAuthorization:
        """Invalidate for future lookups while keeping the row for audit."""
        authorization = await self._session.get(ProductionWriteAuthorization, authorization_id)
        if authorization is None:
            raise NotFound(f"Authorization {authorization_id} not found")
        authorization.revoked_at = utc_now_naive()
        authorization.revoke_reason = reason
        await self._session.flush()
        return authorization


__all__ = ["ProductionWriteAuthorizationsRepo"]
