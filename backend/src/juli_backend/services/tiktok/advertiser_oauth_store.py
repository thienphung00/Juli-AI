"""Save a TikTok Business advertiser grant after the OAuth callback (R0.T1, R0.T2).

The advertiser token is long-term: TikTok returns ``access_token``, ``advertiser_ids`` and
``scope`` and no refresh token or expiry. It is stored in ``tiktok_business_grants`` (kind
``advertiser``) for the Juli shop the signed ``state`` names, and one ``tiktok_ads_links`` row
is added per advertiser id. Nothing is written to ``tiktok_credentials`` and no user or shop
is created: the shop must already be one the authorizing user may write to.
"""

from __future__ import annotations

import logging
import uuid
from collections.abc import Mapping
from dataclasses import dataclass, field

from sqlalchemy.ext.asyncio import AsyncSession

from juli_backend.core.security.exceptions import Unauthorized
from juli_backend.database.exceptions import NotFound
from juli_backend.database.tenant_context import with_shop_scope, with_user_scope
from juli_backend.models.platform_kernel import Shop
from juli_backend.repositories.repos import ShopsRepo, UsersRepo
from juli_backend.repositories.tiktok_business import TikTokAdsLinkRepo, TikTokBusinessGrantRepo

logger = logging.getLogger(__name__)

#: the advertiser token answer carries no usable access token or ad account
REASON_INCOMPLETE = "incomplete_token_response"


@dataclass(frozen=True)
class AdvertiserGrantSaved:
    """What the callback stored: the grant id and the ad accounts linked for the first time."""

    grant_id: uuid.UUID
    advertiser_ids: list[str]
    new_advertiser_ids: list[str] = field(default_factory=list)


def advertiser_ids_of(token_data: dict) -> list[str]:
    """The distinct, non-empty advertiser ids of a token answer, in TikTok's order."""
    raw = token_data.get("advertiser_ids")
    if not isinstance(raw, list):
        return []
    seen: list[str] = []
    for value in raw:
        text = str(value).strip() if value is not None else ""
        if text and text not in seen:
            seen.append(text)
    return seen


def _scopes_to_str(scopes: object) -> str | None:
    if scopes is None:
        return None
    if isinstance(scopes, list):
        return ",".join(str(scope) for scope in scopes)
    return str(scopes)


async def ensure_shop_writable_by(
    session: AsyncSession, *, user_id: uuid.UUID, shop_id: uuid.UUID
) -> Shop:
    """The callback's ``require_writable_shop``: the state's shop must be the user's, writable.
    Returns that shop (its numeric TikTok shop id maps the advertiser's store, Q155).

    TikTok redirects the browser straight to the callback, with no Juli bearer token, so the
    user and shop come from the signed state and are checked again here (an other-shop, a
    read-only shop or an account pending deletion is refused with ``Unauthorized``).
    """
    from juli_backend.services.privacy import deletion_pending
    from juli_backend.services.subscriptions import is_read_only

    shops = await ShopsRepo(session).list_for_authorization(user_id)
    shop = next((s for s in shops if s.id == shop_id), None)
    if shop is None:
        logger.warning(
            "tiktok_business_advertiser_shop_refused",
            extra={"user_id": str(user_id), "shop_id": str(shop_id)},
        )
        raise Unauthorized("OAuth state names a shop this user cannot connect")
    async with with_user_scope(session, user_id):
        try:
            user = await UsersRepo(session).get(user_id)
        except NotFound:
            raise Unauthorized("OAuth state names an unknown user") from None
    if deletion_pending(user):
        raise Unauthorized("Account deletion is pending; the shop is read-only")
    async with with_shop_scope(session, shop_id):
        read_only = await is_read_only(session, shop_id)
    if read_only:
        raise Unauthorized("The shop is read-only")
    return shop


async def persist_advertiser_oauth_tokens(
    session: AsyncSession,
    token_data: dict,
    *,
    user_id: uuid.UUID,
    shop_id: uuid.UUID,
    store_ids: Mapping[str, str] | None = None,
) -> AdvertiserGrantSaved | None:
    """Store the advertiser grant and its links for ``shop_id``; ``None`` when nothing can be.

    ``store_ids`` maps an advertiser to its GMV Max store that is this shop (owner Q155); a link
    is created with that store, or with none when the advertiser has no such store.

    A token answer with no access token or no advertiser id returns ``None`` (the route
    answers 502, never "ok" with nothing stored). The caller has already run
    :func:`ensure_shop_writable_by`. The token is sealed by the repository; it is never logged.
    """
    access_token = token_data.get("access_token")
    advertiser_ids = advertiser_ids_of(token_data)
    if not isinstance(access_token, str) or not access_token.strip() or not advertiser_ids:
        logger.warning(
            "tiktok_business_advertiser_grant_not_stored",
            extra={
                "shop_id": str(shop_id),
                "reason": REASON_INCOMPLETE,
                "access_token_present": bool(access_token),
                "advertiser_count": len(advertiser_ids),
            },
        )
        return None

    async with with_shop_scope(session, shop_id):
        grant = await TikTokBusinessGrantRepo(session).add_advertiser(
            shop_id,
            access_token,
            scopes=_scopes_to_str(token_data.get("scope")),
            authorized_by_user_id=user_id,
        )
        links = TikTokAdsLinkRepo(session)
        new_ids: list[str] = []
        for advertiser_id in advertiser_ids:
            _, created = await links.add_if_missing(
                shop_id,
                advertiser_id,
                grant_id=grant.id,
                linked_by=str(user_id),
                store_id=(store_ids or {}).get(advertiser_id),
            )
            if created:
                new_ids.append(advertiser_id)

    logger.info(
        "tiktok_business_advertiser_grant_stored",
        extra={
            "shop_id": str(shop_id),
            "advertiser_count": len(advertiser_ids),
            "new_link_count": len(new_ids),
        },
    )
    return AdvertiserGrantSaved(
        grant_id=grant.id, advertiser_ids=advertiser_ids, new_advertiser_ids=new_ids
    )
