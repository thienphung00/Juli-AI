"""A stored grant as the client sees it, and the one way to open a client (spec v3 §6.1).

``open_client(session, shop_id, app)`` answers a ready :class:`ShopeeClient` for the shop's
ACTIVE grant of ``app``, or ``None`` (unknown app, app not configured, no live grant): a shop
with no grant runs no Shopee code (G-NOBLOCK). Call it inside the shop's scope.

:class:`StoredGrant` is the client's ``GrantHandle`` over a ``shopee_credentials`` row:
lazy refresh when the access token is inside the 1 h buffer, the reactive ``force_refresh`` the
client calls once on ``error_auth`` / ``invalid_acceess_token``, and the ``terms_pending`` write.
Both refresh paths go through ``core.security.shopee_credential_refresh`` (one door, ADR-081).
"""

from __future__ import annotations

import logging
import uuid

import httpx
from sqlalchemy.ext.asyncio import AsyncSession

from juli_backend.core.security import shopee_credential_refresh as refresh
from juli_backend.core.security.credential_refresh import RefreshStatus
from juli_backend.integrations.shopee.apps import (
    DEFAULT_ENVIRONMENT,
    REGISTRY,
    api_base_url,
    credentials_from_env,
)
from juli_backend.integrations.shopee.auth import ShopeeAuth
from juli_backend.integrations.shopee.client import ShopeeClient
from juli_backend.integrations.shopee.errors import ShopeeError, ShopeeTermsPendingError
from juli_backend.models.shopee_credentials import ShopeeCredential
from juli_backend.repositories._base import utc_from_timestamp_naive, utc_now_naive
from juli_backend.repositories.shopee_credentials import ShopeeCredentialRepo

logger = logging.getLogger(__name__)


def env_auth_for_app(
    app: str, environment: str, *, http: httpx.Client | None = None
) -> ShopeeAuth | None:
    """The app's ``ShopeeAuth`` from env; ``None`` when its partner id / key are unset."""
    credentials = credentials_from_env(app, environment)
    if credentials is None:
        return None
    return ShopeeAuth(
        app=app,
        credentials=credentials,
        environment=environment,
        base_url=api_base_url(environment),
        http=http,
    )


class StoredGrant:
    """``GrantHandle`` over one stored grant (tokens opened)."""

    def __init__(
        self,
        session: AsyncSession,
        grant: ShopeeCredential,
        *,
        auth_for_app: refresh.AuthForApp = env_auth_for_app,
    ) -> None:
        self._session = session
        self._grant = grant
        self._auth_for_app = auth_for_app
        self.app = grant.app
        self.shopee_shop_id = grant.shopee_shop_id

    @property
    def grant_id(self) -> uuid.UUID:
        return self._grant.id

    async def _refresh(self, *, force: bool) -> str | None:
        outcome = await refresh.refresh_shopee_grant(
            self._session, self._grant.id, auth_for_app=self._auth_for_app, force=force
        )
        if outcome.status in (RefreshStatus.NEEDS_REAUTH, RefreshStatus.TRANSIENT):
            return None
        self._grant = outcome.grant
        return outcome.grant.access_token

    async def access_token(self) -> str:
        if self._grant.access_expires_at <= utc_now_naive() + refresh.REFRESH_BUFFER:
            token = await self._refresh(force=False)
            if token is not None:
                return token
        return self._grant.access_token

    async def force_refresh(self) -> str | None:
        return await self._refresh(force=True)

    async def set_terms_pending(self, pending: bool) -> None:
        await ShopeeCredentialRepo(self._session).set_terms_pending(self._grant.id, pending)
        logger.info(
            "shopee_ams_terms_pending_set",
            extra={"shop_id": str(self._grant.shop_id), "terms_pending": pending},
        )


async def open_client(
    session: AsyncSession,
    shop_id: uuid.UUID,
    app: str,
    environment: str = DEFAULT_ENVIRONMENT,
    *,
    auth_for_app: refresh.AuthForApp = env_auth_for_app,
    http: httpx.AsyncClient | None = None,
) -> ShopeeClient | None:
    if app not in REGISTRY:
        return None
    credentials = credentials_from_env(app, environment)
    if credentials is None:
        return None
    grant = await ShopeeCredentialRepo(session).active(shop_id, app, environment)
    if grant is None:
        return None
    return ShopeeClient(
        app=app,
        credentials=credentials,
        base_url=api_base_url(environment),
        grant=StoredGrant(session, grant, auth_for_app=auth_for_app),
        http=http,
    )


SHOP_INFO_PATH = "/api/v2/shop/get_shop_info"
AMS_TERMS_PROBE_PATH = "/api/v2/ams/get_shop_suggested_rate"


async def read_grant_expiry(
    session: AsyncSession,
    shop_id: uuid.UUID,
    environment: str = DEFAULT_ENVIRONMENT,
    *,
    http: httpx.AsyncClient | None = None,
) -> bool:
    """Store the ``erp`` grant's end (``shop.get_shop_info`` ``expire_time``). ``False`` when it
    could not be read (the column stays NULL: unknown, never invented). Never raises."""
    client = await open_client(session, shop_id, "erp", environment, http=http)
    if client is None:
        return False
    try:
        resp = await client.call(SHOP_INFO_PATH)
    except ShopeeError as exc:
        logger.warning(
            "shopee_grant_expiry_read_failed",
            extra={"shop_id": str(shop_id), "shopee_error": exc.error},
        )
        return False
    expire_time = resp.body.get("expire_time")
    if not isinstance(expire_time, int) or expire_time <= 0:
        return False
    grant = await ShopeeCredentialRepo(session).active(shop_id, "erp", environment)
    if grant is None:
        return False
    await ShopeeCredentialRepo(session).set_grant_expires_at(
        grant.id, utc_from_timestamp_naive(expire_time)
    )
    return True


async def probe_ams_terms(
    session: AsyncSession,
    shop_id: uuid.UUID,
    environment: str = DEFAULT_ENVIRONMENT,
    *,
    http: httpx.AsyncClient | None = None,
) -> bool | None:
    """The daily AMS terms probe (spec v3 §6.6): ``ams.get_shop_suggested_rate``.

    ``True`` = terms still pending (the client set the flag), ``False`` = accepted (flag
    cleared), ``None`` = no answer either way (no grant, transient, other error). Never raises.
    """
    client = await open_client(session, shop_id, "ams", environment, http=http)
    if client is None:
        return None
    try:
        await client.call(AMS_TERMS_PROBE_PATH)
    except ShopeeTermsPendingError:
        return True
    except ShopeeError as exc:
        logger.warning(
            "shopee_ams_terms_probe_failed",
            extra={"shop_id": str(shop_id), "shopee_error": exc.error},
        )
        return None
    grant = await ShopeeCredentialRepo(session).active(shop_id, "ams", environment)
    if grant is not None:
        await ShopeeCredentialRepo(session).set_terms_pending(grant.id, False)
    return False
