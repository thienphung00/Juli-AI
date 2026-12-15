"""TikTok Business API grants (batch 1211, TBA-D1, migration 153).

Tokens are sealed with ``database.token_crypto`` on the way in and opened on the way out with
``set_committed_value``, so a later ``flush()`` never writes plaintext over the ciphertext
(the same contract as ``repositories.tiktok_credentials``).

An advertiser grant is long-term: it is stored with no refresh token and no expiry, and
nothing here refreshes it. The Shop app's ``credential_refresh_beat`` reads
``tiktok_credentials`` only; this table is out of its reach by construction.
"""

from __future__ import annotations

import uuid
from datetime import datetime

from sqlalchemy.orm.attributes import set_committed_value

from juli_backend.database.exceptions import NotFound
from juli_backend.database.token_crypto import decrypt_token, encrypt_token
from juli_backend.models.tiktok_business import TikTokAdsLink, TikTokBusinessGrant
from juli_backend.repositories._base import ShopScopedRepo

#: a grant TikTok rejected: the seller connects again (Q153, migration 155 column grant)
NEEDS_REAUTH = "needs_reauth"


def _open(grant: TikTokBusinessGrant) -> TikTokBusinessGrant:
    """Expose plaintext tokens to the caller without marking the columns dirty."""
    set_committed_value(grant, "access_token", decrypt_token(grant.access_token))
    if grant.refresh_token is not None:
        set_committed_value(grant, "refresh_token", decrypt_token(grant.refresh_token))
    return grant


class TikTokBusinessGrantRepo(ShopScopedRepo[TikTokBusinessGrant]):
    _model = TikTokBusinessGrant

    async def add_advertiser(
        self,
        shop_id: uuid.UUID,
        access_token: str,
        *,
        scopes: str | None = None,
        authorized_by_user_id: uuid.UUID | None = None,
    ) -> TikTokBusinessGrant:
        """A long-term advertiser token: refresh token and both expiries stay NULL."""
        grant = TikTokBusinessGrant(
            id=uuid.uuid4(),
            shop_id=shop_id,
            kind="advertiser",
            access_token=encrypt_token(access_token),
            scopes=scopes,
            authorized_by_user_id=authorized_by_user_id,
        )
        return _open(await self._add(grant))

    async def add_account_holder(
        self,
        shop_id: uuid.UUID,
        access_token: str,
        refresh_token: str,
        *,
        open_id: str,
        token_expires_at: datetime,
        refresh_token_expires_at: datetime,
        scopes: str | None = None,
        authorized_by_user_id: uuid.UUID | None = None,
    ) -> TikTokBusinessGrant:
        grant = TikTokBusinessGrant(
            id=uuid.uuid4(),
            shop_id=shop_id,
            kind="account_holder",
            access_token=encrypt_token(access_token),
            refresh_token=encrypt_token(refresh_token),
            token_expires_at=token_expires_at,
            refresh_token_expires_at=refresh_token_expires_at,
            open_id=open_id,
            scopes=scopes,
            authorized_by_user_id=authorized_by_user_id,
        )
        return _open(await self._add(grant))

    async def active(self, shop_id: uuid.UUID, kind: str) -> TikTokBusinessGrant | None:
        """The shop's newest active grant of ``kind``, tokens opened; ``None`` if none."""
        stmt = (
            self._scoped(
                shop_id,
                TikTokBusinessGrant.kind == kind,
                TikTokBusinessGrant.status == "active",
            )
            .order_by(TikTokBusinessGrant.created_at.desc())
            .limit(1)
        )
        grant = await self._one_or_none(stmt)
        return _open(grant) if grant is not None else None

    async def latest(self, shop_id: uuid.UUID, kind: str) -> TikTokBusinessGrant | None:
        """The shop's newest grant of ``kind`` whatever its status; tokens stay sealed.

        For status lines (connected / needs reconnect): the caller reads ``status`` and
        ``created_at`` only, so nothing is decrypted.
        """
        stmt = (
            self._scoped(shop_id, TikTokBusinessGrant.kind == kind)
            .order_by(TikTokBusinessGrant.created_at.desc())
            .limit(1)
        )
        return await self._one_or_none(stmt)

    async def mark_needs_reauth(self, grant_id: uuid.UUID, error: str) -> TikTokBusinessGrant:
        """Flip a grant TikTok rejected to ``needs_reauth`` (owner Q153).

        Only ``status`` and ``last_error`` change (``juli_app`` holds UPDATE on those two
        columns only, migration 155); the sealed token stays for diagnosis, and ``active()``
        stops returning the grant. ``error`` must carry no token.
        """
        grant = await self._session.get(TikTokBusinessGrant, grant_id)
        if grant is None:
            raise NotFound(f"TikTok Business grant {grant_id} not found")
        grant.status = NEEDS_REAUTH
        grant.last_error = error
        await self._session.flush()
        return _open(grant)


class TikTokAdsLinkRepo(ShopScopedRepo[TikTokAdsLink]):
    """Shop <-> ad account links (R0: made by the advertiser callback, bound to the shop by T2)."""

    _model = TikTokAdsLink

    async def add_if_missing(
        self,
        shop_id: uuid.UUID,
        advertiser_id: str,
        *,
        grant_id: uuid.UUID,
        linked_by: str,
        store_id: str | None = None,
    ) -> tuple[TikTokAdsLink, bool]:
        """Insert the link unless the shop already has one for ``advertiser_id``.

        ``store_id`` is the advertiser's GMV Max store that is this shop (owner Q155), when the
        callback could read it. Returns ``(link, created)``. No UPDATE: ``juli_app`` holds SELECT
        and INSERT on this table only (migration 153), so an existing link is returned unchanged.
        """
        existing = await self._one_or_none(
            self._scoped(shop_id, TikTokAdsLink.advertiser_id == advertiser_id)
        )
        if existing is not None:
            return existing, False
        link = TikTokAdsLink(
            id=uuid.uuid4(),
            shop_id=shop_id,
            grant_id=grant_id,
            advertiser_id=advertiser_id,
            store_id=store_id,
            linked_by=linked_by,
        )
        return await self._add(link), True

    async def active(self, shop_id: uuid.UUID) -> list[TikTokAdsLink]:
        """The shop's linked ad accounts (not unlinked), oldest first."""
        stmt = self._scoped(shop_id, TikTokAdsLink.unlinked_at.is_(None)).order_by(
            TikTokAdsLink.linked_at
        )
        return await self._all(stmt)
