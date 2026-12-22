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

from juli_backend.database.tenant_context import with_shop_scope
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
    ``services.shop_connect_access.ensure_shop_writable_by``. The token is sealed by the
    repository; it is never logged.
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
