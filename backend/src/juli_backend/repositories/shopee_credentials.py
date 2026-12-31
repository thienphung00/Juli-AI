"""Shopee Open Platform grants (batch 1218, SAPI-C1, migration 159).

One row per (shop, app, environment). Tokens are sealed with ``database.token_crypto`` on the
way in and opened on the way out with ``set_committed_value``, so a later ``flush()`` never
writes plaintext over the ciphertext (the ``repositories.tiktok_business`` contract).

Reads that only need status and expiry (``latest`` / ``list_for_shop``) leave tokens sealed.
Writes change only the columns they name; no write deletes a row.
"""

from __future__ import annotations

import uuid
from datetime import datetime

from sqlalchemy.orm.attributes import set_committed_value

from juli_backend.database.exceptions import NotFound
from juli_backend.database.token_crypto import decrypt_token, encrypt_token
from juli_backend.models.shopee_credentials import ShopeeCredential
from juli_backend.repositories._base import ShopScopedRepo, utc_now_naive

ACTIVE = "active"
NEEDS_REAUTH = "needs_reauth"
REVOKED = "revoked"


def open_tokens(grant: ShopeeCredential) -> ShopeeCredential:
    """Expose plaintext tokens to the caller without marking the columns dirty."""
    set_committed_value(grant, "access_token", decrypt_token(grant.access_token))
    set_committed_value(grant, "refresh_token", decrypt_token(grant.refresh_token))
    return grant


class ShopeeCredentialRepo(ShopScopedRepo[ShopeeCredential]):
    _model = ShopeeCredential

    async def has_live_grant(self, shop_id: uuid.UUID, now: datetime) -> bool:
        """The shop holds an active Shopee API grant that has not expired (``grant_expires_at``
        unset or after ``now``, naive UTC)."""
        row = await self._one_or_none(
            self._scoped(
                shop_id,
                ShopeeCredential.status == ACTIVE,
                (ShopeeCredential.grant_expires_at.is_(None))
                | (ShopeeCredential.grant_expires_at > now),
            ).limit(1)
        )
        return row is not None

    async def _for(self, shop_id: uuid.UUID, app: str, environment: str):
        return await self._one_or_none(
            self._scoped(
                shop_id,
                ShopeeCredential.app == app,
                ShopeeCredential.environment == environment,
            )
        )

    async def _by_id(self, grant_id: uuid.UUID) -> ShopeeCredential:
        grant = await self._session.get(ShopeeCredential, grant_id, populate_existing=True)
        if grant is None:
            raise NotFound(f"Shopee grant {grant_id} not found")
        return grant

    async def save_grant(
        self,
        shop_id: uuid.UUID,
        *,
        app: str,
        environment: str,
        shopee_shop_id: int,
        access_token: str,
        refresh_token: str,
        access_expires_at: datetime,
        main_account_id: int | None = None,
        merchant_id: int | None = None,
        business_id: uuid.UUID | None = None,
    ) -> ShopeeCredential:
        """The connect callback's write: insert, or (reconnect) renew the row in place.

        A reconnect makes the grant ``active`` again with the new tokens and clears
        ``last_error``. ``terms_pending`` and ``grant_expires_at`` are left as they are: the
        caller re-reads both from Shopee right after.
        """
        now = utc_now_naive()
        grant = await self._for(shop_id, app, environment)
        if grant is None:
            grant = ShopeeCredential(
                id=uuid.uuid4(),
                shop_id=shop_id,
                business_id=business_id,
                app=app,
                environment=environment,
                shopee_shop_id=shopee_shop_id,
                main_account_id=main_account_id,
                merchant_id=merchant_id,
                access_token=encrypt_token(access_token),
                refresh_token=encrypt_token(refresh_token),
                access_expires_at=access_expires_at,
                status=ACTIVE,
                terms_pending=False,
                last_refreshed_at=now,
            )
            return open_tokens(await self._add(grant))
        grant.shopee_shop_id = shopee_shop_id
        grant.main_account_id = main_account_id
        grant.merchant_id = merchant_id
        if business_id is not None:
            grant.business_id = business_id
        grant.access_token = encrypt_token(access_token)
        grant.refresh_token = encrypt_token(refresh_token)
        grant.access_expires_at = access_expires_at
        grant.status = ACTIVE
        grant.last_error = None
        grant.last_refreshed_at = now
        await self._session.flush()
        return open_tokens(grant)

    async def active(
        self, shop_id: uuid.UUID, app: str, environment: str
    ) -> ShopeeCredential | None:
        """The shop's active grant of ``app``, tokens opened; ``None`` if none."""
        grant = await self._for(shop_id, app, environment)
        if grant is None or grant.status != ACTIVE:
            return None
        return open_tokens(grant)

    async def list_for_shop(self, shop_id: uuid.UUID) -> list[ShopeeCredential]:
        """Every grant of the shop, any status; tokens stay sealed (status reads)."""
        return await self._all(self._scoped(shop_id).order_by(ShopeeCredential.app))

    async def mark_refreshed(
        self,
        grant_id: uuid.UUID,
        access_token: str,
        refresh_token: str,
        access_expires_at: datetime,
        *,
        refreshed_at: datetime | None = None,
    ) -> ShopeeCredential:
        """Store a refreshed pair (Shopee's refresh token is single use: always the new one)."""
        grant = await self._by_id(grant_id)
        grant.access_token = encrypt_token(access_token)
        grant.refresh_token = encrypt_token(refresh_token)
        grant.access_expires_at = access_expires_at
        grant.last_refreshed_at = refreshed_at or utc_now_naive()
        grant.last_error = None
        await self._session.flush()
        return open_tokens(grant)

    async def mark_needs_reauth(self, grant_id: uuid.UUID, error: str) -> ShopeeCredential:
        """Shopee refused the refresh token: the seller connects again. ``error`` has no token."""
        grant = await self._by_id(grant_id)
        grant.status = NEEDS_REAUTH
        grant.last_error = error
        await self._session.flush()
        return grant

    async def revoke(self, shop_id: uuid.UUID, app: str, environment: str) -> bool:
        """Seller cancelled at Shopee or disconnected in Juli. ``False`` when nothing to revoke."""
        grant = await self._for(shop_id, app, environment)
        if grant is None or grant.status == REVOKED:
            return False
        grant.status = REVOKED
        await self._session.flush()
        return True

    async def set_terms_pending(self, grant_id: uuid.UUID, pending: bool) -> None:
        grant = await self._by_id(grant_id)
        if grant.terms_pending != pending:
            grant.terms_pending = pending
            await self._session.flush()

    async def set_grant_expires_at(self, grant_id: uuid.UUID, expires_at: datetime) -> None:
        grant = await self._by_id(grant_id)
        grant.grant_expires_at = expires_at
        await self._session.flush()
